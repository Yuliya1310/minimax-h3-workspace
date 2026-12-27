"""Monotonic end-to-end generation clocks and conservative, comparable-history estimates."""
import hashlib
import json
import math
import statistics

VERSION = 1
QUEUED = {"queued", "cloud_queued"}
STR_KEYS = {"model", "sampler", "sampler_name", "scheduler", "dtype", "precision", "device", "format", "codec", "mode", "upscale_method", "attention", "weight_dtype", "type", "svd_model"}
SKIP_KEYS = {"seed", "noise_seed", "random_seed", "filename_prefix", "image", "video", "audio", "text", "prompt", "positive", "negative", "path", "filename"}


def profile_key(graph, meta, provider, device=""):
    """No source media, text, seeds, output paths, or identifiers in the recorded profile."""
    nodes = []
    for node, spec in sorted((graph or {}).items(), key=lambda kv: str(kv[0])):
        fields = {}
        for key, value in (spec.get("inputs") or {}).items():
            if key in SKIP_KEYS or "seed" in key.lower():
                continue
            if isinstance(value, (int, float, bool)):
                fields[key] = value
            elif isinstance(value, list) and len(value) == 2 and isinstance(value[1], int):
                fields[key] = value
            elif isinstance(value, str) and (key in STR_KEYS or key.endswith(("_name", "_model", "_dtype"))):
                fields[key] = value
        nodes.append((node, spec.get("class_type"), fields))
    use = {k: meta.get(k) for k in ("mode", "model", "res", "len", "fps", "q", "aspect") if k in meta}
    if isinstance(meta.get("rh"), dict):
        use["rh"] = {k: meta["rh"].get(k) for k in ("gpu", "wf", "mp")}
    raw = json.dumps([VERSION, provider, device, use, nodes], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf8")).hexdigest()[:24]


def samples_for(items, key):
    """At most eight distinct successful comparable runs. One multi-result job is one sample."""
    seen, rows = set(), []
    for item in items:
        t = item.get("timing")
        if not isinstance(t, dict) or t.get("profile") != key or t.get("version") != VERSION:
            continue
        pid = item.get("prompt_id") or item.get("id")
        if pid in seen or not isinstance(t.get("phases"), list) or not t.get("execution") or not t.get("trainable"):
            continue
        seen.add(pid)
        rows.append(t)
        if len(rows) == 8:
            break
    return rows


def rounded(x):
    return round(max(0.0, x), 1)


class RunClock:
    def __init__(self, started, submitted, profile, history, provider="local"):
        self.started = min(started, submitted)
        self.submitted = submitted
        self.profile, self.history, self.provider = profile, history, provider
        self.execution = None
        self.phases = []
        self.phase = None
        self.phase_start = None
        self.first_step = self.last_step = None
        self.first_n = self.last_n = None
        self.max_steps = None
        self.complete = False
        self.trainable = False
        self.cached_sampler = False

    def _close(self, now):
        if not self.phase:
            return
        self.phases.append({"key": self.phase, "seconds": rounded(now - self.phase_start)})
        self.phase = None

    def event(self, stage, now, step=None, total=None, scene=None):
        if self.complete or stage in QUEUED:
            return
        if self.execution is None:
            self.execution = now
            self.trainable = stage in ("load", "cloud_run", "ffmpeg")
        key = str(stage or "work") + (":" + str(scene) if scene else "")
        if self.phase != key:
            self._close(now)
            self.phase, self.phase_start = key, now
            self.first_step = self.last_step = None
            self.first_n = self.last_n = self.max_steps = None
        if isinstance(step, (float, int)) and isinstance(total, (float, int)) and 0 < step <= total:
            if self.first_n is None:
                self.first_n, self.first_step = step, now
            if self.last_n is None or step > self.last_n:
                self.last_n, self.last_step = step, now
            self.max_steps = total

    def _matching(self):
        prefix = [p["key"] for p in self.phases]
        i = len(prefix)
        result = []
        for row in self.history:
            phases = row.get("phases", [])
            if i < len(phases) and [p.get("key") for p in phases[:i]] == prefix and phases[i].get("key") == self.phase:
                try:
                    current = float(phases[i]["seconds"])
                    tail = sum(float(p["seconds"]) for p in phases[i+1:])
                    if math.isfinite(current) and math.isfinite(tail) and current >= 0 and tail >= 0:
                        result.append((current, tail))
                except (KeyError, ValueError, TypeError):
                    pass
        return result

    def view(self, now):
        elapsed = rounded(now - self.started)
        elapsed_phase = rounded(now - self.phase_start) if self.phase_start is not None else 0
        queue = rounded((self.execution if self.execution is not None else now) - self.submitted)
        model_elapsed = rounded(now - self.execution) if self.execution is not None else 0
        known = len(self.history)
        forecast = stage_left = after_queue = None
        count = 0
        if self.execution is None:
            if known:
                after_queue = rounded(statistics.median(float(r["execution"]) for r in self.history))
                count = known
        elif self.phase:
            if self.last_n is not None and self.first_n is not None and self.last_n > self.first_n:
                per = (self.last_step - self.first_step) / (self.last_n - self.first_n)
                if per > 0:
                    stage_left = max(0, (self.max_steps - self.last_n) * per - (now - self.last_step))
                    if stage_left <= 0: stage_left = None
            matched = self._matching()
            if matched:
                count = len(matched)
                typical = statistics.median(a for a, _ in matched)
                tail = statistics.median(b for _, b in matched)
                remaining_phase = stage_left if stage_left is not None else typical - elapsed_phase
                # A slow/stalled phase is not a zero-minute completion forecast.
                if remaining_phase > 0:
                    forecast = rounded(remaining_phase + tail)
        return {"elapsed": elapsed, "prepare": rounded(self.submitted - self.started),
                "queue": queue, "queue_known": self.execution is None or self.trainable, "execution": model_elapsed, "running": self.execution is not None,
                "phase_elapsed": elapsed_phase, "eta": forecast,
                "stage_eta": rounded(stage_left) if stage_left is not None else None,
                "after_queue": after_queue, "samples": count}

    def finish(self, now):
        self._close(now)
        self.complete = True
        d = self.view(now)
        d.update(version=VERSION, profile=self.profile, provider=self.provider, phases=self.phases, total=d["elapsed"],
                 eta=None, stage_eta=None, after_queue=None, trainable=self.trainable and not self.cached_sampler)
        return d
