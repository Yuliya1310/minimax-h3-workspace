"""Minimax H3 Workspace local server.

Serves the UI and talks to ComfyUI over its HTTP/WebSocket API: uploads inputs,
queues workflows, relays progress and live previews to the browser, and keeps a
small library of finished videos. On first run it either connects to the user's
own ComfyUI or installs one (plus node packs and models) and manages it.

    python app/server.py [--port 8765] [--open]
"""

import argparse
import asyncio
import functools
import contextvars
import hashlib
import json
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import uuid
import time
import urllib.parse
import webbrowser
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

import aiohttp
from aiohttp import web

import agent as ag
import websearch
import catalog
import ideogram
import cloud
import rhimg
import customwf
import accelerated
import engine
import nodepacks
import extrafiles
import iconpost
import errorhelp
import llmapi
import monitor
import generation_timing as genclock
import quant_runtime
import mossimg
import mp4info
import projects as prj
import reflab
import refmodes
import report
import rhlib
import rhstudio
import speech
import updater
import vmix
import sheetsage
import voicelab
import dlss_setup
import v2p
from version import APP_VERSION


def build_stamp():
    """Build date and time shown in the UI: the exe file's own timestamp (frozen build) — tells the user
    which build they are actually running, since the release number changes only at release time."""
    from datetime import datetime
    try:
        p = Path(sys.executable) if getattr(sys, "frozen", False) else Path(__file__)
        return datetime.fromtimestamp(p.stat().st_mtime).strftime("%d.%m.%Y %H:%M")
    except Exception:
        return ""


def split_frames(text):
    """One frame per line / numbered item: "1: ...", "Frame 2. ...", "Кадр 3 - ..."."""
    parts = re.split(r"(?m)^\s*(?:frame|кадр)?\s*\d+\s*[:.)\-–]\s*", text.strip(), flags=re.I)
    frames = [p.strip().replace("\n", " ") for p in parts if p.strip()]
    if len(frames) < 2:
        frames = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return frames


def _ssl_context():
    # Windows store + the bundled certifi list: helps PCs with an outdated root-certificate store
    import ssl
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass
    return ctx



def apply_chosen_frames(folder, name, total, chosen):
    """Keeps only the 0-based `chosen` indices from `name_0001.png..name_{total:04d}.png` and renumbers them from 1."""
    keep = set(chosen)
    for i in range(total):
        if i not in keep:
            (folder / f"{name}_{i + 1:04d}.png").unlink(missing_ok=True)
    for new, old in enumerate(chosen, 1):
        if new != old + 1:
            (folder / f"{name}_{old + 1:04d}.png").replace(folder / f"{name}_{new:04d}.png")
    return chosen


def thin_frames(folder, name, total, count, loop):
    """Keeps `count` of the `total` frames name_0001.png..., evenly spread, and renumbers them from 1. A loop does not repeat its first pose
    at the end; a single movement (a strike) keeps both the first and the last frame. Returns the kept indices (from 0)."""
    if loop or count == 1:
        chosen = [i * total // count for i in range(count)]
    else:
        chosen = [round(i * (total - 1) / (count - 1)) for i in range(count)]
    return apply_chosen_frames(folder, name, total, chosen)

class AuthNeeded(Exception):
    pass


class JobStore(dict):
    """prompt_id -> job; every change is written to disk so a closed program or a power cut does not lose the queue."""

    def __init__(self, on_change):
        super().__init__()
        self.on_change = on_change

    def __setitem__(self, k, v):
        super().__setitem__(k, v)
        self.on_change()

    def pop(self, k, *a):
        r = super().pop(k, *a)
        self.on_change()
        return r


def round_size(form, step=32, low=256, high=2048, max_px=2200000):
    """The user's own width/height from the form, rounded to the model's step (None when not given)."""
    w, h = str(form.get("width", "")), str(form.get("height", ""))
    if not (w.isdigit() and h.isdigit()):
        return None
    w, h = int(w), int(h)
    if min(w, h) < 64:
        return None
    k = (max_px / (w * h)) ** 0.5 if w * h > max_px else 1.0
    r = lambda v: min(high, max(low, round(v * k / step) * step))
    return r(w), r(h)


H3IMG_MAX_PX = 20_000_000   # MiniMax H3 Image works at 4-20 MP: its own size limit is much higher than for the other picture models

def storyboard_aspect(form):
    aspect=str(form.get("aspect") or "16:9")
    if aspect not in wf.KREA_SIZES:
        raise ValueError("Выберите формат раскадровки.")
    return aspect

def storyboard_size(form,engine,separate):
    aspect=storyboard_aspect(form)
    if engine=="moss":
        return mossimg.size(aspect,mossimg.story_options(form,False)["mp"])
    if engine=="h3img":
        mp=wf.H3IMG_MP.get(form.get("size","8" if separate else "16"),8.0 if separate else 16.0)
        return round_size(form,high=8192,max_px=8_000_000 if separate else H3IMG_MAX_PX) or wf.h3img_size(aspect,min(mp,8.0) if separate else mp)
    custom=round_size(form)
    if custom:return custom
    if not form.get("aspect") and not form.get("size"):
        return wf.FRAME_SIZE if separate else wf.STORY_SIZE
    mp=wf.QWEN_MP.get(form.get("size","1" if separate else "2"),1.0 if separate else 2.0)
    w,h=wf.qwen_edit_size(aspect,mp)
    k=min(1.0,2048/max(w,h))
    return wf.r32(w*k),wf.r32(h*k)

SUPPORT_URL = "https://pay.cloudtips.ru/p/0e4d4824"
# Immers.Cloud: the author's referral link goes here (a discount for the new user, a bonus for the author). Empty: the plain site is opened.
RENT_REFERRAL = "https://immers.cloud/signup/r/20240927-7463913-939/"
RENT_SITE = "https://immers.cloud/"
import workflows as wf
import texture3d
import localmodels
import ltx

# frozen builds keep code inside the bundle but user data next to the exe
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
HOME = Path(sys.executable).parent if getattr(sys, "frozen", False) else ROOT
UI_DIR = ROOT / "ui"
DATA_DIR = Path(os.environ.get("H3STUDIO_DATA", HOME / "data"))
LONG_DIR = DATA_DIR / "long"   # saved scene states of the long video made scene by scene
LIBRARY_FILE = DATA_DIR / "library.json"
QUEUE_FILE = DATA_DIR / "queue.json"
WORKFLOWS_DIR = DATA_DIR / "workflows"
REFMODES_FILE = DATA_DIR / "refmodes.json"   # Reference Mode cards (see refmodes.py); their files are in REFMODES_DIR
REFMODES_DIR = DATA_DIR / "refmodes"
MAX_SECONDS = 30.0  # H3 itself is made for up to 15 s; longer clips are allowed, quality is the user's call

CLIENT_ID = "h3studio-" + uuid.uuid4().hex[:8]

# ComfyUI binary websocket event types
BIN_PREVIEW = 1
BIN_PREVIEW_META = 4


class Library:
    def __init__(self, path):
        self.path = path
        self.items = []
        if path.exists():
            self.items = json.loads(path.read_text(encoding="utf-8"))

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, item_id):
        return next((x for x in self.items if x["id"] == item_id), None)

    def add(self, item):
        self.items.insert(0, item)
        self.save()

    def remove(self, item_id):
        self.items = [x for x in self.items if x["id"] != item_id]
        self.save()


GEN_REQUEST_START = contextvars.ContextVar("gen_request_start", default=None)

@web.middleware
async def mark_generation_request(request, handler):
    started = time.monotonic()
    try:
        # Browser reports time spent assembling the request body, before the upload begins.
        pre = float(request.headers.get("X-Workspace-Prepare-Ms", "0")) / 1000
        if math.isfinite(pre) and 0 <= pre <= 600:
            started -= pre
    except (ValueError, TypeError):
        pass
    token = GEN_REQUEST_START.set(started)
    try:
        return await handler(request)
    finally:
        GEN_REQUEST_START.reset(token)


RH_IMAGE = contextvars.ContextVar("rh_image", default=None)   # the RunningHub client while a picture request goes to the cloud
IMAGE_TUNE_KEYS = ("cfg", "steps", "sampler", "scheduler", "shift", "refine")   # the picture settings of «Модели и LoRA»
STUDIO_MODELS = {
    "lipsync_unet": "Основная модель",
    "text_encoder": "Текстовый энкодер",
    "video_vae": "Видео VAE",
    "audio_vae": "Аудио VAE",
    "vocal_model": "MelBand (отделение вокала)",
    "pika_lora": "LoRA Pika",
    "draft_lora": "LoRA черновика (DMAD)",
}
STUDIO_PRESETS = {
    "pika": {"steps": 8, "sampler": "euler", "scheduler": "simple", "strength": 1.0},
    "draft": {"steps": 4, "sampler": "lcm", "scheduler": "simple", "strength": 1.0},
    "quality": {"steps": 12, "sampler": "er_sde", "scheduler": "beta"},
}
STUDIO_DRAFT = re.compile(r"dmad[_\-\s]?4[_\-\s]?step", re.I)
VIDEO_SCOPE = contextvars.ContextVar("video_workspace", default=None)
LONG_CAPTURE = contextvars.ContextVar("long_capture", default=None)
IMAGE_PROJECT = contextvars.ContextVar("image_project", default=None)
VIDEO_MODES = ("video", "lipsync", "refs", "actor", "swap", "action", "actionsc", "clip", "long")
VIDEO_PRESETS = {
    "video": {"main": {"steps": 8, "sampler": "res_multistep", "scheduler": "simple"},
              "draft": {"steps": 4, "sampler": "res_multistep", "scheduler": "simple"}},
    "lipsync": {"main": {"steps": 12, "split": 8, "sampler": "euler", "scheduler": "beta"}},
    "refs": {"main": {"steps": None, "sampler": None, "scheduler": None}},
    "actor": {"main": {"sampler": "er_sde"}},
    "swap": {"main": {"sampler": None}, "pika": {"steps": 8, "scheduler": "simple"}},
    "action": {"main": {"steps": 12, "split": 8, "sampler": "euler", "scheduler": "simple"}},
    "actionsc": {"main": {"steps": None, "sampler": None, "scheduler": "simple"}},
}


def video_settings_spec(mode):
    if mode in ("long", "clip"):
        roles = dict(STUDIO_MODELS)
        if mode == "clip":
            roles.update(action_dmad="LoRA DMAD (движение)", speed_slider_lora=catalog.ROLE_TITLES["speed_slider_lora"])
        return roles, STUDIO_PRESETS
    bases = ("action", "long") if mode == "actionsc" else (mode,)
    roles = {role: STUDIO_MODELS.get(role, catalog.ROLE_TITLES.get(role, role))
             for base in bases for role in catalog.MODE_ROLES[base] + catalog.MODE_OPTIONAL.get(base, [])}
    if mode in ("action", "actionsc"):
        roles["action_dmad"] = "LoRA DMAD (движение)"
    if mode == "lipsync":
        roles.pop("vocal_model", None)
    if mode == "actionsc":
        for role in ("upscaler", "action_upscaler", "vocal_model"):
            roles.pop(role, None)
    presets = dict(VIDEO_PRESETS[mode])
    presets["loras"] = {role + "_strength": None for role in roles if role.endswith("_lora") or role == "action_dmad"}
    return roles, {key: values for key, values in presets.items() if values}


def studio_project_of(form):
    project_id = form.get("studio_project_id", "")
    if not re.fullmatch(r"[a-zA-Z0-9]{1,32}", project_id):
        return None
    title = form.get("studio_project_name", "").strip()[:100] or "Проект Видеостудии"
    folder_title = form.get("studio_project_folder", "").strip()[:70] or title
    return {"id": project_id, "name": title, "folder_title": safe_project_folder(folder_title)}


def safe_project_folder(folder_title):
    folder = re.sub(r'[^\w .()-]', '_', folder_title).strip(" .")[:70].rstrip(" .") or "Проект"
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", folder.split(".", 1)[0].strip(), re.I):
        folder = "Проект " + folder
    return folder


def studio_video_name(part=None, *, draft=False, test=False):
    name = "Ролик" if part is None else f"Сцена {part + 1}"
    if test:
        return f"{name} — проба"
    if draft:
        return f"{name} — черновик"
    return name


def studio_video_paths(folder, title, suffix):
    yield folder / f"{title}{suffix}"
    number = 2
    while True:
        yield folder / f"{title} ({number}){suffix}"
        number += 1


def tag_studio_outputs(graph, project, name):
    if project:
        for node in graph.values():
            if node["class_type"] == "SaveVideo":
                node["inputs"]["filename_prefix"] = f"H3Workspace/Проекты/{project['folder']}/{name}"

class App:
    def video_settings(self, mode):
        if mode == "long":
            return self.config.get("studio_settings") or {}
        return (self.config.get("video_workspaces") or {}).get(mode) or {}

    @staticmethod
    def video_model_override(role):
        scope = VIDEO_SCOPE.get() or {}
        return ((scope.get("settings") or {}).get("models") or {}).get(role)

    def video_route(self, mode, handler):
        async def run(req):
            profile = mode
            if mode == "long":
                profile = "actionsc" if req.query.get("kind") == "action" else "clip" if req.query.get("studio") == "clip" else "long"
            active = not self.rh() and (req.query.get("studio") in ("1", "clip") or req.query.get("workspace") == "1")
            token = VIDEO_SCOPE.set({"mode": profile, "settings": self.video_settings(profile)} if active else None)
            try:
                return await handler(req)
            finally:
                VIDEO_SCOPE.reset(token)
        return run

    def video_queue_settings(self, graph, meta, scope):
        profile, settings = scope["mode"], scope["settings"]
        project = scope.get("project")
        if project and not meta.get("studio_project"):
            project = {**project, "folder": self.studio_project_folder(project), "workspace": profile}
            long_job = meta.get("long")
            part = long_job["part"] if long_job and not long_job.get("all") else None
            name = studio_video_name(part, draft=bool(long_job and long_job.get("draft")), test=bool(long_job and long_job.get("test")))
            tag_studio_outputs(graph, project, name)
            meta = {**meta, "studio_project": project, "studio_video_name": name}
        if profile in ("long", "clip", "accelerated"):
            return meta
        picks, tuning = settings.get("models") or {}, settings.get("tuning") or {}
        base_names = dict(self.model_names)
        base_names["action_dmad"] = scope.get("action_dmad")
        by_file = {base_names[r]: r for r in video_settings_spec(profile)[0] if base_names.get(r)}
        lora_strengths = tuning.get("loras") or {}
        file_inputs = ("unet_name", "clip_name", "vae_name", "lora_name", "model_name", "upscaler_model")
        for node in graph.values():
            inputs = node["inputs"]
            for key in file_inputs:
                name = inputs.get(key)
                role = by_file.get(name) if isinstance(name, str) else None
                if role in picks:
                    inputs[key] = picks[role]
                if key == "lora_name" and role and role + "_strength" in lora_strengths:
                    inputs["strength_model"] = lora_strengths[role + "_strength"]
        sampling = dict(tuning.get("draft" if profile == "video" and scope.get("draft") else "main") or {})
        split = sampling.pop("split", None)
        if profile == "swap" and scope.get("pika"):
            sampling.update(tuning.get("pika") or {})
        if profile in ("action", "lipsync"):
            steps = sampling.get("steps", 12)
            transition = split if split is not None else 8
            if transition >= steps:
                raise web.HTTPBadRequest(text="Шаг перехода должен быть меньше общего числа шагов.")
            if split is not None:
                for node in graph.values():
                    if node["class_type"] == "SplitSigmas":
                        node["inputs"]["step"] = split
                    elif node["class_type"] == "SelfLiftH3Sampler":
                        node["inputs"]["transition_step"] = split
        if sampling:
            wf.tune_sampling(graph, **sampling)
        return meta

    def studio_project_folder(self, project):
        project_id = project["id"]
        folders = dict(self.config.get("studio_project_folders") or {})
        if project_id in folders:
            return folders[project_id]
        for item in self.library.items:
            saved = item.get("studio_project") or {}
            if saved.get("id") and saved.get("folder"):
                folders.setdefault(saved["id"], saved["folder"])
        if project_id not in folders:
            used = {name.casefold() for name in folders.values()}
            roots = [self.results_dir() / "Проекты"]
            if self.output_dir:
                roots.append(Path(self.output_dir) / "H3Workspace" / "Проекты")
            base = project["folder_title"]
            folder, index = base, 2
            while folder.casefold() in used or any((root / folder).exists() for root in roots):
                folder = f"{base} ({index})"
                index += 1
            folders[project_id] = folder
        self.config.update(studio_project_folders=folders)
        return folders[project_id]

    def name_studio_output(self, item):
        project, title, f = item.get("studio_project"), item.get("studio_video_name"), item["file"]
        if not (project and title and self.output_dir and f.get("type", "output") == "output"):
            return
        expected = f"H3Workspace/Проекты/{project['folder']}"
        if f.get("subfolder", "").replace("\\", "/") != expected:
            return
        source = Path(self.output_dir) / expected / f["filename"]
        if not source.is_file() or source.name != f["filename"]:
            return
        for dest in studio_video_paths(source.parent, title, source.suffix):
            if source == dest:
                return
            try:
                if os.name == "nt":
                    source.rename(dest)  # Windows refuses to overwrite an existing destination
                else:
                    os.link(source, dest)
                    source.unlink()
                item["file"] = {**f, "filename": dest.name}
                return
            except FileExistsError:
                continue
            except OSError as e:
                self.note_error(f"Не удалось переименовать видео сцены: {e}")
                return

    def __init__(self, comfy_override=None):
        self.config = engine.Config(DATA_DIR / "config.json")
        self.comfy_override = comfy_override.rstrip("/") if comfy_override else None
        self.session = None
        self.browsers = set()
        self.saved_queue = self.load_queue()  # unfinished jobs of the previous run (asked about at start)
        self.jobs = JobStore(self.save_queue)  # prompt_id -> job dict
        self.ff_procs = {}  # prompt_id -> {proc, stopped} of montages written by ffmpeg
        self.library = Library(LIBRARY_FILE)
        self.refmodes = refmodes.Store(REFMODES_FILE, REFMODES_DIR)
        self.voices = voicelab.Store(DATA_DIR / "voicelab")
        self.reflab = reflab.Store(DATA_DIR / "reflab")
        self.output_dir = None
        self.comfy_online = False
        self.comfy_device = ("", {})
        self.process = None  # engine.ComfyProcess in managed mode
        self._bg = set()  # background tasks (kept so they are not garbage collected)
        self.installer = None
        self.setup_log = []  # last setup events, replayed to a reopened window
        self.model_names = {}  # role -> name as ComfyUI lists it
        self.missing = []  # catalog entries ComfyUI does not see
        self.skills = ag.Skills(ROOT / "skills", DATA_DIR / "skills", self.config)
        self.projects = prj.Projects(DATA_DIR / "projects")
        self.llm = ag.LlamaServer(self.llm_root(), DATA_DIR / "llama.log")
        self.agent_installer = None
        self.hw = None
        self.start_problem = None   # why the built-in ComfyUI did not start: shown on the main screen with a fix button
        self.start_busy = ""        # a repair is running now (text for the screen)
        self.rh_models = None  # model paths found in the user's RunningHub workflow
        self.monitor = monitor.Monitor()
        self.recent_errors = []  # last problems, for the report to the author

    def llm_root(self):
        if self.config.get("llm_dir"):
            return Path(self.config.get("llm_dir"))
        if self.config.get("engine") == "managed" and self.config.get("install_dir"):
            return Path(self.config.get("install_dir")) / "llm"
        return DATA_DIR.parent / "llm"

    async def llm_variant(self):
        if not self.llm.alive():
            self.llm.root = self.llm_root()  # follows the install folder chosen in setup
            self.llm.custom = self.config.get("llm_custom")
        if self.config.get("llm_variant") in ag.LLM_VARIANTS:
            return self.config.get("llm_variant")
        if self.hw is None:
            self.hw = await asyncio.to_thread(engine.detect_hardware)
        return ag.pick_variant(self.hw)

    async def stop_llm(self):
        if self.llm.alive():
            await asyncio.to_thread(self.llm.stop)

    @property
    def comfy(self):
        if self.comfy_override:
            return self.comfy_override
        if self.process:
            return self.process.url
        return self.config.get("comfy_url", "http://127.0.0.1:8188").rstrip("/")

    def comfy_root(self):
        d = self.config.get("install_dir")
        return Path(d) / catalog.COMFY_DIRNAME if d else None

    def choice(self):
        return {**catalog.DEFAULT_CHOICE, **(self.config.get("choice") or {}), **(self.config.get("choice_override") or {})}

    def modes(self):
        modes = list(self.config.get("modes") or [m for m in catalog.MODE_ROLES if m != "ltx"])
        if modes == ["ltx"]: return modes
        if "actor" not in modes and ("refs" in modes or "lipsync" in modes):
            modes.append("actor")  # same models, so set-ups made before this mode existed get it too
        if "swap" not in modes and "refs" in modes:
            modes.append("swap")   # character-swap preset: References models + a 0.16 GB LoRA, fetched by "Докачать"
        return modes + [m for m in getattr(self, "auto_modes", ()) if m not in modes]

    # ---------- ComfyUI connection ----------

    def apply_mirror(self):
        engine.HF_MIRROR = "hf-mirror.com" if self.config.get("hf_mirror") else ""

    async def h_mirror(self, req):
        on = bool((await req.json()).get("on"))
        self.config.update(hf_mirror=on)
        self.apply_mirror()
        return web.json_response({"ok": True, "on": on})

    async def h_live_preview(self, req):
        on = bool((await req.json()).get("on"))
        self.config.update(live_preview=on)
        return web.json_response({"ok": True, "on": on})

    def awake_loop(self):
        """While generations are queued or running (and for ten minutes after the last one), Windows is not allowed to go to sleep:
        a long video made scene after scene overnight must not be stopped by the power plan. The screen may still switch off."""
        import ctypes
        import time
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        last_busy = 0.0
        while True:
            if self.jobs:
                last_busy = time.time()
            keep = time.time() - last_busy < 600
            try:
                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if keep else 0))
            except Exception:
                return
            time.sleep(15)

    async def start(self, _app):
        if sys.platform == "win32":
            import threading
            threading.Thread(target=self.awake_loop, daemon=True, name="keep-awake").start()
        self.apply_mirror()
        trace = aiohttp.TraceConfig()

        async def _comfy_key(_s, _c, params):
            # key of a rented server: sent only to the ComfyUI address, never to other sites
            key = self.config.get("comfy_key")
            if params.url.host and params.url.host == urllib.parse.urlparse(self.comfy).hostname                     and urllib.parse.urlparse(self.comfy).hostname not in ("127.0.0.1", "localhost", "::1"):
                # proxies of rented servers (RunPod and others) may serve a check page to the default «Python/aiohttp» client
                params.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            if key and params.url.host and params.url.host == urllib.parse.urlparse(self.comfy).hostname:
                params.headers["X-API-Key"] = key
                params.headers["Authorization"] = f"Bearer {key}"
        trace.on_request_start.append(_comfy_key)
        self.session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=_ssl_context()), trace_configs=[trace])
        if self.config.get("engine") == "managed" and self.config.get("setup_done") and not self.comfy_override:
            if self.missing_node_packs():
                self.packs_task = asyncio.create_task(self.install_missing_packs())
            else:
                self.start_managed()
                self.watch_task = asyncio.create_task(self.watch_start())
        self.ws_task = asyncio.create_task(self.comfy_ws_loop())
        self.watchdog_task = asyncio.create_task(self.jobs_watchdog())
        self.poller_task = asyncio.create_task(self.jobs_poller())

    def missing_node_packs(self):
        """Own ComfyUI: node packs from the catalog that are not in its custom_nodes yet (a newer app version may need more)."""
        root = self.comfy_root()
        if not root:
            return []
        nodes_dir = root / "ComfyUI" / "custom_nodes"
        if not nodes_dir.is_dir():
            return []
        return [p["name"] for p in catalog.node_packs_for(self.modes()) if not engine.node_pack_present(nodes_dir,p)]

    async def install_missing_packs(self):
        """Put the missing node packs in place, then start ComfyUI. Runs in the background so the app opens at once;
        ComfyUI is started even when the download fails (no internet), only the new sections stay unavailable."""
        async def quiet(_ev):
            pass
        try:
            await engine.Installer(ROOT, self.session, quiet).install_nodes(self.comfy_root(),self.modes())
        except Exception as e:
            print(f"Не удалось докачать ноды ({type(e).__name__}): {e}", file=sys.stderr)
        if not self.process:
            self.start_managed()
            self.watch_task = asyncio.create_task(self.watch_start())

    async def watch_start(self):
        """After the program's own start of ComfyUI: wait for it; when it dies, remember WHY (the main screen shows it with the fitting button)."""
        self.start_problem = None
        try:
            await self.wait_comfy()
        except Exception as e:
            text = str(e)
            if "Torch not compiled with CUDA" in text:
                kind = "torch"
            elif re.search(r"No module named|ModuleNotFoundError", text):
                kind = "module"
            elif re.search(r"cuda|nvidia|driver", text, re.I):
                kind = "driver"
            else:
                kind = "other"
            self.start_problem = {"kind": kind, "text": text[-1500:]}

    async def h_comfy_restart(self, _req):
        """The button «Запустить ещё раз» on the main screen."""
        if self.config.get("engine") != "managed" or self.installer or getattr(self, "comfy_updating", False):
            return web.json_response({"error": "Сейчас это сделать нельзя."}, status=409)
        if self.jobs or await self.comfy_busy():
            return web.json_response({"error": "Дождитесь окончания генераций и очистки очереди, затем перезапустите ComfyUI."}, status=409)
        if getattr(self, "comfy_restarting", False):
            return web.json_response({"error": "ComfyUI уже перезапускается."}, status=409)
        self.comfy_restarting = True
        try:
            if self.process:
                await asyncio.to_thread(self.process.stop)
            self.start_managed()
            await self.watch_start()
            return web.json_response({"ok": not self.start_problem, "problem": self.start_problem})
        finally:
            self.comfy_restarting = False

    async def stop(self, _app):
        self.ws_task.cancel()
        if self.installer:
            self.installer.cancelled = True
        if self.process:
            await asyncio.to_thread(self.process.stop)
        await asyncio.to_thread(self.llm.stop)
        await self.session.close()

    def start_managed(self):
        root = self.comfy_root()
        if set(self.modes()) != {"ltx"}: engine.disable_duplicate_packs(root / "ComfyUI" / "custom_nodes")
        flags, _err = engine.parse_flags(self.config.get("comfy_flags"))
        selected = self.config.get("comfy_gpu_uuid") or ""
        available = {row[0] for row in engine.nvidia_rows("uuid")} if selected else set()
        gpu_uuid = selected if selected in available else ""
        self.comfy_device = ("", {})
        output = self.managed_output_dir()
        args = [*(flags or []), "--output-directory", str(output)]
        self.process = engine.ComfyProcess(root, DATA_DIR / "comfyui.log", args, gpu_uuid=gpu_uuid)
        self.process.start()
        self.set_output_dir(output)

    def managed_output_dir(self):
        chosen = self.config.get("comfy_output_dir")
        return Path(chosen) if chosen else (self.comfy_root() / "ComfyUI" / "output").absolute()

    def set_output_dir(self, directory):
        if directory == self.output_dir:
            return
        self.output_dir = directory
        if directory is None:
            return
        previous = self.config.get("last_comfy_output")
        if previous != str(directory):
            roots = list(self.config.get("previous_comfy_outputs") or [])
            if previous and previous not in roots:
                roots.insert(0, previous)
            self.config.update(last_comfy_output=str(directory), previous_comfy_outputs=roots)

    async def torch_state(self):
        """(torch version, CUDA works) of the built-in ComfyUI's Python, or None when it cannot be asked."""
        root = self.comfy_root()
        py = root / "python_embeded" / "python.exe"
        if not py.is_file():
            return None
        try:
            p = await asyncio.create_subprocess_exec(str(py), "-s", "-c", "import torch; print(torch.__version__, torch.cuda.is_available())",
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                                                     creationflags=engine.CREATE_NO_WINDOW, env=engine.local_env(root))
            out, _ = await asyncio.wait_for(p.communicate(), 180)
        except (OSError, asyncio.TimeoutError):
            return None
        m = re.search(r"(\S+)\s+(True|False)", out.decode("utf-8", "ignore"))
        return (m.group(1), m.group(2) == "True") if m else None

    async def fix_torch(self):
        """PyTorch of the built-in ComfyUI came without CUDA (an update or an add-on pulled the plain «processor only» build from the internet):
        ComfyUI dies at start with «Torch not compiled with CUDA enabled». Put the video-card build of the SAME version back. True when CUDA works."""
        if self.hw is None:
            self.hw = await asyncio.to_thread(engine.detect_hardware)
        cc = float(self.hw.get("compute_cap") or 0)
        if not cc:   # no NVIDIA card: the processor build is the right one
            return False
        st = await self.torch_state()
        if st and st[1]:
            return True
        ver = (st[0].split("+")[0] if st else "")
        index = "cu130" if cc >= 7.5 else "cu126"
        root = self.comfy_root()
        py = root / "python_embeded" / "python.exe"
        pins = ["torch"]   # all three come together from the CUDA index: their versions match each other (a mixed set is what the «update dependencies» file leaves behind)
        args = ["-s", "-m", "pip", "install", "--force-reinstall", "--no-deps", "--upgrade", *pins, "torchvision", "torchaudio", "--index-url", f"https://download.pytorch.org/whl/{index}"]
        self.note_error("PyTorch во встроенном ComfyUI без поддержки видеокарты: ставлю нужную версию (несколько минут, нужен интернет).")
        self.start_busy = "Ставлю PyTorch для видеокарты (несколько минут, нужен интернет). Не закрывайте программу."
        try:
            p = await asyncio.create_subprocess_exec(str(py), *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                                                     creationflags=engine.CREATE_NO_WINDOW, env=engine.local_env(root))
            await asyncio.wait_for(p.wait(), 3000)
        except (OSError, asyncio.TimeoutError) as e:
            print(f"PyTorch repair: {type(e).__name__}: {e}", file=sys.stderr)
            return False
        finally:
            self.start_busy = ""
        st = await self.torch_state()
        return bool(st and st[1])

    async def h_comfy_fix_torch(self, _req):
        """The button «Починить ComfyUI (видеокарта)»: the check and the repair above, then ComfyUI starts again."""
        if self.config.get("engine") != "managed":
            return web.json_response({"error": "Это работает только для встроенного ComfyUI. У вашего собственного ComfyUI PyTorch чините там, где он стоит."}, status=400)
        if self.installer or getattr(self, "comfy_updating", False):
            return web.json_response({"error": "Сейчас идёт установка или обновление. Дождитесь конца."}, status=409)
        self.comfy_updating = True
        try:
            if self.process:
                await asyncio.to_thread(self.process.stop)
            before = await self.torch_state()
            ok = await self.fix_torch()
            after = await self.torch_state()
            self.start_managed()
            try:
                await self.wait_comfy(torch_fix=False)
            except Exception as e:
                return web.json_response({"error": "ComfyUI не запустился после проверки PyTorch.\n" + str(e)[:1500], "torch_before": before, "torch_after": after}, status=500)
            self.start_problem = None
            return web.json_response({"ok": True, "fixed": ok, "torch_before": before, "torch_after": after})
        finally:
            self.comfy_updating = False

    async def wait_comfy(self, timeout=300, torch_fix=True):
        """Wait until ComfyUI answers; raise with its log if the process died."""
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            if self.process and not self.process.alive():
                tail = self.process.log_tail()
                if torch_fix and "Torch not compiled with CUDA" in tail and self.config.get("engine") == "managed":   # the plain PyTorch got in: put the video-card one back and start again
                    torch_fix = False
                    if await self.fix_torch():
                        self.start_managed()
                        end = loop.time() + timeout
                        continue
                hint = ("\n\nПохоже, проблема в драйвере видеокарты. Обновите драйвер NVIDIA (nvidia.com/drivers), "
                        "перезагрузите компьютер и нажмите «Продолжить».") if re.search(r"cuda|nvidia|driver", tail, re.I) else ""
                raise RuntimeError("ComfyUI не запустился:\n" + tail + hint)
            try:
                await self.system_stats()
                return
            except Exception:
                await asyncio.sleep(2)
        raise RuntimeError("ComfyUI долго не отвечает:\n" + (self.process.log_tail() if self.process else ""))

    async def resolve_models(self):
        """Match the chosen model files against what ComfyUI sees (any subfolder)."""
        visible, checked = {}, set()
        for cat in {v["category"] for variants in catalog.VARIANTS.values() for v in variants.values()}:
            try:
                status, lst = await self.comfy_json("GET", f"/models/{cat}")
                if status == 200 and isinstance(lst,list): checked.add(cat)
                else: lst=[]
            except Exception:
                lst = []
            visible[cat] = lst or []
        self.visible = {cat: {n.replace("/", "\\").split("\\")[-1] for n in lst} for cat, lst in visible.items()}
        names, found, entries = {}, set(), {}
        for role, variant in self.choice().items():
            entry = entries[role] = catalog.model_entry(role, variant)
            picked = (self.config.get("model_pick") or {}).get(role) if not self.locked() else None  # a file the user chose by hand (never in «Я новичок»: the set is fixed)
            def seen(file):
                ok = {file, *catalog.FILE_ALIASES.get(file, ())}  # same file under another name (e.g. upscaler from Hugging Face)
                return next((n for n in visible[entry["category"]] if n.replace("/", "\\").split("\\")[-1] in ok), None)
            others = {v["file"] for r, vs in catalog.VARIANTS.items() if r != role for v in vs.values()}
            if picked and role not in catalog.IMAGE_MODEL_ROLES:
                filename = picked.replace("/", "\\").split("\\")[-1]
                own = {v["file"] for v in catalog.VARIANTS[role].values()}
                if filename in others and filename not in own:
                    picked = None
            hit = picked if picked in visible[entry["category"]] else seen(entry["file"])
            if not hit and role not in (self.config.get("choice_override") or {}):  # another variant the user already has (v1.3 instead of v2); never for a version picked by hand
                hit = next(filter(None, (seen(v["file"]) for v in catalog.VARIANTS[role].values())), None)
            names[role] = hit or entry["name"]
            if hit:
                found.add(role)
        # modes added after a set-up was made: with your own ComfyUI they switch on by themselves when the files are there
        self.auto_modes = {m for m in ("krea", "kreareal", "qwen", "flux", "h3img", "moss", "upscale", "long") if self.config.get("engine") == "external"
                           and all(r in found for r in catalog.MODE_ROLES[m])}
        # Reference Studio shares Ref2V with other workflows. If the active loader
        # already sees the complete set, no separate setup flag or install is needed.
        if self.config.get("engine") != "cloud" and all(r in found for r in catalog.MODE_ROLES["refs"]):
            self.auto_modes.add("refs")
        if self.config.get("engine") != "cloud" and all(r in found for r in catalog.MODE_ROLES["ideogram"]):
            self.auto_modes.add("ideogram")
        if self.config.get("engine") == "external" and any(all(r in found for r in ltx.roles(ltx.params({"profile":p}))) for p in ("q2","q4","int8","bf16")):
            self.auto_modes.add("ltx")
        needed = catalog.roles_for(self.modes())
        missing = [entries[r] for r in needed if r in entries and r not in found]
        self.model_names, self.missing = names, missing
        self.model_found, self.model_checked = found, checked
        return names, missing

    async def comfy_json(self, method, path, **kw):
        async with self.session.request(method, self.comfy + path, **kw) as r:
            if r.status == 401:   # the server (or its proxy) wants a login and password
                raise AuthNeeded("сервер просит логин и пароль")
            body = await r.text()
            try:
                data = json.loads(body) if body else None
            except ValueError:
                snippet = re.sub(r"<[^>]+>|\s+", " ", body).strip()[:160]
                raise ValueError(f"сервер ответил не ComfyUI-данными (HTTP {r.status}): «{snippet}»") from None
            return r.status, data

    async def system_stats(self):
        # a rented server behind a proxy (and a VPN) can answer slower than 8 seconds
        remote = urllib.parse.urlparse(self.comfy).hostname not in ("127.0.0.1", "localhost", "::1", None)
        t_stats, t_queue = (30, 20) if remote else (8, 8)
        try:
            status, data = await self.comfy_json("GET", "/system_stats", timeout=aiohttp.ClientTimeout(total=t_stats))
            if status != 200 or not isinstance(data, dict) or "system" not in data:
                raise ValueError("no stats")
        except AuthNeeded:
            raise
        except Exception:
            # some builds hide or slow down /system_stats; a queue answer still means ComfyUI is alive
            status, _ = await self.comfy_json("GET", "/queue", timeout=aiohttp.ClientTimeout(total=t_queue))
            if status != 200:
                raise
            data = {"system": {}, "devices": []}
        argv = data["system"].get("argv", [])
        if self.config.get("engine") == "external":
            if remote:
                self.set_output_dir(None)
            elif argv:
                self.set_output_dir(engine.local_output_from_argv(argv))
        self.comfy_device = (self.comfy, (data.get("devices") or [{}])[0])
        return data

    async def comfy_ws_loop(self):
        while True:
            if not self.config.get("setup_done") and not self.comfy_override:
                await asyncio.sleep(2)
                continue
            ws_url = self.comfy.replace("http", "ws", 1) + f"/ws?clientId={CLIENT_ID}"
            try:
                async with self.session.ws_connect(ws_url, max_msg_size=0, heartbeat=20) as ws:
                    self.comfy_online = True
                    await self.resolve_models()
                    await self.broadcast({"type": "engine", "online": True})
                    await self.warn_weak_gpu()
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            await self.on_comfy_event(json.loads(msg.data))
                        elif msg.type == aiohttp.WSMsgType.BINARY:
                            await self.on_comfy_binary(msg.data)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            if self.comfy_online:
                self.comfy_online = False
                await self.broadcast({"type": "engine", "online": False})
            await asyncio.sleep(2)

    async def warn_weak_gpu(self):
        """The 'max' profile (full ~32 GB Singularity) is meant for 24 GB cards. Say so once per run on a weaker card."""
        if getattr(self, "_weak_warned", False) or self.config.get("choice", {}).get("lipsync_unet") != "full":
            return
        try:
            if self.hw is None:
                self.hw = await asyncio.to_thread(engine.detect_hardware)
            vram = self.hw.get("vram_gb") or 0
        except Exception:
            return
        if 0 < vram < 24:
            self._weak_warned = True
            text = (f"Выбрана самая тяжёлая модель (профиль «Максимум»), а у видеокарты {vram:g} ГБ памяти: "
                    "генерация может зависать на первом шаге. Откройте «Настройки», выберите для Lipsync/Референсов "
                    "облегчённую версию (pruned) и скачайте её.")
            self.note_error(text)
            await self.broadcast({"type": "notice", "text": text})

    async def on_comfy_binary(self, data):
        if len(data) < 8:
            return
        kind = struct.unpack(">I", data[:4])[0]
        if kind == BIN_PREVIEW:
            image = data[8:]
        elif kind == BIN_PREVIEW_META:
            meta_len = struct.unpack(">I", data[4:8])[0]
            meta = json.loads(data[8:8 + meta_len])
            if meta.get("prompt_id") not in self.jobs:
                return
            image = data[8 + meta_len:]
        else:
            return
        if not any(j["state"] == "running" for j in self.jobs.values()):
            return
        for b in list(self.browsers):
            try:
                await b.send_bytes(image)
            except Exception:
                self.browsers.discard(b)

    async def on_comfy_event(self, msg):
        t, d = msg.get("type"), msg.get("data") or {}
        if t == "kj_preview_override":   # animated live preview of KJNodes (no prompt id in it: it belongs to the running job)
            run = next((j for j in self.jobs.values() if j["state"] == "running"), None)
            if run and d.get("image"):
                await self.broadcast({"type": "preview_anim", "prompt_id": run["prompt_id"], "image": d["image"],
                                      "mime": d.get("mime") or "image/jpeg", "step": d.get("step"), "total": d.get("total")})
            return
        render = getattr(self, "drama3_render", None)
        if render and render.get("pid") and render["pid"] == d.get("prompt_id"):
            self.drama3_event(render, t, d)
        job = self.jobs.get(d.get("prompt_id"))
        if not job:
            return
        pid = job["prompt_id"]
        if t in ("execution_start", "executing", "progress"):
            job["last_ev"] = asyncio.get_event_loop().time()
        if t == "execution_start":
            job["state"] = "running"
            job["t_exec"] = asyncio.get_event_loop().time()
            await self.send_stage(job, "load")
        elif t == "execution_cached":
            clock = getattr(self, "_generation_clocks", {}).get(pid)
            if clock and any(job["stages"].get(str(n)) in ("sample", "sample2") for n in d.get("nodes", [])):
                clock.cached_sampler = True
        elif t == "executing" and d.get("node"):
            stage = job["stages"].get(d["node"])
            if stage:
                await self.send_stage(job, stage, node=d["node"])
        elif t == "progress":
            stage = job["stages"].get(str(d.get("node")), job.get("stage"))
            if stage in ("sample", "sample2"):
                await self.send_stage(job, stage, d.get("value"), d.get("max"), node=str(d.get("node")))
        elif t == "execution_success":
            await self.finish_job(job)
        elif t == "execution_error":
            job["state"] = "error"
            self.note_error(f'Ошибка генерации, узел {d.get("node_type", "")}: {d.get("exception_message", "").strip()}')
            hint = self.model_hint((job.get("meta") or {}).get("mode", ""), d.get("exception_message", ""))
            await self.broadcast({"type": "error", "prompt_id": pid,
                                  "message": f'{d.get("node_type", "")}: {d.get("exception_message", "").strip()}' + hint})
            self.jobs.pop(pid, None)
        elif t == "execution_interrupted":
            await self.broadcast({"type": "interrupted", "prompt_id": pid})
            self.jobs.pop(pid, None)

    def generation_history(self):
        # Separate timing-only file, no settings, personal media, or workflow edits.
        if "_generation_history" not in self.__dict__:
            try:
                value = json.loads((DATA_DIR / "generation_timing.json").read_text(encoding="utf-8"))
                self._generation_history = value if isinstance(value, dict) else {}
            except (OSError, ValueError):
                self._generation_history = {}
        return self._generation_history

    def remember_generation_timing(self, timing):
        if not timing.get("trainable") or not timing.get("execution"):
            return
        history = self.generation_history()
        key = timing["profile"]
        rows = history.pop(key, [])
        history[key] = ([r for r in rows if isinstance(r, dict)] if isinstance(rows,list) else [])[-7:] + [timing]
        for old in list(history)[:-128]:
            history.pop(old,None)
        path = DATA_DIR / "generation_timing.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(history,ensure_ascii=False),encoding="utf-8")
        tmp.replace(path)

    async def start_generation_clock(self, pid, graph, provider="local", submitted=None, meta=None):
        job = self.jobs.get(pid)
        if not job and meta is None:
            return
        try:
            now = time.monotonic()
            submitted = submitted if submitted is not None else now
            started = GEN_REQUEST_START.get()
            if started is None:
                started = submitted
            key = genclock.profile_key(graph, (job or {}).get("meta") or meta or {}, provider,
                                       self.config.get("comfy_gpu_uuid") or self.config.get("rh_instance") or "")
            history = self.generation_history().get(key, [])
            if not isinstance(history,list):history=[]
            history = [r for r in history if isinstance(r,dict) and r.get("trainable") and r.get("execution") and isinstance(r.get("phases"),list)][-8:]
            clock = genclock.RunClock(started, submitted, key, history, provider)
            self.__dict__.setdefault("_generation_clocks", {})[pid] = clock
            await self.broadcast({"type": "stage", "prompt_id": pid,
                                  "stage": "cloud_queued" if provider == "cloud" else "queued",
                                  "step": None, "max": None})
        except Exception as exc:
            self.note_error(f"Не удалось начать измерение времени: {exc}")

    async def send_stage(self, job, stage, step=None, total=None, node=None):
        job["stage"] = stage
        msg = {"type": "stage", "prompt_id": job["prompt_id"], "stage": stage, "step": step, "max": total}
        sc = job.get("scenes")
        if sc and node is not None and str(node) in sc.get("map", {}):
            job["scene_now"] = sc["map"][str(node)] + 1
        if sc and job.get("scene_now"):
            msg.update(scene=job["scene_now"], scenes=sc["n"])
        await self.broadcast(msg)

    async def finish_job(self, job):
        pid = job["prompt_id"]
        self.jobs.pop(pid, None)
        if pid in getattr(self, "_generation_clocks", {}):
            await self.send_stage(job, "archive")
        # ComfyUI sends «success» a moment BEFORE it writes the result into its history (it still registers the files); on a busy or
        # slow machine the first look is empty although the video is already in the output folder: look again for up to ~40 seconds
        outputs = {}
        for attempt in range(40):
            try:
                _, hist = await self.comfy_json("GET", f"/history/{pid}")
            except Exception:
                hist = None
            outputs = (hist or {}).get(pid, {}).get("outputs", {})
            if outputs:
                break
            await asyncio.sleep(1)
        tagged = [(nid, f) for nid, out in outputs.items() for lst in out.values() if isinstance(lst, list)
                  for f in lst if isinstance(f, dict) and "filename" in f]
        files = [f for _, f in tagged]
        node_of = {id(f): nid for nid, f in tagged}
        if (job.get("meta") or {}).get("_inpaint_blend"):
            await self.finish_inpaint_blend(job, outputs)
            return
        if (job.get("meta") or {}).get("td"):   # a 3D model: the path of the file is in the text output of Save 3D
            await self.finish_td(job, outputs)
            return
        ic = (job.get("meta") or {}).get("icons")
        if ic:   # animated icons: frames, sprite sheet, WEBP and Telegram sticker go to their own folder, not frame by frame into the Library
            await self.finish_icons(job, ic, files)
            return
        videos = [f for f in files if f["filename"].lower().endswith((".mp4", ".webm", ".mkv", ".mov"))]
        videos = [f for f in videos if f.get("type", "output") == "output"] or videos  # not the previews of loaded clips
        lg = (job.get("meta") or {}).get("long")
        if lg and not lg.get("test"):  # a scene of the long video: keep the tail of its latent for the next scene (not for a size test)
            lat = next((f for f in files if f["filename"].lower().endswith(".latent")), None)
            if lat and videos:
                try:
                    async with self.session.get(self.comfy + "/view", params={
                            "filename": lat["filename"], "subfolder": lat.get("subfolder", ""), "type": lat.get("type", "output")}) as r:
                        body = await r.read()
                    if r.status == 200 and body:
                        d = LONG_DIR / lg["run"]
                        d.mkdir(parents=True, exist_ok=True)
                        sfx = "_d" if lg.get("draft") else ""
                        (d / f"state_{lg['part']}{sfx}.latent").write_bytes(body)
                        (d / f"state_{lg['part']}{sfx}.json").write_text(
                            json.dumps({"res": (job.get("meta") or {}).get("res", ""), "kind": lg.get("kind", "")}, ensure_ascii=False), encoding="utf-8")
                except Exception as e:
                    self.note_error(f"Не удалось сохранить состояние сцены: {e}")
        images = [f for f in files if f["filename"].lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
                  and f.get("type", "output") == "output"]
        if not videos and not images:
            self.note_error("ComfyUI закончил работу, но не вернул ни видео, ни изображение")
            await self.broadcast({"type": "error", "prompt_id": pid, "message": "ComfyUI не вернул ни видео, ни изображение"})
            return
        if videos:
            picked = [videos[-1] if job.get("last_output") else videos[0]]
        else:  # a workflow that makes pictures: every saved picture goes to the library
            picked = images[:12]
            def order(f):  # the glued sheet first, then the frames 1, 2, 3...
                t = str((job.get("titles") or {}).get(node_of.get(id(f)), ""))
                return (0 if t.startswith("Лист") else 1, t)
            picked.sort(key=order)
        secs = round(max(0.0, asyncio.get_event_loop().time() - (job.get("t_exec") or job["t0"])), 1) if job.get("t_exec") or job.get("t0") else None
        items = []
        for f in picked:
            item = dict(job["meta"], id=uuid.uuid4().hex[:12], prompt_id=pid,
                        date=datetime.now().isoformat(timespec="seconds"), fav=False, file=f,
                        ext=Path(f["filename"]).suffix.lstrip(".").lower() or "mp4")
            if secs is not None and item.get("secs") is None:
                item["secs"] = secs
            if not videos:
                item["kind"] = "image"
                title = (job.get("titles") or {}).get(node_of.get(id(f)), "")  # "Результат: апскейл (после…)" -> "апскейл"
                label = re.split(r"\s*[(\[]", title.split(":")[-1].strip())[0].strip()[:24]
                if label:
                    item["label"] = label
            meta = f.get("metadata") or {}
            if meta.get("width") and meta.get("height") and not (item.get("mode") == "upscale" and item.get("res")):
                item["res"] = f'{meta["width"]}×{meta["height"]}'
            if videos:
                self.name_studio_output(item)
            self.remember_item_output(item)
            self.library.add(item)
            await self.archive_item(item)
            items.append(self.public(item))
        await self.broadcast({"type": "done", "prompt_id": pid, "item": items[0], "items": items})

    async def broadcast(self, payload):
        pid = payload.get("prompt_id")
        clocks = getattr(self, "_generation_clocks", {})
        clock = clocks.get(pid)
        kind = payload.get("type")
        try:
            if clock is not None:
                now = time.monotonic()
                if kind == "stage":
                    clock.event(payload.get("stage"), now, step=payload.get("step"), total=payload.get("max"), scene=payload.get("scene"))
                    payload = {**payload, "timing": clock.view(now)}
                elif kind == "ffprog":
                    clock.event("ffmpeg",now,step=payload.get("pct"),total=100)
                    payload={**payload,"timing":clock.view(now)}
                elif kind in ("done", "error", "interrupted"):
                    timing = clock.finish(now)
                    clocks.pop(pid, None)
                    payload = {**payload, "timing": timing}
                    if kind == "done":
                        try:
                            self.remember_generation_timing(timing)
                        except OSError as exc:
                            self.note_error(f"Не удалось обновить историю длительности: {exc}")
                        # Keep media and existing metadata intact; the new timing is an additional field.
                        results = payload.get("items") or ([payload["item"]] if payload.get("item") else [])
                        changed = False
                        for item in results:
                            if not isinstance(item, dict):
                                continue
                            item["timing"] = timing
                            saved = self.library.get(item.get("id"))
                            if saved is not None:
                                saved["timing"] = timing
                                changed = True
                        if payload.get("item") and isinstance(payload["item"], dict):
                            payload["item"]["timing"] = timing
                        if changed:
                            try:
                                self.library.save()
                            except OSError as exc:
                                self.note_error(f"Не удалось сохранить время генерации: {exc}")
        except Exception as exc:
            self.note_error(f"Ошибка учёта времени, генерация не затронута: {exc}")
        if payload.get("type") == "error" and isinstance(payload.get("message"), str):   # every error goes to the screen with a plain explanation
            payload = {**payload, "message": errorhelp.explain(payload["message"])}
        text = json.dumps(payload, ensure_ascii=False)
        for b in list(self.browsers):
            try:
                await b.send_str(text)
            except Exception:
                self.browsers.discard(b)

    # ---------- helpers ----------

    def public(self, item):
        p = self.file_path(item)
        # a video deleted from disk stays in the list until the user removes it, but is marked
        return {k: v for k, v in item.items() if k != "file"} | {"url": f"/api/file/{item['id']}",
                                                                 "missing": bool(p) and not p.exists()}

    def file_path(self, item):
        if item["file"].get("type") == "local":
            return Path(item["file"]["path"])
        orig = None
        file = item["file"]
        if file.get("type") == "output":
            roots = [file.get("output_root"), self.output_dir, *(self.config.get("previous_comfy_outputs") or [])]
            relative = Path(file.get("subfolder", "")) / file["filename"]
            if relative.anchor or ".." in relative.parts:
                return None
            for root in dict.fromkeys(Path(root) for root in roots if root):
                candidate = root / relative
                if candidate.is_file():
                    return candidate
                if orig is None:
                    orig = candidate
        local = item.get("local")   # the program's own copy: it stays when ComfyUI's output folder is cleaned
        if local and Path(local).exists():
            return Path(local)
        return orig

    def remember_item_output(self, item):
        if self.output_dir and item["file"].get("type") == "output":
            item["file"]["output_root"] = str(self.output_dir)

    # ---------- own copies of the results (they must not vanish when ComfyUI's output folder is cleaned) ----------

    def default_results_dir(self):
        """Videos\\Minimax H3\\output in the user's folder: it does not depend on where the program lies and survives updates."""
        return Path.home() / "Videos" / "Minimax H3" / "output"

    def results_dir(self):
        d = self.config.get("results_dir")
        return Path(d) if d else self.default_results_dir()

    def keep_copies(self):
        """Own copies of the results. «Я новичок» keeps them as before; with the user's own ComfyUI there is NO copy by default (its output
        folder is the one place of the files, a second copy would only be a duplicate); the user can switch a copy on and choose its folder."""
        v = self.config.get("keep_copies")
        if v is not None:
            return bool(v)
        return self.config.get("engine") != "external"

    def project_results_path(self, project_id):
        chosen = (self.config.get("studio_project_paths") or {}).get(project_id)
        return Path(chosen) if chosen else None

    async def archive_item(self, item):
        """Copy the finished file of a library item into the program's own results folder."""
        project = item.get("studio_project")
        chosen = self.project_results_path(project["id"]) if project else None
        existing = self.file_path(item) if project and not chosen else None
        if not (chosen or (project and not (existing and existing.is_file())) or self.keep_copies()):
            return False
        if item.get("local") and Path(item["local"]).is_file():
            return False
        f = item["file"]
        if f.get("type") == "local":
            return False
        reserved = None
        try:
            dest_dir = chosen or self.results_dir()
            if project and not chosen:
                dest_dir = dest_dir / "Проекты" / project["folder"]
            dest_dir.mkdir(parents=True, exist_ok=True)
            src = self.file_path(item) if f.get("type") == "output" else None
            if src and src.is_file() and src.parent == dest_dir:
                return False
            dest = dest_dir / f"{str(item.get('date', ''))[:10].replace('-', '')}_{item['id']}_{f['filename']}"
            title = item.get("studio_video_name") if project else None
            if not title and item.get("mode") == "ltx":
                candidate = item.get("result_name", "")
                if isinstance(candidate,str) and re.fullmatch(r"[\w-]{1,76}",candidate):
                    title = candidate
            if title:
                for candidate in studio_video_paths(dest_dir, title, Path(f["filename"]).suffix):
                    try:
                        candidate.touch(exist_ok=False)
                    except FileExistsError:
                        continue
                    dest = reserved = candidate
                    break
            if src and src.is_file():
                await asyncio.to_thread(shutil.copy2, src, dest)
            else:   # output folder unknown (own ComfyUI): take the file from ComfyUI itself
                params = {"filename": f["filename"], "subfolder": f.get("subfolder", ""), "type": f.get("type", "output")}
                async with self.session.get(self.comfy + "/view", params=params) as r:
                    if r.status != 200:
                        return False
                    with open(dest, "wb") as out:
                        async for chunk in r.content.iter_chunked(1 << 20):
                            out.write(chunk)
            item["local"] = str(dest)
            reserved = None
            self.library.save()
            return True
        except Exception as e:
            self.note_error(f"Не удалось сохранить копию результата: {e}")
            return False
        finally:
            if reserved:
                try:
                    reserved.unlink(missing_ok=True)
                except OSError as e:
                    self.note_error(f"Не удалось убрать неполную копию результата: {e}")

    async def upload_state(self, path, name):
        """Put a saved scene state (.latent) into ComfyUI's input folder, where its LoadLatent node looks for it."""
        data = aiohttp.FormData()
        data.add_field("image", path.read_bytes(), filename=name, content_type="application/octet-stream")
        data.add_field("type", "input")
        data.add_field("overwrite", "true")
        status, res = await self.comfy_json("POST", "/upload/image", data=data)
        if status != 200:
            raise web.HTTPBadGateway(text="Не удалось передать состояние сцены в ComfyUI")
        return res["name"]

    async def upload_input(self, field, rh=None):
        """Put an image/audio/video file into ComfyUI's input/h3studio folder (or upload it to RunningHub)."""
        data = aiohttp.FormData()
        name = f"h3s_{uuid.uuid4().hex[:8]}{Path(field.filename or 'img.png').suffix or '.png'}"
        content_type = field.headers.get("Content-Type", "application/octet-stream")
        raw = await field.read()
        if capture := LONG_CAPTURE.get():
            capture["refs"][field.name] = (Path(field.filename or "x.png").suffix.lower() or ".png", raw)
        if rh:
            try:
                return await rh.upload(name, raw, content_type)
            except cloud.CloudError as e:
                raise web.HTTPBadGateway(text=str(e))
        data.add_field("image", raw, filename=name, content_type=content_type)
        data.add_field("subfolder", "h3studio")
        data.add_field("type", "input")
        status, res = await self.comfy_json("POST", "/upload/image", data=data)
        if status != 200:
            raise web.HTTPBadGateway(text="Не удалось загрузить файл в ComfyUI")
        return f'{res["subfolder"]}/{res["name"]}' if res.get("subfolder") else res["name"]

    # ---------- HTTP handlers ----------

    def ext_python(self):
        """The Python of the user's OWN ComfyUI, when it can be found by its folder (portable, venv); '' when unknown. Only shown in a hint: never run."""
        raw = (self.config.get("own_comfy_dir") or "").strip()
        if not raw:
            return ""
        d = Path(raw)
        for c in (d / "python_embeded" / "python.exe", d.parent / "python_embeded" / "python.exe", d / "venv" / "Scripts" / "python.exe",
                  d / ".venv" / "Scripts" / "python.exe", d / "ComfyUI" / "venv" / "Scripts" / "python.exe"):
            try:
                if c.is_file():
                    return str(c)
            except OSError:
                pass
        return ""

    async def h_status(self, _req):
        base = {"configured": bool(self.config.configured or self.comfy_override),
                "engine": self.config.get("engine"), "full_mode": bool(self.config.get("full_mode")), "installing": bool(self.installer),
                "saved_modes": self.config.get("modes") or [],
                "start_problem": self.start_problem, "start_busy": self.start_busy,
                "ext_python": self.ext_python() if self.config.get("engine") == "external" else "",
                # the name of a rented server (never the login or the password): the UI shows plainly which engine is in use
                "server_host": (urllib.parse.urlparse(self.comfy).hostname or "") if self.config.get("engine") == "external"
                               and urllib.parse.urlparse(self.comfy).hostname not in ("127.0.0.1", "localhost", "::1", None) else ""}
        if self.config.get("engine") == "cloud":
            return web.json_response({
                **base,
                "online": False,
                "cloud_only": True,
                "has_rh_key": bool(self.config.get("rh_key")),
                "rh_host": self.config.get("rh_host", "ai"),
                "paths": {"assistant": str(self.llm.root), "data": str(DATA_DIR)},
            })
        try:
            stats = await self.system_stats()
        except Exception:
            return web.json_response({**base, "online": False})
        dev = (stats.get("devices") or [{}])[0]
        await self.resolve_models()
        missing = {m["role"] for m in self.missing}
        needed = catalog.roles_for(self.modes())
        models = [{"role": role, "title": catalog.ROLE_TITLES[role], "name": self.model_names[role],
                   "category": catalog.VARIANTS[role][variant]["category"],
                   "folder": catalog.VARIANTS[role][variant]["category"], "marks": catalog.marks_text(role),
                   "file": catalog.VARIANTS[role][variant]["file"], "url": engine.mirrored(catalog.VARIANTS[role][variant]["url"]),
                   "size": catalog.VARIANTS[role][variant]["size"], "have": role not in missing,
                    "gated": bool(catalog.VARIANTS[role][variant].get("gated")),
                   "needed": role in needed, "picked": role in (self.config.get("model_pick") or {}),
                   "modes": [m for m, roles in catalog.MODE_ROLES.items() if role in roles],
                   "variants": [{"key": k, "label": catalog.VARIANT_LABELS.get(role, {}).get(k, k), "size": v["size"],
                                 "current": k == variant, "have": v["file"] in getattr(self, "visible", {}).get(v["category"], ())}
                                for k, v in catalog.VARIANTS[role].items()] if len(catalog.VARIANTS[role]) > 1 else []}
                  for role, variant in self.choice().items() if role in needed]
        choice = self.choice()
        add_modes = {m: round((catalog.plan_size(choice, self.modes() + [m]) - catalog.plan_size(choice, self.modes())) / 1e9, 1)   # gigabytes (plan_size is in bytes)
                     for m in catalog.MODE_ROLES if m not in self.modes()}
        return web.json_response({
            **base, "online": True, "cpu_only": str(dev.get("type", "")).lower() == "cpu", "modes": self.modes(), "add_modes": add_modes, "hf_mirror": bool(self.config.get("hf_mirror")), "live_preview": bool(self.config.get("live_preview", True)),
            "offer_modes": [{"mode": m, "gb": add_modes[m]} for m in catalog.OFFER_MODES
                            if m in add_modes and m not in (self.config.get("offered_modes") or [])],
            "gpu": gpu_name(dev.get("name", "")),
            "vram_total": dev.get("vram_total"), "vram_free": dev.get("vram_free"),
            "comfy_version": stats["system"].get("comfyui_version"),
            "output_dir": str(self.output_dir) if self.output_dir else None,
            "paths": {"install": self.config.get("install_dir"), "models": self.config.get("models_dir"),
                      "ext_models": self.config.get("ext_models_dir"),
                      "model_download": str(self.comfy_root() / "ComfyUI" / "models") if self.config.get("engine")=="managed" and self.comfy_root() else (self.config.get("ext_models_dir") if urllib.parse.urlparse(self.comfy).hostname in ("127.0.0.1","localhost","::1") else None),
                      "assistant": str(self.llm.root), "data": str(DATA_DIR)},
            "models": models,
        })

    async def nodes_status(self):
        """Which custom nodes the chosen sections need, and whether this ComfyUI knows them."""
        modes = set(self.modes())
        out = []
        for c in catalog.NODE_CHECKS:
            used = [m for m in c["modes"] if m in modes]
            if not used:
                continue
            have = True
            for cls in c["classes"]:
                try:
                    status, data = await self.comfy_json("GET", f"/object_info/{cls}", timeout=aiohttp.ClientTimeout(total=8))
                    have = have and status == 200 and isinstance(data, dict) and cls in data
                except Exception:
                    have = False
            repo = catalog.node_repo(c["pack"])
            out.append({"pack": c["pack"], "have": have, "optional": c["optional"], "why": c["why"], "modes": used,
                        "url": f"https://github.com/{repo}"})
        return out

    async def h_nodes(self, _req):
        try:
            return web.json_response({"nodes": await self.nodes_status()})
        except aiohttp.ClientError:
            return web.json_response({"error": "ComfyUI не отвечает"}, status=503)

    async def h_nodes_install(self, req):
        """Own ComfyUI: put the missing node packs into its custom_nodes (the user gives the folder once; it is remembered).
        ComfyUI has to be restarted afterwards - it only reads custom_nodes at start."""
        import zipfile
        if self.config.get("engine") != "external":
            return web.json_response({"error": "Эта кнопка только для своего ComfyUI. Во встроенном ноды ставятся сами."}, status=400)
        try:
            body = await req.json()
        except Exception:
            body = {}
        raw = str(body.get("dir") or self.config.get("own_comfy_dir") or "").strip().strip('"')
        if not raw:
            return web.json_response({"error": "Укажите папку вашего ComfyUI (где лежит папка custom_nodes)."}, status=400)
        base = Path(raw)
        nodes_dir = next((c for c in (base / "custom_nodes", base / "ComfyUI" / "custom_nodes") if c.is_dir()), None)
        if not nodes_dir:
            return web.json_response({"error": "В этой папке нет custom_nodes. Укажите папку ComfyUI, в которой лежит custom_nodes (у портативной версии это ComfyUI_windows_portable\\ComfyUI)."}, status=400)
        try:
            missing = {n["pack"] for n in await self.nodes_status() if not n["have"]}
        except aiohttp.ClientError:
            return web.json_response({"error": "ComfyUI не отвечает: запустите его, чтобы программа увидела, каких нод не хватает."}, status=503)
        packs = [p for p in catalog.node_packs_for(self.modes()) if p["name"] in missing]
        py = next((c for c in (nodes_dir.parent.parent / "python_embeded" / "python.exe", nodes_dir.parent / "python_embeded" / "python.exe") if c.exists()), None)
        done, skipped, failed = [], [], []
        for pack in packs:
            target = nodes_dir / pack["name"]
            if engine.node_pack_present(nodes_dir,pack):
                skipped.append(pack["name"])   # the folder is there, ComfyUI just has not loaded it: a restart is needed
                continue
            zpath = nodes_dir.parent / f'_h3_{pack["name"]}.zip'
            ok = False
            for url in (f'https://github.com/{pack["repo"]}/archive/{pack["commit"]}.zip',
                        f'https://codeload.github.com/{pack["repo"]}/zip/{pack["commit"]}'):
                try:
                    async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=300)) as r:
                        if r.status != 200:
                            continue
                        zpath.write_bytes(await r.read())
                    if pack.get("ltx_safe"):
                        await asyncio.to_thread(engine.extract_ltx_node_pack,zpath,nodes_dir,pack)
                    else:
                        with zipfile.ZipFile(zpath) as z:
                            top = z.namelist()[0].split("/")[0]
                            z.extractall(nodes_dir)
                        (nodes_dir / top).rename(target)
                    ok = True
                    break
                except Exception as e:
                    print(f"Нода {pack['name']}: {type(e).__name__}: {e}", file=sys.stderr)
            zpath.unlink(missing_ok=True)
            if not ok:
                failed.append(pack["name"])
                continue
            done.append(pack["name"])
            req_txt = target / "requirements.txt"
            if pack.get("ltx_safe"):
                if pack["name"]=="ComfyUI-GGUF":
                    # LTX has a scoped installer with an explicit restart/repair flow.
                    if not py or not await engine.gguf_dependency_ok(py,os.environ.copy()):failed.append("GGUF: установите библиотеку gguf через «Модели и файлы» в LTX")
                continue
            if py and req_txt.exists() and req_txt.read_text(encoding="utf-8", errors="ignore").strip():
                proc = await asyncio.create_subprocess_exec(str(py), "-s", "-m", "pip", "install", "-r", str(req_txt),
                                                            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                                                            creationflags=engine.CREATE_NO_WINDOW)
                await proc.wait()
        self.config.update(own_comfy_dir=raw)
        return web.json_response({"ok": not failed, "installed": done, "need_restart": skipped, "failed": failed, "pip": bool(py)})

    async def h_local_models(self, req):
        return await localmodels.handle(self, ROOT, req)

    async def h_models_files(self, req):
        """Files ComfyUI sees in the folder this model role lives in, for picking one by hand."""
        role = req.query.get("role", "")
        if role not in catalog.VARIANTS:
            raise web.HTTPBadRequest(text="Неизвестная модель")
        cat = next(iter(catalog.VARIANTS[role].values()))["category"]
        try:
            _, lst = await self.comfy_json("GET", f"/models/{cat}")
        except Exception:
            raise web.HTTPServiceUnavailable(text="ComfyUI не отвечает")
        return web.json_response({"files": lst or [], "folder": cat})

    async def model_download_root(self, raw=""):
        """Destination, not a scan of unrelated drives. A remote server's paths cannot be opened on this PC."""
        if self.rh() or urllib.parse.urlparse(self.comfy).hostname not in ("127.0.0.1", "localhost", "::1"):
            return None
        if self.config.get("engine") == "managed":
            root = self.comfy_root()
            return (root / "ComfyUI" / "models").resolve() if root else None
        if raw:
            folder=Path(str(raw).strip().strip('"'))
            return folder.resolve() if folder.is_absolute() and folder.is_dir() and any((folder/sub).is_dir() for sub in self.MODEL_SUBS) else None
        folder,_ = await self.comfy_dirs()
        return folder.resolve() if folder and folder.is_absolute() and folder.is_dir() else None

    async def h_model_location(self, req):
        body=await req.json()
        kind=body.get("kind","catalog")
        if kind=="chatterbox":
            folder=await self.voice_vc_pack_dir(await self.voice_vc_info())
            paths=[]
        elif kind=="omnivoice":
            folder=await self.voice_models_dir() if not self.rh() and urllib.parse.urlparse(self.comfy).hostname in ("127.0.0.1","localhost","::1") else None
            paths=[]
        else:
            folder=await self.model_download_root(body.get("folder",""))
            roles=[r for r in body.get("roles",[]) if r in catalog.VARIANTS and r in self.choice()]
            paths=[]
            if folder:
                for role in roles:
                    entry=catalog.model_entry(role,self.choice()[role])
                    paths.append(str(folder / entry["category"] / Path(entry["name"].replace("\\","/"))))
        mode=body.get('mode')
        if kind=='catalog' and mode in catalog.MODE_ROLES:
            if self.rh(): return web.json_response({'local':False,'files':[]})
            await self.resolve_models()
            roots={}
            if folder:
                try:
                    status,kinds=await self.comfy_json('GET','/experiment/models')
                    if status==200 and isinstance(kinds,list): roots={k['name']:k.get('folders',[]) for k in kinds if isinstance(k,dict) and 'name' in k}
                except Exception: pass
            entries=[]
            for role in catalog.MODE_ROLES[mode]+catalog.MODE_OPTIONAL.get(mode,[]):
                entry=catalog.model_entry(role,self.choice()[role]);cat=entry['category'];name=self.model_names.get(role,entry['name'])
                have=role in self.model_found; known=cat in self.model_checked
                paths_for_role=roots.get(cat, []) or ([str(folder/cat)] if folder else [])
                actual=next((str(Path(r)/Path(name.replace('\\','/'))) for r in paths_for_role if have and (Path(r)/Path(name.replace('\\','/'))).is_file()),'')
                dest=str(folder/cat/Path(entry['name'].replace('\\','/'))) if folder else ''
                entries.append({**entry,'selected':name,'have':have,'checked':known,'optional':role in catalog.MODE_OPTIONAL.get(mode,[]),'path':actual,'target':dest,'page':entry['url'].replace('/resolve/','/blob/',1)})
            return web.json_response({'local':bool(folder) or urllib.parse.urlparse(self.comfy).hostname in ('127.0.0.1','localhost','::1'),'folder':str(folder or ''),'managed':self.config.get('engine')=='managed','files':entries, 'downloading':bool(getattr(self,'dl_task',None) and not self.dl_task.done())})
        if body.get("remember") and kind=="catalog":
            if not folder:return web.json_response({"error":"Выберите существующую папку models ComfyUI."},status=400)
            if self.config.get("engine")!="managed":self.config.update(ext_models_dir=str(folder))
        if body.get("open"):
            if not folder:
                return web.json_response({"error":"Локальная папка моделей не определена."},status=400)
            target=folder
            category=body.get("category")
            role=body.get('role')
            if kind=='catalog' and role in catalog.VARIANTS:
                entry=catalog.model_entry(role,self.choice()[role]);category=entry['category']
                name=self.model_names.get(role,entry['name'])
                try:
                    status,kinds=await self.comfy_json('GET','/experiment/models')
                    if status==200:
                        for k in kinds:
                            if k.get('name')==category:
                                for r in k.get('folders',[]):
                                    candidate=Path(r)/Path(name.replace('\\','/'))
                                    if candidate.is_file(): target=candidate.parent;break
                except Exception:pass
                if target==folder:
                    expected=folder/category/Path(entry['name'].replace('\\','/'))
                    target=expected.parent if expected.parent.is_dir() else folder/category
            elif kind=="catalog" and category in self.MODEL_SUBS:
                target=folder/category
            # If a model subfolder hasn't been created yet, show the existing parent.
            if not target.is_dir() and target.parent.is_dir():
                target=target.parent
            if not target.is_dir():
                return web.json_response({"error":"Папка ещё не создана. Она появится при скачивании."},status=400)
            try:
                subprocess.Popen(["explorer",str(target)])
            except OSError:
                return web.json_response({"error":"Не удалось открыть папку."},status=503)
            return web.json_response({"ok":True,"folder":str(target)})
        warning=''
        if kind=='catalog' and folder and body.get('folder') and self.config.get('engine')!='managed' and roles:
            try:
                status,kinds=await self.comfy_json('GET','/experiment/models')
                if status==200 and isinstance(kinds,list):
                    roots={k['name']:[Path(r).resolve() for r in k.get('folders',[])] for k in kinds}
                    cats={catalog.model_entry(r,self.choice()[r])['category'] for r in roles}
                    if any((folder/c).resolve() not in roots.get(c,[]) for c in cats):
                        warning='Эта папка не зарегистрирована для всех выбранных типов моделей. После скачивания добавьте её в extra_model_paths.yaml вашего ComfyUI или выберите его текущую папку models.'
                else:warning='Не удалось проверить, видит ли ComfyUI выбранную папку. Используйте его папку models.'
            except Exception: warning='Не удалось проверить, видит ли ComfyUI выбранную папку. Используйте его папку models.'
        return web.json_response({"folder":str(folder) if folder else "", "files":paths,"warning":warning,
                                  "managed":self.config.get("engine")=="managed",
                                  "local":not self.rh() and urllib.parse.urlparse(self.comfy).hostname in ("127.0.0.1","localhost","::1")})

    async def h_models_download(self, req):
        """Own ComfyUI: download missing model files of the app's catalog into the user's models folder (resumable)."""
        body = await req.json()
        managed = self.config.get("engine") == "managed"
        if managed:  # the app's own ComfyUI: the folder is known
            folder = str(Path(self.config.get("install_dir") or "") / catalog.COMFY_DIRNAME / "ComfyUI" / "models")
        else:
            folder = (body.get("folder") or self.config.get("ext_models_dir") or "").strip()
        p = Path(folder) if folder else None
        if not p or not p.is_dir():
            raise web.HTTPBadRequest(text="Папка не найдена. Укажите папку models вашего ComfyUI.")
        p=p.resolve()
        if body.get("confirmed_folder") != str(p):
            raise web.HTTPBadRequest(text="Папка назначения изменилась. Подтвердите её перед скачиванием.")
        if self.rh() or urllib.parse.urlparse(self.comfy).hostname not in ("127.0.0.1","localhost","::1"):
            raise web.HTTPBadRequest(text="Модели удалённого ComfyUI скачиваются на самом сервере.")
        if not any((p / sub).is_dir() for sub in ("diffusion_models", "loras", "vae", "text_encoders", "checkpoints")):
            raise web.HTTPBadRequest(text="Это не похоже на папку models ComfyUI: внутри нет diffusion_models, loras, vae. Выберите папку, где они лежат.")
        if getattr(self, "dl_task", None) and not self.dl_task.done():
            raise web.HTTPConflict(text="Скачивание уже идёт. Дождитесь окончания или остановите его.")
        choice = self.choice()
        roles = [r for r in (body.get("roles") or [body.get("role")]) if r in catalog.VARIANTS and r in choice]
        if not roles:
            raise web.HTTPBadRequest(text="Неизвестная модель")
        entries = [catalog.model_entry(r, choice[r]) for r in roles]
        if not managed and any(r.startswith("ltx_") for r in roles):
            try:
                code,kinds=await self.comfy_json("GET","/experiment/models")
                if code!=200 or not isinstance(kinds,list):raise ValueError()
                roots={k["name"]:[Path(x).resolve() for x in k.get("folders",[])] for k in kinds}
            except Exception:
                raise web.HTTPBadRequest(text="Запустите подключённый ComfyUI, чтобы проверить папку моделей перед скачиванием LTX.")
            for role,entry in zip(roles,entries):
                if not role.startswith("ltx_"):continue
                dest=(p/entry["category"]/Path(entry["name"].replace("\\","/"))).resolve()
                if not any(dest.is_relative_to(r) for r in roots.get(entry["category"],[])):
                    registered=", ".join(str(r) for r in roots.get(entry["category"],[])) or "нет зарегистрированных папок"
                    raise web.HTTPBadRequest(text=f"ComfyUI не видит выбранную папку для {entry['category']}. Доступные папки: {registered}. Выберите их общую папку models или скачайте файл вручную и нажмите «Выбрать файл».")
        if any(entry.get("gated") and entry.get("role","").startswith("ltx_") for entry in entries):
            raise web.HTTPBadRequest(text="Для закрытых весов LTX откройте точную страницу модели, примите условия автора, скачайте файл и подключите через «Выбрать файл».")
        if any(entry.get("gated") for entry in entries):
            raise web.HTTPBadRequest(text="Для Ideogram 4.6 нужно принять лицензию на Hugging Face и скачать закрытые файлы вручную: https://huggingface.co/ideogram-ai/Ideogram-4.6-dev-Comfy . Остальные модели можно скачать отдельно.")
        free=shutil.disk_usage(p).free
        need=sum(e['size'] for e in entries if not (p/e['category']/Path(e['name'].replace('\\','/'))).is_file())
        if free < need:
            raise web.HTTPBadRequest(text=f"Недостаточно места в {p}: нужно до {need/1e9:.1f} ГБ, свободно {free/1e9:.1f} ГБ.")
        if not managed:self.config.update(ext_models_dir=str(p))
        async def emit(ev):
            await self.broadcast({"type": "mdl", "state": ev.get("state"), "label": ev.get("label"),
                                  "done": ev.get("overall_done", ev.get("done")), "total": ev.get("overall_total", ev.get("total")),
                                  "index": ev.get("index"), "count": ev.get("count")})

        inst = engine.Installer(ROOT, self.session, emit)
        self.dl_installer = inst

        async def run():
            total = sum(e["size"] for e in entries)
            base = 0
            try:
                for i, e in enumerate(entries):
                    dest = p / e["category"] / Path(e["name"].replace("\\", "/"))
                    label = catalog.ROLE_TITLES.get(e["role"], e["role"])

                    async def emit_overall(ev, base=base, idx=i, label=label):
                        if ev.get("done") is not None:
                            ev = dict(ev, overall_done=base + ev["done"], overall_total=total, index=idx + 1, count=len(entries), label=label)
                        await emit(ev)
                    inst.emit = emit_overall
                    if not dest.exists():
                        have = await asyncio.to_thread(extrafiles.find_same, self.file_roots(p), dest.name, e["size"])
                        if have:
                            await emit({"state": "running", "label": f"{dest.name} у вас уже есть ({have.parent}), заново не скачиваю…"})
                            await asyncio.to_thread(extrafiles.put, have, dest)
                    await inst.download(e["url"], dest, "models", label, e["size"])
                    base += e["size"]
                await self.resolve_models()
                await self.broadcast({"type": "mdl", "state": "done", "label": "Готово: файлы скачаны и лежат в вашей папке моделей"})
            except engine.Cancelled:
                await self.broadcast({"type": "mdl", "state": "error", "label": "Скачивание остановлено. Скачанное сохранено: нажмите «Скачать» снова, и оно продолжится."})
            except Exception as ex:
                await self.broadcast({"type": "mdl", "state": "error", "label": str(ex)[:300]})
        self.dl_task = asyncio.create_task(run())
        return web.json_response({"ok": True, "folder": str(p), "count": len(entries), "size": sum(e["size"] for e in entries)})

    async def h_models_download_cancel(self, _req):
        inst = getattr(self, "dl_installer", None)
        if inst:
            inst.cancelled = True
        return web.json_response({"ok": True})

    async def h_models_open(self, req):
        """Open the download page of a model in the browser (only links of the app's own catalog)."""
        body = await req.json()
        role = body.get("role")
        if role not in catalog.VARIANTS:
            raise web.HTTPBadRequest(text="Неизвестная модель")
        entry = catalog.VARIANTS[role][self.choice().get(role) or next(iter(catalog.VARIANTS[role]))]
        url = entry["url"].replace("/resolve/", "/blob/", 1)
        if not await asyncio.to_thread(webbrowser.open,url):
            raise web.HTTPServiceUnavailable(text="Не удалось открыть браузер. Ссылка: "+url)
        return web.json_response({"ok": True, "url": url})

    async def h_models_compat(self, req):
        """Does an own model file fit the mode it is picked in (the speed-up files are made for one family of models)."""
        role, name, mode = req.query.get("role", ""), req.query.get("name", ""), req.query.get("mode", "")
        if role not in catalog.VARIANTS:
            raise web.HTTPBadRequest(text="Неизвестная модель")
        if self.hw is None:
            self.hw = await asyncio.to_thread(engine.detect_hardware)
        notes = catalog.compat_notes(mode, role, name or self.model_names.get(role, ""), self.hw.get("compute_cap") or 0)
        missing = {m["role"] for m in self.missing}
        picked = self.config.get("model_pick") or {}
        ov, seen = self.config.get("lora_strengths") or {}, self.config.get("lora_seen") or {}
        def lkey(n):
            return str(n or "").replace("/", "\\").split("\\")[-1].lower()
        loras = [{"title": catalog.ROLE_TITLES.get(r, r), "name": self.model_names.get(r, ""), "have": r not in missing,
                  "must": r in catalog.MODE_ROLES.get(mode, []), "mine": r in picked,
                  "strength": ov.get(lkey(self.model_names.get(r))), "default": seen.get(lkey(self.model_names.get(r)))}
                 for r in catalog.MODE_ROLES.get(mode, []) + catalog.MODE_OPTIONAL.get(mode, []) if r.endswith("_lora") and r in self.model_names]
        custom = [{"file": x["file"], "strength": float(x.get("strength", 0.8)), "here": self.lora_here(x, mode)} for x in self.unique_loras()]
        samplers, schedulers = await self.sampler_lists() if mode in ("krea", "flux", "qwen", "h3img", "moss") else ([], [])
        return web.json_response({"samplers": samplers, "schedulers": schedulers, "notes": [{"level": lv, "text": t} for lv, t in notes], "loras": loras, "custom": custom, "tune": (self.config.get("image_tune") or {}).get(mode) or {},
                                  "picked": picked.get(role), "name": self.model_names.get(role)})

    async def h_models_pick(self, req):
        if self.locked():
            raise web.HTTPForbidden(text="В режиме «Я новичок» модели подобраны и менять их нельзя: так всё работает без сбоев. Чтобы выбрать свою модель, откройте «Настройки», раздел «Для новичков с опытом: хочу использовать свои модели и LoRA» и нажмите «Открыть все настройки…».")
        body = await req.json()
        role, name = body.get("role"), body.get("name") or ""
        if role not in catalog.VARIANTS:
            raise web.HTTPBadRequest(text="Неизвестная модель")
        if name and role in catalog.IMAGE_MODEL_ROLES:
            filename = name.replace("/", "\\").split("\\")[-1]
            own = {v["file"] for v in catalog.VARIANTS[role].values()}
            foreign = [r for r, variants in catalog.VARIANTS.items() if r != role
                       and filename in {v["file"] for v in variants.values()}] if filename not in own else []
            if not body.get("force") and (foreign or not catalog.looks_right(role, name)):
                expected = catalog.ROLE_TITLES.get(role, role)
                detail = (f"Файл «{filename}» указан в каталоге для «{catalog.ROLE_TITLES[foreign[0]]}»."
                          if foreign else f"По имени файла «{filename}» совместимость определить не удалось.")
                return web.json_response({"ok": False, "warn":
                    f"{detail} В графе «{expected}» возможна ошибка или некорректный результат. Всё равно выбрать этот файл?"})
        elif name and not catalog.looks_right(role, name):
            foreign = catalog.foreign_marks(role, name)
            if foreign:
                raise web.HTTPBadRequest(text=(
                    f"Этот файл — «{catalog.ROLE_TITLES.get(foreign[0], foreign[0])}», а не «{catalog.ROLE_TITLES.get(role, role)}». "
                    f"Выберите файл для нужной строки, иначе генерация сломается с непонятной ошибкой."))
            if not body.get("force"):
                title = catalog.ROLE_TITLES.get(role, role)
                return web.json_response({"ok": False, "warn": (
                    f"Название файла «{name.replace('/', chr(92)).split(chr(92))[-1]}» не похоже на нужное для «{title}». "
                    f"В названии обычно есть {catalog.marks_text(role)}. Если выбрать не тот файл, генерация сломается с "
                    f"непонятной ошибкой. Всё равно выбрать этот файл?")})
        picks = dict(self.config.get("model_pick") or {})
        if name:
            picks[role] = name
        else:
            picks.pop(role, None)
        self.config.update(model_pick=picks)
        await self.resolve_models()
        return web.json_response({"ok": True})

    def model_hint(self, mode, text):
        """After a ComfyUI error that smells like a wrong model file or NVFP4/VRAM failure: say clearly what to do."""
        txt = text or ""
        if quant_runtime.ERROR_RE.search(txt):
            return ""
        roles = catalog.MODE_ROLES.get(mode, [])
        if re.search(r"cudaErrorNotReady|device not ready|quant_ops|cuda.*error|out of memory", txt, re.I):
            if any("nvfp4" in (self.model_names.get(r) or "").lower() for r in roles if r != "text_encoder"):
                return ("\n\nПодсказка: сбой произошёл на модели NVFP4 (на длинных роликах 20–30 с квантование активаций может сбоить в CUDA).\n"
                        "Что нужно сделать:\n"
                        "• Для короткого ролика — уменьшите длительность до 15 секунд (или снизьте качество до 720p);\n"
                        "• Для роликов 20–30 секунд — откройте «Настройки» → «Модели», в строке «Основная модель — Image-to-Video (FastH3)» "
                        "нажмите «Другая версия» → выберите «обычная (int8)» (если её ещё нет на диске — нажмите «Докачать недостающие») либо используйте режимы «Экшн-видео» / «Длинное видео».")
            if "out of memory" in txt.lower():
                return "\n\nПодсказка: не хватило видеопамяти. Попробуйте снизить качество (например, с 1080p на 720p) или уменьшить длительность ролика."
        if not re.search(r"shape|size|conv|dtype|mat1|mat2|cannot be|expected|mismatch|tensor|dimension|state_dict|missing key|unexpected key|invalid", txt, re.I):
            return ""
        if not roles or not self.model_names:
            return ""
        picked = self.config.get("model_pick") or {}
        sus = [r for r in roles if r in self.model_names and (r in picked or not catalog.looks_right(r, self.model_names[r]))]
        bad = [r for r in sus if not catalog.looks_right(r, self.model_names[r])]
        lines = ["", "Подсказка: похоже, одна из моделей этого раздела не подходит (ошибка про размеры или формат данных)."]
        for r in bad:
            lines.append(f"• «{catalog.ROLE_TITLES.get(r, r)}»: сейчас стоит {self.model_names[r].replace('/', chr(92)).split(chr(92))[-1]}, "
                         f"а в названии нужного файла есть {catalog.marks_text(r)}.")
        for r in sus:
            if r not in bad:
                lines.append(f"• «{catalog.ROLE_TITLES.get(r, r)}»: вы выбирали файл вручную, это "
                             f"{self.model_names[r].replace('/', chr(92)).split(chr(92))[-1]}. Проверьте его.")
        lines.append("Откройте «Настройки» и для нужной строки нажмите «Заменить…», выберите файл «как по умолчанию» или тот, "
                     "что указан в подсказке строки. Если непонятно, нажмите «Отчёт для разработчика» и пришлите файл.")
        return "\n".join(lines)

    async def h_models_variant(self, req):
        """Use another version of the same model (Singularity v1.3 -> v2, a lighter one...). The file is fetched by "Докачать"."""
        body = await req.json()
        role, variant = body.get("role"), body.get("variant") or ""
        if role not in catalog.VARIANTS or (variant and variant not in catalog.VARIANTS[role]):
            raise web.HTTPBadRequest(text="Неизвестная версия модели")
        over = dict(self.config.get("choice_override") or {})
        if variant:
            over[role] = variant
        else:
            over.pop(role, None)
        picks = dict(self.config.get("model_pick") or {})
        picks.pop(role, None)  # a file picked by hand belonged to the old choice
        self.config.update(choice_override=over, model_pick=picks)
        await self.resolve_models()
        entry = catalog.model_entry(role, self.choice()[role])
        have = role not in {m["role"] for m in self.missing}
        return web.json_response({"ok": True, "have": have, "size": entry["size"], "file": entry["file"]})

    async def h_update_check(self, _req):
        info = await updater.check(self.session)
        self.update_info = info if info.get("available") else None
        return web.json_response({**{k: v for k, v in info.items() if k not in ("asset", "sha256")},
                                  "can_update": updater.can_update()})

    async def h_update_progress(self, _req):
        return web.json_response(getattr(self, "update_prog", None) or {"done": 0, "total": 0})

    async def h_update_install(self, _req):
        info = getattr(self, "update_info", None)
        if not info or not updater.can_update():
            raise web.HTTPBadRequest(text="Обновление недоступно")
        if self.jobs:
            raise web.HTTPConflict(text="Сейчас идёт генерация. Дождитесь её конца и нажмите «Обновить» снова.")
        self.update_prog = {"done": 0, "total": int(info.get("size") or 0)}
        try:
            installer = await updater.download(self.session, info, self.update_prog)
        except Exception as e:
            raise web.HTTPBadGateway(text=str(e))
        updater.run(installer)
        # the installer is already running on its own: leave, so it can replace the files and open the app again
        asyncio.get_running_loop().call_later(3, lambda: os._exit(0))
        return web.json_response({"ok": True})

    async def h_system(self, _req):
        """CPU / RAM / GPU / disk readings for the sidebar."""
        where = self.output_dir or self.config.get("install_dir") or HOME
        readings = await asyncio.to_thread(self.monitor.sample, where)
        settings = self.gpu_settings(readings["gpus"])
        gpu = next((card for card in readings["gpus"] if card["uuid"] == settings["active_uuid"]), None)
        # With one card and no engine reporting, the sidebar can still show that computer's hardware.
        if gpu is None and not settings["active_name"] and len(readings["gpus"]) == 1 and not settings["remote"]:
            gpu = readings["gpus"][0]
        return web.json_response({**readings, "gpu": gpu, "gpu_settings": settings})

    def gpu_settings(self, cards):
        configured = self.config.get("comfy_gpu_uuid") or ""
        managed = self.config.get("engine") == "managed"
        remote = urllib.parse.urlparse(self.comfy).hostname not in ("127.0.0.1", "localhost", "::1", None)
        applied = getattr(self.process, "gpu_uuid", "") if managed else ""
        url, device = self.comfy_device
        if url != self.comfy:
            device = {}
        name = gpu_name(device.get("name", ""))
        active = ""
        if not remote and device.get("type") == "cuda":
            label = name.removeprefix("NVIDIA GeForce ").casefold()
            matches = [card for card in cards if card["name"].casefold() == label]
            if applied and any(card["uuid"] == applied for card in matches):
                active = applied
            elif len(matches) == 1:
                active = matches[0]["uuid"]
        return {"managed": managed, "remote": remote, "selected": configured, "applied": applied,
                "pending": managed and configured != applied, "active_name": name, "active_uuid": active}

    async def h_comfy_gpu_set(self, req):
        if self.config.get("engine") != "managed":
            raise web.HTTPBadRequest(text="Для своего ComfyUI видеокарту выбирают при запуске самого движка.")
        if getattr(self, "comfy_restarting", False):
            raise web.HTTPConflict(text="Дождитесь окончания перезапуска ComfyUI.")
        value = (await req.json()).get("uuid")
        cards = await asyncio.to_thread(self.monitor.gpus)
        if not isinstance(value, str) or (value and value not in {card["uuid"] for card in cards}):
            raise web.HTTPBadRequest(text="Эта видеокарта сейчас недоступна.")
        self.config.update(comfy_gpu_uuid=value)
        return web.json_response(self.gpu_settings(cards))

    # ---------- first-run setup ----------

    async def setup_emit(self, ev):
        if ev.get("state") == "error":
            self.note_error(f'Установка, шаг {ev.get("step")}: {ev.get("label")}')
        if ev.get("state") != "progress" or ev.get("step") != getattr(self, "_last_step", None):
            self.setup_log = (self.setup_log + [ev])[-40:]
        self._last_step = ev.get("step")
        self.setup_last = ev
        await self.broadcast(ev)

    async def h_setup_info(self, req):
        install_dir = req.query.get("install_dir") or self.config.get("install_dir") or engine.default_install_dir()
        modes = [m for m in (req.query.get("modes") or ",".join(catalog.MODE_ROLES)).split(",") if m in catalog.MODE_ROLES]
        hw = await asyncio.to_thread(engine.detect_hardware, install_dir)
        choice, notes, verdict, profile = catalog.choose_models(hw, req.query.get("profile"))
        plan = [catalog.model_entry(r, choice[r]) for r in catalog.roles_for(modes or ["video"])]
        need_gb = round((catalog.COMFY_SIZE * 2.5 + sum(m["size"] for m in plan)) / 1e9)
        # download size of each profile for each set of modes, for the size picker
        sizes = {}
        for p in catalog.PROFILES:
            c = catalog.choose_models(hw, p)[0]
            sizes[p] = {m: round(catalog.plan_size(c, [m]) / 1e9) for m in catalog.MODE_ROLES}
            sizes[p]["selected"] = round(catalog.plan_size(c, modes or ["video"]) / 1e9)
        return web.json_response({
            "hardware": hw, "choice": choice, "notes": notes, "verdict": verdict,
            "profile": profile, "recommended": catalog.recommended_profile(hw), "modes": modes,
            "profiles": {k: {"title": v["title"], "about": v["about"], "sizes": sizes[k]} for k, v in catalog.PROFILES.items()},
            "install_dir": install_dir, "need_gb": need_gb,
            "download_bytes": catalog.COMFY_SIZE + sum(m["size"] for m in plan),
            "ltx_profile_gb": {p:round(sum(catalog.model_entry(r,catalog.DEFAULT_CHOICE[r])["size"] for r in ltx.roles(ltx.params({"profile":p})))/1e9,1) for p in ("q2","q4","int8","bf16")},
            "found_installs": await asyncio.to_thread(engine.find_installs),
            "app_drive": (Path(sys.executable).drive if getattr(sys, "frozen", False) else ""),
            "plan": [{k: m[k] for k in ("role", "title", "file", "size", "variant")} for m in plan],
            "config": {k: self.config.get(k) for k in ("engine", "install_dir", "models_dir", "comfy_url", "setup_done")},
            "installing": bool(self.installer), "log": self.setup_log,
            "last": getattr(self, "setup_last", None),
        })

    async def h_setup_external(self, req):
        body = await req.json()
        url = (body.get("url") or "http://127.0.0.1:8188").strip().rstrip("/")
        if not url.startswith("http"):
            url = "http://" + url
        old, old_key = self.config.get("comfy_url"), self.config.get("comfy_key")
        key = (body.get("key") or "").strip()
        pu = urllib.parse.urlparse(url)
        tok = (urllib.parse.parse_qs(pu.query).get("token") or [""])[0]
        remote = pu.hostname not in ("127.0.0.1", "localhost", "::1")
        base = f"{pu.scheme}://{pu.netloc}"
        login, pwd = (body.get("user") or "").strip(), body.get("password") or ""
        if login and remote:   # login and password of the server: kept inside the address, the HTTP client sends them itself
            host = pu.hostname + (f":{pu.port}" if pu.port else "")
            base = f"{pu.scheme}://{urllib.parse.quote(login, safe='')}:{urllib.parse.quote(pwd, safe='')}@{host}"
        if tok and not key:   # the whole link of a rented server was pasted («http://IP/?token=...»): take the key out of it
            key = tok
            if remote and not pu.port:
                base = f"{pu.scheme}://{pu.hostname}:8000"   # such a link opens the page; the API of the Immers.Cloud image is on port 8000
        url = base + ("/api" if pu.path.rstrip("/").endswith("/api") else "")   # a path or a query in the pasted address is dropped
        self.config.data["comfy_key"] = key
        self.process = None
        stats, last_err, used = None, None, url
        # a rented server may publish the API only under «/api» (as the Immers.Cloud image does): try both
        for cand in ([url] + ([url + "/api"] if remote and not url.rstrip("/").endswith("/api") else [])):
            self.config.data["comfy_url"] = cand
            try:
                stats = await self.system_stats()
                used = cand
                break
            except Exception as e:
                if not isinstance(last_err, AuthNeeded):   # «needs a login» must not be overwritten by the 404 of the other path
                    last_err = e
                if isinstance(e, (asyncio.TimeoutError, TimeoutError)):   # no answer at all: the other path will not help
                    break
        if stats is None:
            self.config.data["comfy_url"] = old
            self.config.data["comfy_key"] = old_key
            if isinstance(last_err, AuthNeeded):
                msg = ("Сервер просит логин и пароль. Впишите их в окошке ниже: это те, что вы вводите в браузере при входе на страницу ComfyUI."
                       if not login else "Сервер не принял этот логин и пароль. Проверьте их и попробуйте ещё раз.")
                return web.json_response({"error": msg, "need_login": True}, status=400)
            hint = " Если сервер арендован: проверьте, что под или сервер запущен, что адрес скопирован целиком (в RunPod порт 8188) и открывается в браузере, и ключ или логин с паролем, если сервис их выдал." if remote else ""
            blocked = remote and bool(re.search(r"HTTP 40[13]|HTTP 1020|Access denied|Attention Required|Cloudflare|blocked", str(last_err), re.I))
            if remote:   # a VPN is the most frequent cause: the protection of the service (Cloudflare at RunPod) blocks some VPN addresses and countries
                hint += ((" ВАЖНО: похоже, сервер вас не пустил из-за VPN. Отключите VPN или выберите в нём другую страну (США обычно работает; Германия и часть стран Европы блокируются) и нажмите «Подключить» ещё раз. Проверка: если адрес не открывается в обычном браузере при включённом VPN, дело в нём.")
                         if blocked else " Если у вас включён VPN: отключите его или смените страну, и попробуйте ещё раз: сервисы аренды часто блокируют адреса VPN.")
            why = ("сервер не ответил за 30 секунд: это сеть до сервера, а не логин" if remote and isinstance(last_err, (asyncio.TimeoutError, TimeoutError))
                   else last_err if isinstance(last_err, ValueError) else type(last_err).__name__)
            return web.json_response({"error": f"ComfyUI не отвечает по адресу {url} ({why}). Откройте этот адрес "
                                      "в браузере: если страница ComfyUI не открывается, проверьте адрес и порт в окне, "
                                      "где запущен ComfyUI." + hint}, status=400)
        url = used
        ws_ok = True
        try:   # progress and «done» of every job come over the WebSocket: with a rented server it may be blocked by its proxy
            async with self.session.ws_connect(url.replace("http", "ws", 1) + f"/ws?clientId={CLIENT_ID}", timeout=8) as _ws:
                pass
        except Exception:
            ws_ok = False
        self.config.update(comfy_key=key)
        modes = [m for m in (body.get("modes") or []) if m in catalog.MODE_ROLES] or list(catalog.MODE_ROLES)
        self.config.update(engine="external", comfy_url=url, setup_done=True, choice=catalog.DEFAULT_CHOICE, modes=modes)
        self.set_output_dir(None if remote else engine.local_output_from_argv(stats["system"].get("argv", [])))
        names, missing = await self.resolve_models()
        try:
            nodes = [n["pack"] for n in await self.nodes_status() if not n["have"] and not n["optional"]]
        except Exception:
            nodes = []
        return web.json_response({"ok": True, "version": stats["system"].get("comfyui_version"), "url": url, "ws_ok": ws_ok,
                                  "missing": [m["file"] for m in missing], "nodes_missing": nodes})

    async def h_mode_offered(self, req):
        mode = (await req.json()).get("mode")
        self.config.update(offered_modes=sorted(set(self.config.get("offered_modes") or []) | {mode}))
        return web.json_response({"ok": True})

    async def h_mode_add(self, req):
        """Own ComfyUI: switch on a mode added after the set-up, so its model files show up in Models (with download buttons)."""
        mode = (await req.json()).get("mode")
        if mode not in catalog.MODE_ROLES:
            return web.json_response({"error": "Неизвестный режим"}, status=400)
        modes = sorted(set(self.modes()) | {mode}, key=list(catalog.MODE_ROLES).index)
        self.config.update(modes=modes)
        await self.resolve_models()
        return web.json_response({"ok": True})

    async def h_setup_install(self, req):
        if self.installer:
            return web.json_response({"error": "Установка уже идёт"}, status=409)
        body = await req.json()
        if body.get("resume"):
            if self.config.get("engine") != "managed":
                return web.json_response({"error": "Нет сохранённой локальной установки"}, status=400)
            body = {k: self.config.get(k) for k in ("install_dir", "models_dir", "profile", "modes")}
        add_mode = body.get("add_mode")
        if add_mode and add_mode not in catalog.MODE_ROLES:
            return web.json_response({"error": "Неизвестный режим"}, status=400)
        install_dir = str(Path(body.get("install_dir") or engine.default_install_dir()))
        models_dir = (body.get("models_dir") or "").strip() or None
        if models_dir and not Path(models_dir).is_dir():
            return web.json_response({"error": f"Папка не найдена: {models_dir}"}, status=400)
        hw = await asyncio.to_thread(engine.detect_hardware, install_dir)
        profile = body.get("profile") or self.config.get("profile")
        choice, _, verdict, profile = catalog.choose_models(hw, profile)
        choice = {**choice, **(self.config.get("choice_override") or {})}  # a version the user picked by hand stays
        modes = [m for m in (body.get("modes") or self.modes()) if m in catalog.MODE_ROLES] or ["video"]
        if body.get("add_mode"):
            modes = sorted(set(self.modes()) | {body["add_mode"]}, key=list(catalog.MODE_ROLES).index)
        if self.config.get("setup_done") and self.process and await self.comfy_busy():
            return web.json_response({"error": "Дождитесь окончания генерации перед установкой моделей."}, status=409)
        if self.installer:
            return web.json_response({"error": "Установка уже идёт"}, status=409)
        if self.process:   # files of the old installation must not be in use
            await asyncio.to_thread(self.process.stop)
            self.process = None
        already_configured = bool(self.config.get("setup_done") and self.config.get("engine") == "managed"
                                  and self.config.get("install_dir") == install_dir)
        self.config.update(engine="managed", install_dir=install_dir, models_dir=models_dir,
                           choice=choice, profile=profile, modes=modes, setup_done=already_configured)
        self.setup_log = []
        self.installer = engine.Installer(ROOT, self.session, self.setup_emit)
        self.installer.task = asyncio.create_task(self.run_install(install_dir, models_dir))
        return web.json_response({"ok": True})

    async def run_install(self, install_dir, models_dir):
        inst = self.installer
        try:
            Path(install_dir).mkdir(parents=True, exist_ok=True)
            root = await inst.install_comfy(install_dir)
            await inst.install_nodes(root,self.modes())
            if models_dir:
                inst.write_extra_paths(root, models_dir)
            await inst.step("start", "progress", label="Запускаем ComfyUI…")
            if self.process:
                await asyncio.to_thread(self.process.stop)
            self.start_managed()
            await self.wait_comfy()
            await inst.step("start", "done", label="ComfyUI запущен")
            _, missing = await self.resolve_models()
            # shared files and the video mode first, so the first mode is usable sooner
            order = ["text_encoder", "video_vae", "audio_vae", "preview", "fast_unet"]
            missing.sort(key=lambda m: order.index(m["role"]) if m["role"] in order else len(order))
            if missing:
                gb = sum(m["size"] for m in missing) / 1e9
                await inst.step("models", "progress", label=f"Скачиваем модели: {len(missing)} файлов, {gb:.0f} ГБ")
                await inst.download_models(root / "ComfyUI" / "models", missing)
                _, missing = await self.resolve_models()
                required = set(catalog.roles_for(self.modes(), optional=False)) - {"preview"}
                not_visible = [m["file"] for m in missing if m["role"] in required]
                if not_visible:
                    raise RuntimeError("ComfyUI не видит обязательные файлы: " + ", ".join(not_visible))
            else:
                await inst.step("models", "done", label="Модели LTX выбираются и подключаются в самом разделе" if "ltx" in self.modes() else "Все модели уже есть")
            self.config.update(setup_done=True)
            await self.setup_emit({"type": "setup", "step": "finish", "state": "done", "label": "Движок готов. Выберите модели в разделе LTX 2.5." if "ltx" in self.modes() else "Готово!", "ltx_deferred": "ltx" in self.modes()})
        except engine.Cancelled:
            await self.setup_emit({"type": "setup", "step": "finish", "state": "cancelled",
                                   "label": "Установка остановлена. Скачанное сохранено — можно продолжить позже."})
        except Exception as e:
            await self.setup_emit({"type": "setup", "step": "finish", "state": "error", "label": str(e)})
        finally:
            self.installer = None

    def note_error(self, text):
        self.recent_errors = (self.recent_errors + [f"{datetime.now():%H:%M:%S} {text}"])[-15:]

    async def h_report(self, req):
        """Collect everything the author needs into one text file and show it in Explorer."""
        try:
            page = await req.json()
        except Exception:
            page = {}
        comfy = {"адрес": self.comfy, "режим": self.config.get("engine"), "онлайн": self.comfy_online,
                 "настройка завершена": bool(self.config.get("setup_done"))}
        try:
            st = await self.system_stats()
            sysinfo = st.get("system", {})
            comfy.update({"версия ComfyUI": sysinfo.get("comfyui_version"), "версия PyTorch": sysinfo.get("pytorch_version"),
                          "запуск": " ".join(map(str, sysinfo.get("argv", []))),
                          "устройства": "; ".join(f'{d.get("name")} (всего {round(d.get("vram_total", 0) / 1024 ** 3, 1)} ГБ, '
                                                  f'свободно {round(d.get("vram_free", 0) / 1024 ** 3, 1)} ГБ)' for d in st.get("devices", []))})
            await self.resolve_models()
            needed = catalog.roles_for(self.modes())
            missing = {m["role"] for m in self.missing}
            models = [{"title": catalog.ROLE_TITLES[r], "name": self.model_names.get(r), "have": r not in missing}
                      for r in self.choice() if r in needed]
        except Exception as e:
            comfy["ошибка связи"] = f"{type(e).__name__}: {e}"
            models = []
        try:
            qr=await self.quant_runtime_status(force=True)
            comfy["INT8-библиотеки"]=qr.get("message")
            comfy["версии INT8"]=json.dumps(qr.get("packages",[]),ensure_ascii=False)
        except Exception:
            comfy["INT8-библиотеки"]="Не удалось проверить"
        hw = await asyncio.to_thread(engine.detect_hardware, self.config.get("install_dir"))
        long_states = []
        try:
            for d in sorted(LONG_DIR.iterdir()) if LONG_DIR.is_dir() else []:
                files = sorted(d.glob("state_*.latent"))
                if not files:
                    continue
                sizes = ", ".join(f"{f.name}: {round(f.stat().st_size / 1024, 1)} КБ" for f in files)
                long_states.append(f"{d.name}: {sizes}")
        except OSError as e:
            long_states.append(f"не удалось прочитать папку: {e}")
        text = await asyncio.to_thread(report.build, {
            "long_states": long_states,
            "home": HOME, "data_dir": DATA_DIR, "hw": hw, "page": page.get("page"), "comfy": comfy, "models": models,
            "config": self.config.data, "errors": self.recent_errors, "toasts": page.get("toasts"),
            "comfy_log": self.process.log_tail(60) if self.process else "",
            "llm_log": self.llm.log_tail(12)})
        folder = DATA_DIR / "reports"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"Отчёт для разработчика {datetime.now():%Y-%m-%d %H-%M-%S}.txt"
        path.write_text(text, encoding="utf-8")
        try:
            subprocess.Popen(["explorer", "/select,", str(path)])
        except Exception:
            pass
        return web.json_response({"ok": True, "path": str(path), "name": path.name})

    async def h_open_driver(self, _req):
        webbrowser.open("https://www.nvidia.com/Download/index.aspx?lang=ru")
        return web.json_response({"ok": True})

    async def h_search_web(self, req):
        """Open a web search in the user's browser (missing model file / custom node in 'Свои workflow')."""
        body = await req.json()
        q = str(body.get("q", "")).strip()[:200]
        if not q:
            raise web.HTTPBadRequest(text="Пустой запрос")
        webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote_plus(q))
        return web.json_response({"ok": True})

    def load_queue(self):
        try:
            data = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        week = datetime.now().timestamp() - 7 * 86400
        return [j for j in data if isinstance(j, dict) and j.get("graph") and j.get("saved", 0) > week]

    def save_queue(self):
        items = list(self.saved_queue) + [
            {"graph": j["graph"], "stages": j.get("stages") or {}, "meta": j.get("meta") or {}, "last_output": j.get("last_output", False),
             "titles": j.get("titles") or {}, "pid": j.get("prompt_id"), "saved": datetime.now().timestamp()}
            for j in dict.values(self.jobs) if j.get("graph")]
        try:
            if items:
                QUEUE_FILE.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
            elif QUEUE_FILE.exists():
                QUEUE_FILE.unlink()
        except OSError:
            pass

    async def h_ltx_navigation_status(self, req):
        """Read-only reconciliation if a terminal WebSocket event was missed."""
        body = await req.json()
        raw_ids = body.get("ids", []) if isinstance(body, dict) else []
        ids = {x for x in raw_ids[:100] if isinstance(x, str) and 0 < len(x) <= 100} if isinstance(raw_ids, list) else set()
        jobs = self.jobs
        clocks = getattr(self, "_generation_clocks", {})
        active = {pid for pid, j in jobs.items() if (j.get("meta") or {}).get("mode") == "ltx"}
        # finish_job removes jobs before importing/archiving their results; keep
        # the generation clock active until the terminal event is actually sent.
        active.update(pid for pid in ids if pid in clocks or pid in jobs)
        results = {}
        for item in self.library.items:
            pid = item.get("prompt_id")
            if pid in ids and pid not in active and item.get("mode") == "ltx" and not item.get("trashed"):
                results[pid] = self.public(item)
        return web.json_response({"active": sorted(active), "results": results})

    async def h_queue_saved(self, _req):
        return web.json_response({"count": len(self.saved_queue),
                                  "items": [{"mode": j["meta"].get("mode"), "prompt": (j["meta"].get("prompt") or "")[:80]} for j in self.saved_queue]})

    async def h_queue_resume(self, _req):
        items, self.saved_queue = list(self.saved_queue), []
        self.save_queue()
        out = []
        try:  # a job that ComfyUI still has (or already finished) while only the program was closed is not run twice
            _, q = await self.comfy_json("GET", "/queue")
            alive = {str(x[1]) for key in ("queue_running", "queue_pending") for x in (q or {}).get(key, []) if len(x) > 1}
        except Exception:
            alive = set()
        for j in items:
            if j.get("pid") and (j["pid"] in alive):
                continue
            resp = await self.queue(j["graph"], j.get("stages") or {}, j.get("meta") or {}, j.get("last_output", False), j.get("titles"))
            pid = json.loads(resp.text)["prompt_id"]
            out.append({"prompt_id": pid, "mode": j["meta"].get("mode"), "prompt": j["meta"].get("prompt", "")})
        return web.json_response({"jobs": out})

    async def h_queue_discard(self, _req):
        self.saved_queue = []
        self.save_queue()
        return web.json_response({"ok": True})

    async def h_support(self, _req):
        """Open the author's donation page (a fixed address, never taken from the request)."""
        webbrowser.open(SUPPORT_URL)
        return web.json_response({"ok": True})

    DMAD_URL = "https://civitai.com/models/2837571?modelVersionId=3391964"   # the exact version «dmad_larryvrhv4_merge» (a fixed address)

    def dmad_dir(self):
        """Where the DMAD LoRA goes: loras\\MinimaxH3 of the app's own ComfyUI; with an own ComfyUI only when its models folder is known."""
        if self.config.get("engine") == "managed":
            root = self.comfy_root()
            return root / "ComfyUI" / "models" / "loras" / "MinimaxH3" if root else None
        ext = (self.config.get("ext_models_dir") or "").strip()
        return Path(ext) / "loras" / "MinimaxH3" if ext else None

    async def h_open_dmad(self, _req):
        """Open the page of the DMAD LoRA on Civitai (the exact version) in the user's browser."""
        if not await asyncio.to_thread(webbrowser.open,self.DMAD_URL):
            raise web.HTTPServiceUnavailable(text="Не удалось открыть браузер: "+self.DMAD_URL)
        return web.json_response({"ok": True, "url": self.DMAD_URL})

    async def h_dmad_folder(self, _req):
        """Open (and create) the folder where the DMAD file belongs."""
        d = self.dmad_dir()
        if not d:
            raise web.HTTPBadRequest(text="Папка вашего ComfyUI программе не известна: положите файл в models\\loras\\MinimaxH3 вашего ComfyUI.")
        d.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen(["explorer", str(d)])
        except Exception:
            pass
        return web.json_response({"ok": True, "path": str(d)})

    async def h_dmad_install(self, _req):
        """«I have downloaded it»: find the DMAD file in the Downloads (or Desktop) folder and move it to the loras folder."""
        d = self.dmad_dir()
        if not d:
            raise web.HTTPBadRequest(text="Папка вашего ComfyUI программе не известна: положите файл в models\\loras\\MinimaxH3 вашего ComfyUI.")
        names = {n.lower() for n in catalog.ACTION_DMAD_FILES}
        names |= {n.lower().replace(".safetensors", "") + " (1).safetensors" for n in catalog.ACTION_DMAD_FILES}   # a browser adds « (1)» to a repeated download

        def work():
            found = []
            for base in (Path.home() / "Downloads", Path.home() / "Desktop"):
                if base.is_dir():
                    found += [f for f in base.iterdir() if f.is_file() and f.name.lower() in names]
            if not found:
                return None
            src = max(found, key=lambda f: f.stat().st_size)   # the big file (3.9 GB) rather than the small «_fro» one
            d.mkdir(parents=True, exist_ok=True)
            dst = d / catalog.ACTION_DMAD_FILES[-1]
            if src.stat().st_size < 3_000_000_000:
                dst = d / src.name.replace(" (1)", "")
            if dst.exists():
                return dst   # already there
            shutil.move(str(src), str(dst))
            return dst
        dst = await asyncio.to_thread(work)
        if not dst:
            raise web.HTTPNotFound(text="Не нашёл файл в папках «Загрузки» и «Рабочий стол». Скачайте minimax_h3_dmad_full_dareties_v4_step600_comfy.safetensors на странице Civitai и нажмите эту кнопку снова. Файл на 500 МБ (Turbo) не подходит.")
        return web.json_response({"ok": True, "path": str(dst), "name": dst.name})

    async def h_rent_open(self, _req):
        """Open the rental site (the author's referral link if there is one): a fixed address, never taken from the request."""
        webbrowser.open(RENT_REFERRAL or RENT_SITE)
        return web.json_response({"ok": True})

    async def h_rent_info(self, _req):
        return web.json_response({"ref": bool(RENT_REFERRAL)})

    async def h_clipboard(self, _req):
        """Text from the Windows clipboard (the web view may refuse to let the page read it)."""
        text = ""
        try:
            import ctypes
            u, k = ctypes.windll.user32, ctypes.windll.kernel32
            u.GetClipboardData.restype = ctypes.c_void_p
            k.GlobalLock.restype = ctypes.c_void_p
            k.GlobalLock.argtypes = [ctypes.c_void_p]
            k.GlobalUnlock.argtypes = [ctypes.c_void_p]
            if u.OpenClipboard(0):
                try:
                    h = u.GetClipboardData(13)  # CF_UNICODETEXT
                    if h:
                        p = k.GlobalLock(h)
                        if p:
                            text = ctypes.wstring_at(p)
                            k.GlobalUnlock(h)
                finally:
                    u.CloseClipboard()
        except Exception:
            pass
        return web.json_response({"text": text})

    async def h_setup_cancel(self, _req):
        if self.installer:
            self.installer.cancelled = True
        return web.json_response({"ok": True})

    async def h_setup_reset(self, _req):
        """Back to the first-run wizard; installed files stay where they are."""
        if self.installer:
            return web.json_response({"error": "Сначала остановите установку"}, status=409)
        # Opening the wizard must not undo the set-up: before, «Изменить настройки» cleared «setup_done» and stopped the
        # engine, so closing the program with the wizard open left it «not configured» at the next start.
        # The engine is stopped only when a new installation really starts (h_setup_install).
        return web.json_response({"ok": True})

    async def h_comfy_flags(self, req):
        """The user's own ComfyUI launch flags (experts, the built-in ComfyUI only). A set that stops ComfyUI from starting is dropped again."""
        if self.config.get("engine") != "managed":
            return web.json_response({"error": "Свои флаги запуска можно задать только для встроенного ComfyUI. Свой ComfyUI вы запускаете сами."}, status=400)
        if req.method == "GET":
            return web.json_response({"flags": self.config.get("comfy_flags") or "", "allowed": sorted(engine.FLAGS_OK)})
        b = await req.json()
        text = " ".join(str(b.get("flags", "")).split())
        flags, err = engine.parse_flags(text)
        if err:
            return web.json_response({"error": err}, status=400)
        self.config.update(comfy_flags=text)
        if not b.get("apply"):
            return web.json_response({"ok": True, "saved": text, "applied": False})
        if self.jobs or self.installer or getattr(self, "comfy_updating", False):
            return web.json_response({"ok": True, "saved": text, "applied": False, "note": "Сейчас идёт задание: флаги сохранены и применятся при следующем запуске ComfyUI."})
        if self.process:
            await asyncio.to_thread(self.process.stop)
        self.start_managed()
        try:
            await self.wait_comfy()
        except Exception as e:
            self.config.update(comfy_flags="")   # these flags do not let ComfyUI start: back to the default start
            self.start_managed()
            try:
                await self.wait_comfy()
            except Exception:
                pass
            return web.json_response({"error": "ComfyUI не запустился с этими флагами, они сброшены. " + str(e)[-400:]}, status=500)
        return web.json_response({"ok": True, "saved": text, "applied": True})

    async def h_nodes_fix(self, _req):
        """Built-in ComfyUI: download the node packs it lacks (the ones the program needs), then restart ComfyUI."""
        if self.config.get("engine") != "managed":
            return web.json_response({"error": "Эта кнопка только для встроенного ComfyUI."}, status=400)
        if self.installer or getattr(self, "comfy_updating", False):
            return web.json_response({"error": "Сейчас идёт установка или обновление. Дождитесь конца."}, status=409)
        if self.jobs or await self.comfy_busy():
            return web.json_response({"error":"Дождитесь завершения генерации, затем установите недостающие ноды."},status=409)
        root = self.comfy_root()
        before = set(self.missing_node_packs())
        self.comfy_updating = True
        try:
            if self.process:
                await asyncio.to_thread(self.process.stop)

            async def quiet(_ev):
                pass
            err = None
            try:
                await engine.Installer(ROOT, self.session, quiet).install_nodes(root,self.modes())
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
            self.start_managed()
            try:
                await self.wait_comfy()
            except Exception as e:
                return web.json_response({"error": "ComfyUI не запустился после установки нод. " + str(e)[-400:]}, status=500)
            if err:
                return web.json_response({"error": "Не удалось скачать ноды (проверьте интернет): " + err[-300:]}, status=502)
            return web.json_response({"ok": True, "installed": sorted(before - set(self.missing_node_packs()))})
        finally:
            self.comfy_updating = False

    async def h_comfy_update(self, _req):
        """«Обновить ComfyUI»: runs the portable build's own update_comfyui.bat (the plain one: NOT _stable and NOT
        _and_python_dependencies, which can swap PyTorch for a CPU build and leave ComfyUI unable to start)."""
        if self.config.get("engine") != "managed":
            return web.json_response({"error": "Обновление ComfyUI из программы работает только для встроенного ComfyUI."}, status=400)
        if self.installer or getattr(self, "comfy_updating", False):
            return web.json_response({"error": "Сейчас идёт установка или обновление. Дождитесь конца."}, status=409)
        root = self.comfy_root()
        bat = root / "update" / "update_comfyui.bat"
        if not bat.exists():
            return web.json_response({"error": "Не найден файл update\\update_comfyui.bat во встроенном ComfyUI."}, status=404)
        self.comfy_updating = True
        try:
            before = None
            try:
                before = (await self.system_stats())["system"].get("comfyui_version")
            except Exception:
                pass
            if self.process:
                await asyncio.to_thread(self.process.stop)

            def run():
                # an argument makes the .bat skip its final «pause» (otherwise it would wait for a key press forever)
                p = subprocess.run(["cmd", "/c", str(bat), "nopause"], cwd=bat.parent, capture_output=True,
                                   timeout=1200, creationflags=engine.CREATE_NO_WINDOW, env=engine.local_env(root))
                return p.returncode, (p.stdout or b"").decode("cp866", "replace") + (p.stderr or b"").decode("cp866", "replace")
            try:
                code, out = await asyncio.to_thread(run)
            except Exception as e:
                code, out = -1, f"{type(e).__name__}: {e}"
            try:   # an update can leave the processor-only PyTorch behind: check it before the start
                if self.hw is None:
                    self.hw = await asyncio.to_thread(engine.detect_hardware)
                st = await self.torch_state()
                if st and not st[1] and (self.hw or {}).get("compute_cap"):
                    await self.fix_torch()
            except Exception as e:
                print(f"PyTorch check after update: {type(e).__name__}: {e}", file=sys.stderr)
            self.start_managed()
            try:
                await self.wait_comfy()
            except Exception as e:
                return web.json_response({"error": "Обновление выполнено, но ComfyUI не запустился после него.\n" + str(e),
                                          "log": out[-1500:]}, status=500)
            after = None
            try:
                after = (await self.system_stats())["system"].get("comfyui_version")
            except Exception:
                pass
            return web.json_response({"ok": code == 0, "before": before, "after": after, "log": out[-1500:]})
        finally:
            self.comfy_updating = False

    # ---------- cloud (RunningHub) ----------

    def rh(self):
        """A RunningHub client when cloud generation is switched on, else None."""
        if self.config.get("rh_enabled") and self.config.get("rh_key"):
            return cloud.RunningHub(self.session, self.config.get("rh_key"), self.config.get("rh_host", "ai"))
        return None

    async def h_cloud_get(self, _req):
        c = self.config
        return web.json_response({"enabled": bool(c.get("rh_enabled")), "has_key": bool(c.get("rh_key")),
                                  "host": c.get("rh_host", "ai"), "workflow_id": c.get("rh_workflow_id", ""),
                                  "instance": c.get("rh_instance", "default")})

    async def h_cloud_set(self, req):
        b = await req.json()
        upd = {}
        if b.get("key"):
            upd["rh_key"] = b["key"].strip()
        if b.get("clear_key"):
            upd["rh_key"] = None
            upd["rh_enabled"] = False
        if b.get("host") in cloud.HOSTS:
            upd["rh_host"] = b["host"]
        if "workflow_id" in b:
            upd["rh_workflow_id"] = str(b["workflow_id"]).strip()
        if b.get("instance") in cloud.INSTANCE_TYPES:
            upd["rh_instance"] = b["instance"]
        if "enabled" in b:
            upd["rh_enabled"] = bool(b["enabled"]) and bool(upd.get("rh_key", self.config.get("rh_key")))
        self.config.update(**upd)
        self.rh_models = None
        return await self.h_cloud_get(req)

    # ---------- «Облако RunningHub»: ready workflows (rhlib.py) run on RunningHub, independent of the «cloud engine» switch ----------

    def rh_client(self):
        """A RunningHub client whenever a key is saved (the library does not need the global cloud switch)."""
        key = self.config.get("rh_key")
        return cloud.RunningHub(self.session, key, self.config.get("rh_host", "ai")) if key else None

    async def h_open_link(self, req):
        """Open an author's page of a library workflow in the browser (only the links that are listed in rhlib.py)."""
        url = str((await req.json()).get("url", ""))
        if url not in {c.get("author", {}).get("url") for c in rhlib.CARDS.values() if c.get("author", {}).get("url")}:
            raise web.HTTPBadRequest(text="Эта ссылка не из списка")
        await asyncio.to_thread(webbrowser.open, url)
        return web.json_response({"ok": True})

    async def h_rhlib_id(self, req):
        """The workflow ID of one card of the library (the «Референсы» page and the «Экшн» pages have their own)."""
        b = await req.json()
        cid, wid = str(b.get("card", "")), str(b.get("id", "")).strip()
        if cid not in rhlib.CARDS or (wid and not wid.isdigit()):
            return web.json_response({"error": "ID workflow: только цифры из адреса workflow"}, status=400)
        ids = dict(self.config.get("rh_cards") or {})
        ids[cid] = wid
        self.config.update(rh_cards=ids)
        return web.json_response({"ok": True, "ids": ids})

    async def h_rhlib_get(self, _req):
        c = self.config
        return web.json_response({"cards": rhlib.public(), "has_key": bool(c.get("rh_key")), "host": c.get("rh_host", "ai"),
                                  "instance": c.get("rh_instance", "default"),
                                  "ids": {k: v for k, v in (c.get("rh_cards") or {}).items() if v != rhlib.OLD_DEFAULTS.get(k)},
                                  "default_id": c.get("rh_workflow_id", "")})

    async def h_rhlib_run(self, req):
        rh = self.rh_client()
        if not rh:
            return web.json_response({"error": "Сначала вставьте API-ключ RunningHub и нажмите «Сохранить»"}, status=400)
        form, files = {}, {}
        async for field in await req.multipart():
            if re.fullmatch(r"(img[0-8]|vid[0-2]|aud[0-2])", field.name or "") and field.filename:
                raw = await field.read()
                suffix = Path(field.filename).suffix or {"vid": ".mp4", "aud": ".mp3"}.get(field.name[:3], ".png")
                try:
                    files[field.name] = await rh.upload(f"h3s_{uuid.uuid4().hex[:8]}{suffix}", raw,
                                                        field.headers.get("Content-Type", "application/octet-stream"))
                except cloud.CloudError as e:
                    return web.json_response({"error": str(e)}, status=400)
            else:
                form[field.name] = (await field.text())[:20000]
        cid = form.get("card", "")
        if cid not in rhlib.CARDS:
            return web.json_response({"error": "Такой карточки нет"}, status=400)
        wf_id = form.get("wf", "").strip()
        if not wf_id.isdigit():
            return web.json_response({"error": "Впишите ID workflow RunningHub (только цифры из адреса workflow)"}, status=400)
        need = rhlib.missing(cid, files)
        if need:
            return web.json_response({"error": need}, status=400)
        try:
            graph, seed = rhlib.build(cid, {k: form.get(k) for k in ("prompt", "duration", "aspect", "mp", "speed", "dmad", "seed", "ref_size")}, files)
        except (ValueError, KeyError) as e:
            return web.json_response({"error": f"Неверные значения: {e}"}, status=400)
        return await self.rh_launch(rh, cid, graph, seed, wf_id, form.get("instance"), form.get("prompt", ""), form.get("aspect", "16:9"), form.get("duration"), form=form)

    async def rh_launch(self, rh, cid, graph, seed, wf_id, inst, prompt, aspect, duration, final_mp=None, sub=None, extra=None, *, form=None):
        """Send a ready graph of a library card to RunningHub and watch the task."""
        inst = inst if inst in cloud.INSTANCE_TYPES else "default"
        ids = dict(self.config.get("rh_cards") or {})
        ids[cid] = wf_id
        self.config.update(rh_cards=ids, rh_instance=inst, rh_workflow_id=wf_id)
        try:
            bal0 = cloud.balance(await rh.account())   # to tell the user what this very video cost
        except Exception:
            bal0 = None
        try:
            task = await rh.create(graph, wf_id, inst)
        except cloud.CloudError as e:
            return web.json_response({"error": str(e)}, status=400)
        pid = "rh-" + task
        dur = float(duration or 0)
        mp = float(final_mp or graph[rhlib.CARDS[cid]["nodes"]["res"]]["inputs"]["megapixels"])
        meta = {"mode": "rh", "sub": sub or f"{rhlib.CARDS[cid]['title']} · RunningHub", "prompt": str(prompt)[:2000],
                "aspect": aspect, "q": f"{mp:g} МП", "len": dur, "seed": seed, "cloud": True,
                "rh": {"card": rhlib.CARDS[cid]["title"], "gpu": {"default": "24 ГБ", "plus": "48 ГБ", "ultra": "84 ГБ"}.get(inst, inst),
                       "mp": mp, "mult": graph[rhlib.CARDS[cid]["nodes"]["res"]]["inputs"].get("multiple", 32), "task": task, "bal0": bal0,
                       "t0": datetime.now().timestamp(), "wf": wf_id, "out": rhlib.CARDS[cid].get("out")}}
        if extra:
            meta.update(extra)
        if project := studio_project_of(form or {}):
            workspace = {"studio": "rhlong", "video": "video", "lipsync": "lipsync"}.get(cid, "rh" + cid)
            meta["studio_project"] = {**project, "folder": self.studio_project_folder(project), "workspace": workspace}
        self.jobs[pid] = {"prompt_id": pid, "state": "queued", "stages": {}, "stage": None, "meta": meta, "task": task}
        await self.start_generation_clock(pid, graph, "cloud")
        asyncio.create_task(self.poll_cloud(rh, pid))
        return web.json_response({"prompt_id": pid, "seed": seed})

    async def h_generate_rhaction(self, req):
        """The «Экшн-видео» page of the RunningHub library: the same form as the local page, the graph is the ready RunningHub workflow."""
        rh = self.rh_client()
        if not rh:
            return web.json_response({"error": "Сначала вставьте API-ключ RunningHub и нажмите «Сохранить»"}, status=400)
        try:
            form, prompt, aspect, quality, seed, images, videos, audios, seconds = await self.read_ref_form(req, 6, rh=rh)
        except cloud.CloudError as e:
            return web.json_response({"error": str(e)}, status=400)
        wf_id = form.get("wf", "").strip()
        if not wf_id.isdigit():
            return web.json_response({"error": "Впишите ID workflow RunningHub (вверху страницы, рядом с ключом)"}, status=400)
        files = {**{f"img{i}": n for i, n in enumerate(images)}, **{f"rvid{i}": n for i, n in enumerate(videos)}, **{f"aud{i}": n for i, n in enumerate(audios)}}
        ref_size = form.get("ref_size") if form.get("ref_size") in ("match", "max") else "max"
        dmad, speed = lora_strength(form, "dmad", 0.8), lora_strength(form, "speed", 4.0)   # None: the user switched it off
        mp = round(wf.QUALITY[quality] / 1048576, 3)
        try:
            graph, seed = rhlib.build("action", {"prompt": wf.lipsync_prompt(prompt, len(images), int(form.get("_nown") or 0)), "duration": seconds, "aspect": aspect, "mp": mp,
                                                 "ref_size": ref_size, "seed": seed, "dmad": 0.0 if dmad is None else dmad,
                                                 "speed": 0.0 if speed is None else speed}, files)
        except (ValueError, KeyError) as e:
            return web.json_response({"error": f"Неверные значения: {e}"}, status=400)
        return await self.rh_launch(rh, "action", graph, seed, wf_id, form.get("instance"), prompt, aspect, seconds, form=form)

    async def h_generate_rhactionsc(self, req):
        """The «Экшн-видеостудия» page of the RunningHub library: also serves the RunningHub «Видеостудия» and «Создание клипа». The UI sends one scene per task (part=k); scene k>0 gets the last
        frame of the previous finished scene as an extra picture (cont0), because RunningHub keeps no saved state. Without part the scenes are glued into ONE multi-shot prompt."""
        rh = self.rh_client()
        if not rh:
            return web.json_response({"error": "Сначала вставьте API-ключ RunningHub и нажмите «Сохранить»"}, status=400)
        fields = ("img0", "img1", "img2", "img3", "img4", "aud0", "aud1", "aud2", "rvid0", "rvid1", "rvid2", "cont0", "uvid0", "uvid1", "aref0", "aref1") + tuple(f"simg{i}_{j}" for i in range(80) for j in range(9)) + tuple(f"svoice{i}" for i in range(80)) + tuple(f"samp{i}_{j}" for i in range(80) for j in range(2)) + ("rmaud0", "rmaud1", "rmaud2", "prevvid", "clipsong")
        try:
            form, files, _p, aspect, quality, seed = await self.read_form(req, fields, need_prompt=False, rh=rh)
        except cloud.CloudError as e:
            return web.json_response({"error": str(e)}, status=400)
        wf_id = form.get("wf", "").strip()
        if not wf_id.isdigit():
            return web.json_response({"error": "Впишите ID workflow RunningHub (вверху страницы, рядом с ключом)"}, status=400)
        cid = form.get("card") if form.get("card") in ("studio", "clip") else "actionsc"   # the «Видеостудия» and «Создание клипа» pages have their own cards (own workflow ID)
        try:
            raw = [(str(x.get("prompt", "")).strip(), float(x.get("sec", 5)), i) for i, x in enumerate(json.loads(form.get("scenes") or "[]"))]
        except (ValueError, TypeError, AttributeError):
            raw = []
        scenes = [(p, max(1.0, min(15.0, sec)), i) for p, sec, i in raw if p][:80]
        if not scenes:
            return web.json_response({"error": "Напишите хотя бы одну сцену"}, status=400)
        part = form.get("part", "").strip()
        one = None
        if part.isdigit():   # one scene alone (the «Сделать эту сцену» button): every scene is a separate task on RunningHub, nothing is continued
            one = next((x for x in scenes if x[2] == int(part)), None)
            if not one:
                return web.json_response({"error": "Эта сцена пустая: напишите для неё текст"}, status=400)
        total = one[1] if one else sum(sec for _, sec, _ in scenes)
        if total > 25.5:
            return web.json_response({"error": f"На RunningHub весь ролик одним заданием не длиннее 25 секунд (у вас {total:.0f} с). Сократите сцены."}, status=400)
        parts, t = [], 0.0
        subj = {}   # RefMod lines "<Subject N> is ..." sit once at the top of the glued prompt, not in front of every scene
        cut = []
        for p, sec, i in ([one] if one else scenes):
            if p.startswith("<Subject "):
                head, _, p = p.partition("\n\n")
                for chunk in re.split(r"(?=<Subject \d+> is )", head):
                    mm = re.match(r"<Subject (\d+)>", chunk)
                    if mm:
                        subj.setdefault(mm.group(1), chunk.strip())
            cut.append((p, sec, i))
        defs_line = " ".join(subj[k] for k in sorted(subj))
        for k, (p, sec, _i) in enumerate(cut):
            parts.append(p if k == 0 else f"[Shot {k + 1}] At {int(t // 60):02d}:{t % 60:06.3f}, a new plan: {p}")
            t += sec
        images = [files[f"img{i}"] for i in range(5) if f"img{i}" in files]
        images += [files[f"simg{i}_{j}"] for _p, _s, i in ([one] if one else scenes) for j in range(9) if f"simg{i}_{j}" in files]
        studio_cont = bool(cid in ("studio", "clip") and one and files.get("prevvid"))   # the Video studio continues by the previous CLIP (like the local studio), not by a picture
        cont = None if studio_cont else (files.get("cont0") if one else None)   # the last frame of the previous finished scene: this scene starts from it
        images = images[:9 - (1 if cont else 0)]
        if cont:
            images.append(cont)
            parts[0] = (f"<Picture {len(images)}> is the last frame of the previous shot: this shot starts exactly from this frame, the same place, "
                        "the same characters, clothes and light, and continues the action without a cut.\n\n") + parts[0]
        rvids = [files[f"rvid{i}"] for i in range(3) if f"rvid{i}" in files]
        n_rm = len(rvids)
        uvids = [files[f"uvid{i}"] for i in range(2) if f"uvid{i}" in files][:max(0, 3 - n_rm)]   # the user's own camera videos: <Video N> after the Reference Mode ones
        rvids = rvids + uvids
        cam = list(range(n_rm + 1, n_rm + 1 + len(uvids)))
        if not images and not rvids and cid not in ("studio", "clip"):   # the Video studio and the clip may go by text alone, as the local ones do
            return web.json_response({"error": "Добавьте хотя бы одно изображение героя или локации"}, status=400)
        rfiles = {f"img{i}": n for i, n in enumerate(images)}
        rfiles.update({f"rvid{i}": n for i, n in enumerate(rvids)})
        auds = [files[f"aud{i}"] for i in range(3) if files.get(f"aud{i}")]
        n_voice = 0
        n_rmv = 0
        labs = []
        if cid == "studio":   # the voice of the scene and the sound references go in as audio references (RunningHub cannot lock a voice like the local graph does: the model takes the timbre)
            own_s = [(files[f"samp{one[2]}_{j}"], form.get(f"samplab{one[2]}_{j}", "")) for j in range(2) if one and files.get(f"samp{one[2]}_{j}")]   # voice samples of this scene (a dialogue: man + woman)
            smp = own_s or [(files[f"aref{i}"], "") for i in range(2) if files.get(f"aref{i}")]
            vo_a = [files[f"svoice{one[2]}"]] if one and files.get(f"svoice{one[2]}") and not (one and cid == "studio") else []   # the Video studio locks the voice in the graph (exact words), the other pages give it as a reference
            extra_a = vo_a + [x[0] for x in smp]
            labs = [""] * len(vo_a) + [x[1] for x in smp]
            n_rmv = len(auds)   # voices of the Reference Mode heroes are <Audio 1..>, ours come after them
            auds = (auds + extra_a)[:3]
            n_voice = max(0, len(auds) - n_rmv)
        for i, n in enumerate(auds):
            rfiles[f"aud{i}"] = n
        ref_size = form.get("ref_size") if form.get("ref_size") in ("match", "max") else "max"
        dmad, speed = lora_strength(form, "dmad", 0.8), lora_strength(form, "speed", 4.0)
        width, height = wf.resolution(aspect, quality, form)
        amodel = "hybrid" if form.get("amodel") == "action" else "sing"   # the same two buttons as in the local studio
        text = (defs_line + "\n\n" if defs_line else "") + "\n\n".join(parts)
        if cid in ("studio", "clip") and one:   # the SAME scene graph as the local Video studio (see rhstudio.py), models and attention nodes of the RunningHub graph
            try:
                sfiles = dict(rfiles)
                if files.get(f"svoice{one[2]}"):
                    sfiles["voice"] = files[f"svoice{one[2]}"]
                if files.get("clipsong"):   # the clip, and the Video studio with the user's own track
                    sfiles["song"] = files["clipsong"]
                    sfiles["song_lead"] = float(form.get("clipsong_lead") or 0)
                if studio_cont:
                    sfiles["prev"] = files["prevvid"]
                    sfiles["prev_frames"] = int(float(form.get("prevframes") or 0))
                graph, seed = rhstudio.build(rhlib.load("studio"), {"prompt": wf.lipsync_prompt(text, len(images), 0, cam, n_voice, labs, n_rmv),
                                                                    "width": width, "height": height, "seed": seed, "seconds": one[1], "pika": form.get("apika") == "1",
                                                                    "ref_size": "match",
                                                                    **({"dmad": dmad or 0.0, "speed": speed or 0.0} if cid == "clip" else {})}, sfiles)   # the clip may use DMAD and Speed Slider (off unless chosen)   # like the local studio
            except (ValueError, KeyError) as e:
                return web.json_response({"error": f"Неверные значения: {e}"}, status=400)
            return await self.rh_launch(rh, cid, graph, seed, wf_id, form.get("instance"), text, aspect, total, final_mp=width * height / 1048576,
                                        sub=f"сцена {int(part) + 1} из {len(raw)} · RunningHub",
                                        extra={"long": {"run": form.get("run", ""), "part": int(part), "n": len(raw), "draft": False, "test": False, "kind": "action"}}, form=form)
        try:
            graph, seed = rhlib.build(cid, {"prompt": wf.lipsync_prompt(text, len(images), 0, cam, n_voice, ([""] * 0 + labs) if cid == "studio" else (), n_rmv if cid == "studio" else 0), "width": width, "height": height,
                                                   "frames": wf.frames(total), "model": amodel, "pika": form.get("apika") == "1",
                                                   "ref_size": ref_size, "seed": seed, "dmad": 0.0 if dmad is None else dmad,
                                                   "speed": 0.0 if speed is None else speed}, rfiles)
        except (ValueError, KeyError) as e:
            return web.json_response({"error": f"Неверные значения: {e}"}, status=400)
        return await self.rh_launch(rh, cid, graph, seed, wf_id, form.get("instance"), text, aspect, total, final_mp=width * height / 1048576,
                                    sub=(f"экшн · сцена {int(part) + 1} из {len(raw)} · RunningHub" if one else None),
                                    extra=({"long": {"run": form.get("run", ""), "part": int(part), "n": len(raw), "draft": False, "test": False, "kind": "action"}} if one else None), form=form)

    async def h_generate_rhlipsync(self, req):
        """The «Lipsync» page of the RunningHub library: the same form as the local page (the audio clip is already cut there)."""
        rh = self.rh_client()
        if not rh:
            return web.json_response({"error": "Сначала вставьте API-ключ RunningHub и нажмите «Сохранить»"}, status=400)
        ref_fields = tuple(f"ref{i}" for i in range(9))
        try:
            form, files, prompt, aspect, quality, seed = await self.read_form(req, ref_fields + ("audio", "rvid0", "rvid1", "rvid2"), rh=rh)
        except cloud.CloudError as e:
            return web.json_response({"error": str(e)}, status=400)
        wf_id = form.get("wf", "").strip()
        if not wf_id.isdigit():
            return web.json_response({"error": "Впишите ID workflow RunningHub (вверху страницы, рядом с ключом)"}, status=400)
        if "audio" not in files:
            return web.json_response({"error": "Загрузите аудио"}, status=400)
        refs = [files[f] for f in ref_fields if f in files]
        rvids = [files[f"rvid{i}"] for i in range(3) if f"rvid{i}" in files]
        if not refs and not rvids:
            return web.json_response({"error": "Добавьте хотя бы один референс — лицо персонажа"}, status=400)
        try:
            seconds = float(form.get("audio_len", 0))
        except ValueError:
            seconds = 0.0
        if not 1 <= seconds <= 15:
            return web.json_response({"error": "Фрагмент аудио должен быть от 1 до 15 секунд"}, status=400)
        ref_size = form.get("ref_size") if form.get("ref_size") in ("match", "max") else "max"
        scale = wf.lipsync_scale(quality)
        final_mp = round(wf.QUALITY[quality] / 1048576, 3)
        first_mp = round(final_mp / scale ** 2, 3)   # the first pass is small, the second one enlarges it by `scale`
        realism = lora_strength(form, "realism", None)   # off unless the user switched it on
        rfiles = {**{f"img{i}": n for i, n in enumerate(refs)}, **{f"rvid{i}": n for i, n in enumerate(rvids)}, "audio": files["audio"]}
        try:
            graph, seed = rhlib.build("lipsync", {"prompt": wf.lipsync_prompt(prompt, len(refs)), "duration": seconds, "aspect": aspect, "mp": first_mp,
                                                  "ref_size": ref_size, "seed": seed, "scale": scale, "realism": 0.0 if realism is None else realism,
                                                  "accel": form.get("rh_accel") == "1"}, rfiles)
        except (ValueError, KeyError) as e:
            return web.json_response({"error": f"Неверные значения: {e}"}, status=400)
        return await self.rh_launch(rh, "lipsync", graph, seed, wf_id, form.get("instance"), prompt, aspect, seconds, final_mp, form=form)

    async def h_generate_rhvideo(self, req):
        """The «Image-to-Video» page of the RunningHub library (Fast Video): text, first frame, first + last frame, a loop."""
        rh = self.rh_client()
        if not rh:
            return web.json_response({"error": "Сначала вставьте API-ключ RunningHub и нажмите «Сохранить»"}, status=400)
        try:
            form, files, prompt, aspect, quality, seed = await self.read_form(req, ("first", "last"), rh=rh)
        except cloud.CloudError as e:
            return web.json_response({"error": str(e)}, status=400)
        wf_id = form.get("wf", "").strip()
        if not wf_id.isdigit():
            return web.json_response({"error": "Впишите ID workflow RunningHub (вверху страницы, рядом с ключом)"}, status=400)
        seconds = min(MAX_SECONDS, max(3.0, float(form.get("duration", 5))))
        first = files.get("first")
        last = files.get("last") if first else None
        loop = bool(first) and form.get("loop") == "1"
        mp = round(wf.QUALITY[quality] / 1048576, 3)
        try:
            graph, seed = rhlib.build("video", {"prompt": prompt, "duration": seconds, "aspect": aspect, "mp": mp, "seed": seed, "loop": loop},
                                      {k: v for k, v in (("first", first), ("last", last)) if v})
        except (ValueError, KeyError) as e:
            return web.json_response({"error": f"Неверные значения: {e}"}, status=400)
        sub = "Зацикленное видео" if loop else "Кадр → кадр" if last else "Изображение → видео" if first else "Текст → видео"
        return await self.rh_launch(rh, "video", graph, seed, wf_id, form.get("instance"), prompt, aspect, seconds, sub=sub + " · RunningHub", form=form)

    async def h_generate_rhrefs(self, req):
        """The «Референсы» page of the RunningHub library: the same form as the local page, the graph is the ready RunningHub workflow."""
        rh = self.rh_client()
        if not rh:
            return web.json_response({"error": "Сначала вставьте API-ключ RunningHub и нажмите «Сохранить»"}, status=400)
        try:
            form, prompt, aspect, quality, seed, images, videos, audios, seconds = await self.read_ref_form(req, 9, rh=rh)
        except cloud.CloudError as e:
            return web.json_response({"error": str(e)}, status=400)
        wf_id = form.get("wf", "").strip()
        if not wf_id.isdigit():
            return web.json_response({"error": "Впишите ID workflow RunningHub (вверху страницы, рядом с ключом)"}, status=400)
        files = {**{f"img{i}": n for i, n in enumerate(images)}, **{f"vid{i}": n for i, n in enumerate(videos)}, **{f"aud{i}": n for i, n in enumerate(audios)}}
        ref_size = form.get("ref_size") if form.get("ref_size") in ("match", "max") else "max"
        steps = int(form["steps"]) if str(form.get("steps", "")).isdigit() else 6   # as the local page: 4 fast, 6 balance, 8 dynamics
        mp = round(wf.QUALITY[quality] / 1048576, 3)
        try:
            graph, seed = rhlib.build("refs", {"prompt": wf.lipsync_prompt(prompt, len(images), int(form.get("_nown") or 0)), "duration": seconds, "aspect": aspect,
                                               "mp": mp, "ref_size": ref_size, "seed": seed, "steps": steps,
                                               "accel": form.get("rh_accel") == "1"}, files)
        except (ValueError, KeyError) as e:
            return web.json_response({"error": f"Неверные значения: {e}"}, status=400)
        return await self.rh_launch(rh, "refs", graph, seed, wf_id, form.get("instance"), prompt, aspect, seconds, form=form)

    async def rh_finish(self, rh, item, video):
        """The facts about one finished RunningHub video: time, cost (Wallet before/after), card, size, task number."""
        info = item["rh"]
        info["secs"] = round(datetime.now().timestamp() - info.pop("t0", datetime.now().timestamp()))
        mp = info.get("mp") or 1.0
        m = info.get("mult") or 32
        try:
            aw, ah = (float(x) for x in str(item.get("aspect") or "16:9").split(":"))
        except ValueError:
            aw, ah = 16.0, 9.0
        item["res"] = f'{round((mp * 1048576 * aw / ah) ** 0.5 / m) * m}×{round((mp * 1048576 * ah / aw) ** 0.5 / m) * m}'
        # whatever RunningHub itself says about this task's price/time (field names are not documented: keep the short plain ones)
        info["billing"] = {k: v for k, v in video.items()
                           if isinstance(v, (int, float, str)) and len(str(v)) < 40 and "url" not in k.lower() and k.lower() not in ("filetype", "nodeid")}
        await asyncio.sleep(3)   # the payment is booked a moment after the task ends
        try:
            bal1 = cloud.balance(await rh.account())
        except Exception:
            bal1 = None
        info["bal1"] = bal1
        if info.get("bal0") is not None and bal1 is not None:
            info["cost"] = round(info["bal0"] - bal1, 4)

    async def h_setup_cloud(self, _req):
        """First-run or settings choice "RunningHub only": nothing installed locally."""
        if not self.config.get("rh_key"):
            return web.json_response({"error": "Сначала вставьте и сохраните API-ключ RunningHub"}, status=400)
        self.config.update(engine="cloud", rh_enabled=False, setup_done=True, modes=list(catalog.MODE_ROLES))
        return web.json_response({"ok": True})

    async def h_cloud_test(self, _req):
        key = self.config.get("rh_key")
        if not key:
            return web.json_response({"error": "Вставьте API-ключ"}, status=400)
        rh = cloud.RunningHub(self.session, key, self.config.get("rh_host", "ai"))
        try:
            acc = await rh.account()
            names = await rh.model_names(self.config.get("rh_workflow_id")) if self.config.get("rh_workflow_id") else set()
        except cloud.CloudError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True, "account": acc, "models": sorted(names)[:40]})

    async def queue_cloud(self, rh, graph, stages, meta):
        if not self.config.get("rh_workflow_id"):
            return web.json_response({"error": "Укажите ID любого вашего workflow на RunningHub (раздел «Настройки» → «Облако»)"},
                                     status=400)
        if getattr(self, "rh_models", None) is None:
            try:
                self.rh_models = await rh.model_names(self.config.get("rh_workflow_id"))
            except cloud.CloudError:
                self.rh_models = set()
        cloud.remap_models(graph, self.rh_models)
        try:
            task = await rh.create(graph, self.config.get("rh_workflow_id"), self.config.get("rh_instance", "default"))
        except cloud.CloudError as e:
            return web.json_response({"error": str(e)}, status=400)
        pid = "rh-" + task
        self.jobs[pid] = {"prompt_id": pid, "state": "queued", "stages": {}, "stage": None,
                          "meta": dict(meta, cloud=True), "task": task}
        await self.start_generation_clock(pid, graph, "cloud")
        asyncio.create_task(self.poll_cloud(rh, pid))
        return web.json_response({"prompt_id": pid, "seed": meta["seed"]})

    async def poll_cloud(self, rh, pid):
        job = self.jobs.get(pid)
        last = None
        try:
            while pid in self.jobs:
                status = await rh.status(job["task"])
                if status != last:
                    last = status
                    stage = {"QUEUED": "cloud_queued", "RUNNING": "cloud_run"}.get(status)
                    if stage:
                        await self.send_stage(job, stage)
                if status == "SUCCESS":
                    if pid in getattr(self, "_generation_clocks", {}):
                        await self.send_stage(job, "archive")
                    outs = await rh.outputs(job["task"]) or []
                    if job.get("image"):
                        await self.finish_rh_image(job, pid, outs)
                        return
                    vids = [o for o in outs if str(o.get("fileType", "")).lower() in ("mp4", "webm", "mov", "mkv")
                            or str(o.get("fileUrl", "")).lower().split("?")[0].endswith((".mp4", ".webm", ".mov"))]
                    out_node = (job["meta"].get("rh") or {}).get("out")
                    video = (next((o for o in vids if str(o.get("nodeId")) == str(out_node)), None) or (vids[-1] if vids else None)) if out_node else (vids[0] if vids else None)
                    if not video:
                        raise cloud.CloudError("RunningHub не вернул видео")
                    folder = DATA_DIR / "cloud"
                    if project := job["meta"].get("studio_project"):
                        folder = self.project_results_path(project["id"]) or (self.results_dir() / "Проекты" / project["folder"])
                    dest = folder / f'{pid}.mp4'
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    async with self.session.get(video["fileUrl"]) as r:
                        dest.write_bytes(await r.read())
                    self.jobs.pop(pid, None)
                    item = dict(job["meta"], id=uuid.uuid4().hex[:12], prompt_id=pid,
                                date=datetime.now().isoformat(timespec="seconds"), fav=False,
                                file={"type": "local", "path": str(dest), "filename": dest.name})
                    if video.get("consumeCoins"):
                        item["sub"] = f'{item.get("sub", "")} · ☁ {video["consumeCoins"]} RH'.strip(" ·")
                    if isinstance(item.get("rh"), dict):
                        await self.rh_finish(rh, item, video)
                    self.library.add(item)
                    await self.broadcast({"type": "done", "prompt_id": pid, "item": self.public(item)})
                    return
                if status == "FAILED":
                    await rh.outputs(job["task"])  # raises with the failure reason
                    raise cloud.CloudError("Задание на RunningHub завершилось ошибкой")
                await asyncio.sleep(5)
        except Exception as e:
            if pid in self.jobs:
                self.jobs.pop(pid, None)
                msg = str(e)
                if job.get("image"):
                    msg = rhimg.explain(msg, getattr(e, "node_errors", None), *job["image"])
                await self.broadcast({"type": "error", "prompt_id": pid, "message": msg})

    # ---------- pictures on RunningHub (the same graphs as on the own ComfyUI) ----------

    def image_route(self, handler):
        """A picture handler that works on RunningHub when the page asks for it (?cloud=1) or the whole program runs in the cloud."""
        async def run(req):
            rh = self.rh_client() if req.query.get("cloud") == "1" else self.rh()
            if req.query.get("cloud") == "1" and not rh:
                return web.json_response({"error": "Сначала вставьте API-ключ RunningHub и нажмите «Сохранить»"}, status=400)
            token = RH_IMAGE.set(rh)
            project_token = IMAGE_PROJECT.set(None)
            try:
                return await handler(req)
            finally:
                IMAGE_PROJECT.reset(project_token)
                RH_IMAGE.reset(token)
        return run

    def rh_default_names(self):
        """{role: standard file name} of the chosen model variants."""
        return {r: catalog.VARIANTS[r][v]["name"] for r, v in self.choice().items()}

    async def queue_rh_image(self, rh, graph, stages, meta, titles):
        key = rhimg.model_of(graph)
        if not key:
            return web.json_response({"error": "Эта функция пока работает только на своём ComfyUI."}, status=400)
        wf_id = self.rh_image_ids()[key]
        rhimg.default_names(graph, self.model_names, self.rh_default_names())
        saved = None
        try:
            saved = await rh.workflow(wf_id)
        except cloud.CloudError as e:
            if wf_id != rhimg.DEFAULT_IDS[key]:   # the shipped workflow may not be readable with another account's key: the graph is sent anyway
                return web.json_response({"error": f"Не получилось открыть workflow {wf_id} на RunningHub: {e}\nЧто делать: проверьте номер (цифры из адреса workflow), "
                                                  "что workflow сохранён в вашем аккаунте и что ключ от этого же аккаунта."}, status=400)
        if saved is not None:
            rhimg.adapt(graph, saved)
        try:
            task = await rh.create(graph, wf_id, self.config.get("rh_instance", "default"))
        except cloud.CloudError as e:
            return web.json_response({"error": rhimg.explain(str(e), e.node_errors, graph, key, wf_id, saved)}, status=400)
        pid = "rh-" + task
        meta = dict(meta, cloud=True, sub=f'{meta.get("sub", "")} · RunningHub'.strip(" ·"))
        self.jobs[pid] = {"prompt_id": pid, "state": "queued", "stages": {}, "stage": None, "meta": meta, "task": task,
                          "titles": titles or {}, "image": (graph, key, wf_id, saved)}
        await self.start_generation_clock(pid, graph, "cloud")
        asyncio.create_task(self.poll_cloud(rh, pid))
        return web.json_response({"prompt_id": pid, "seed": meta["seed"]})

    async def finish_rh_image(self, job, pid, outs):
        """The pictures of a finished RunningHub task go to the library."""
        ext = lambda o: (str(o.get("fileType") or "") or str(o.get("fileUrl", "")).split("?")[0].rsplit(".", 1)[-1]).lower()
        pics = [o for o in outs if ext(o) in ("png", "jpg", "jpeg", "webp")][:12]
        if not pics:
            raise cloud.CloudError("RunningHub закончил работу, но не вернул картинку")
        title = lambda o: str(job["titles"].get(str(o.get("nodeId")), ""))
        pics.sort(key=lambda o: (0 if title(o).startswith("Лист") else 1, title(o)))
        items = []
        for i, o in enumerate(pics):
            folder = DATA_DIR / "cloud"
            if project := job["meta"].get("studio_project"):
                folder = self.project_results_path(project["id"]) or (folder / "Проекты" / project["folder"])
            dest = folder / f"{pid}_{i + 1}.{ext(o)}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            async with self.session.get(o["fileUrl"]) as r:
                if r.status != 200:
                    raise cloud.CloudError(f"Картинка готова, но не скачалась с RunningHub (HTTP {r.status}). Возьмите её на сайте в истории заданий.")
                dest.write_bytes(await r.read())
            item = dict(job["meta"], id=uuid.uuid4().hex[:12], prompt_id=pid, date=datetime.now().isoformat(timespec="seconds"), fav=False,
                        kind="image", ext=ext(o), file={"type": "local", "path": str(dest), "filename": dest.name})
            label = re.split(r"\s*[(\[]", title(o).split(":")[-1].strip())[0].strip()[:24]
            if label:
                item["label"] = label
            self.library.add(item)
            items.append(self.public(item))
        self.jobs.pop(pid, None)
        await self.broadcast({"type": "done", "prompt_id": pid, "item": items[0], "items": items})

    def rh_image_ids(self):
        return {**rhimg.DEFAULT_IDS, **{k: v for k, v in (self.config.get("rh_images") or {}).items() if v}}

    async def h_rh_images(self, req):
        """The page settings of pictures on RunningHub: the workflow number of each picture model and the GPU."""
        if req.method == "POST":
            b = await req.json()
            if "model" in b:
                key, wid = str(b.get("model")), str(b.get("id", "")).strip()
                digits = re.search(r"\d{12,}", wid)   # the whole address of the workflow may be pasted
                if key not in rhimg.MODELS or (wid and not digits):
                    return web.json_response({"error": "Номер workflow: только цифры из его адреса"}, status=400)
                ids = dict(self.config.get("rh_images") or {})
                ids[key] = digits.group(0) if wid else ""
                self.config.update(rh_images=ids)
            if b.get("instance") in cloud.INSTANCE_TYPES:
                self.config.update(rh_instance=b["instance"])
        c = self.config
        return web.json_response({"has_key": bool(c.get("rh_key")), "ids": self.rh_image_ids(), "instance": c.get("rh_instance", "default"),
                                  "cloud_only": bool(self.rh())})

    async def h_rh_images_check(self, req):
        """«Проверить workflow»: reads the saved workflow (free) and compares its files with what the program sends."""
        b = await req.json()
        key, style = str(b.get("model")), b.get("style")
        rh = self.rh_client()
        if not rh:
            return web.json_response({"error": "Сначала вставьте API-ключ RunningHub и нажмите «Сохранить»"}, status=400)
        if key not in rhimg.MODELS:
            return web.json_response({"error": "Такой модели нет"}, status=400)
        wf_id = self.rh_image_ids()[key]
        names = self.rh_default_names()
        if key == "krea" and style == "real":
            graph = wf.krea_real_graph(names, "x", 1024, 1024, 1, 1.5)[0]
        else:
            build = {"krea": wf.krea_graph, "flux": wf.flux_t2i_graph, "h3img": wf.h3img_t2i_graph,
                     "qwen": lambda m, p, w, h, s: wf.qwen_t2i_graph(m, p, "", w, h, s)}[key]
            graph = build(names, "x", 1024, 1024, 1)[0]
        rhimg.default_names(graph, {}, {})
        try:
            saved = await rh.workflow(wf_id)
        except cloud.CloudError as e:
            return web.json_response({"error": f"Не получилось открыть workflow {wf_id}: {e}. Проверьте номер и ключ."}, status=400)
        ok, lines = rhimg.check(graph, saved, key)
        return web.json_response({"ok": ok, "lines": lines})

    async def read_form(self, req, file_fields, need_prompt=True, rh=None):
        form, files = {}, {}
        rh = rh or self.rh()
        async for field in await req.multipart():
            if field.name in file_fields and field.filename:
                files[field.name] = await self.upload_input(field, rh)
            else:
                form[field.name] = await field.text()
        if scope := VIDEO_SCOPE.get():
            scope["project"] = studio_project_of(form)
            scope["draft"] = form.get("accel") == "sla"
        prompt = form.get("prompt", "").strip()
        aspect, quality = form.get("aspect", "16:9"), form.get("quality", "720p")
        if not prompt and need_prompt:
            raise web.HTTPBadRequest(text="Напишите промпт")
        if aspect not in wf.ASPECTS or quality not in wf.QUALITY:
            raise web.HTTPBadRequest(text="Неизвестный формат или качество")
        seed = int(form["seed"]) if form.get("seed", "").isdigit() else random.randrange(2 ** 50)
        return form, files, prompt, aspect, quality, seed

    async def fill_new_inputs(self, graph):
        """The nodes of other authors get new required fields with updates (e.g. continue_if_stopped in DLSS 5). Any plain field that is
        missing from the graph is filled with the default the user's own ComfyUI reports for its node; fields that are set are never touched."""
        cache = self.__dict__.setdefault("_oi_cache", {})
        now = time.time()
        for node in graph.values():
            cls = node.get("class_type", "")
            inputs = node.get("inputs")
            if not cls or not isinstance(inputs, dict):
                continue
            try:
                if cls not in cache or now - cache[cls][0] > 300:
                    _, oi = await self.comfy_json("GET", "/object_info/" + urllib.parse.quote(cls), timeout=aiohttp.ClientTimeout(total=10))
                    cache[cls] = (now, ((oi or {}).get(cls) or {}).get("input", {}).get("required", {}))
                for name, spec in cache[cls][1].items():
                    if name in inputs or not isinstance(spec, (list, tuple)) or not spec:
                        continue
                    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
                    if "default" in opts:
                        inputs[name] = opts["default"]
                    elif isinstance(spec[0], list) and spec[0]:
                        inputs[name] = spec[0][0]
                    elif spec[0] == "BOOLEAN":
                        inputs[name] = False
            except Exception:
                continue

    async def queue(self, graph, stages, meta, last_output=False, titles=None, *, studio_tune=None, studio_lora=None):
        scenes = stages.pop("__scenes__", None)   # which sampler is which scene (long video), for the progress text
        if project := IMAGE_PROJECT.get():
            project = {**project, "folder": self.studio_project_folder(project), "workspace": "images"}
            meta = {**meta, "studio_project": project}
            if not (RH_IMAGE.get() or self.rh()):
                for node in graph.values():
                    if node["class_type"] == "SaveImage":
                        inputs = node["inputs"]
                        prefix = inputs["filename_prefix"].rsplit("/", 1)[-1]
                        inputs["filename_prefix"] = f"H3Workspace/Проекты/{project['folder']}/{prefix}"
        if (meta or {}).get("mode") in ("krea", "qwen") and rhimg.model_of(graph):
            meta = dict(meta, model=rhimg.model_of(graph))   # shown in the Library: which model drew the picture
        if RH_IMAGE.get():
            return await self.queue_rh_image(RH_IMAGE.get(), graph, stages, meta, titles)
        rh = self.rh()
        if rh:
            return await self.queue_cloud(rh, graph, stages, meta)
        if getattr(self,"quant_repairing",False):
            raise web.HTTPServiceUnavailable(text="Подождите окончания исправления библиотек INT8.")
        if quant_runtime.graph_needs_runtime(graph):
            await self.require_quant_runtime()
        await self.stop_llm()  # the agent's model and H3 do not fit in VRAM together
        if (meta or {}).get("mode") != "accelerated" and (meta or {}).get("model") != "ideogram":
            self.apply_lora_strengths(graph)
        if scope := VIDEO_SCOPE.get():
            meta = self.video_queue_settings(graph, meta, scope)
        if studio_tune:
            wf.tune_sampling(graph, **{k: studio_tune[k] for k in ("steps", "sampler", "scheduler") if k in studio_tune})
            if studio_lora and "strength" in studio_tune:
                # The acceleration LoRA is appended after all optional LoRAs.
                for node in reversed(list(graph.values())):
                    inputs = node["inputs"]
                    if node["class_type"] == "LoraLoaderModelOnly" and inputs.get("lora_name") == studio_lora:
                        inputs["strength_model"] = studio_tune["strength"]
                        break
        await self.fill_new_inputs(graph)
        mode_key = (meta or {}).get("mode", "")
        # the animated live preview («see what comes out, stop in time») in the video modes that have none of their own; one switch in Settings
        if mode_key in ("video", "lipsync", "refs", "actor", "swap") and self.config.get("live_preview", True) \
                and not any(n.get("class_type") == "ModelPreviewOverrideKJ" for n in graph.values()):
            try:
                wf.add_preview(graph, await self.preview_opts("long"))
            except Exception as e:
                self.note_error(f"Живое превью не включилось: {e}")
        same = mode_key == getattr(self, "last_mode", None) and mode_key in ("krea", "kreareal", "qwen", "flux", "moss")
        self.last_mode = mode_key
        # nothing is running or waiting: drop the previous job's models and cache so each job starts clean.
        # Not between pictures of the same mode: the same big models would just be loaded from disk again.
        if not self.jobs and not same:
            try:
                await self.comfy_json("POST", "/free", json={"unload_models": True, "free_memory": True})
                await asyncio.sleep(1.5)
                cards = await asyncio.to_thread(self.monitor.gpus)
                active_uuid = self.gpu_settings(cards)["active_uuid"]
                gpu = next((card for card in cards if card["uuid"] == active_uuid), None)
                used = (gpu or {}).get("vram_used_gb")
                if used is not None and used > 2.5:  # right after /free ComfyUI itself holds well under this
                    await self.broadcast({"type": "notice", "text": (
                        f"Перед заданием занято {used:g} ГБ видеопамяти. Скорее всего, её держат другие программы "
                        "(браузер, Adobe, игры). Закройте их, иначе генерация может идти медленнее.")})
            except Exception:
                pass
        if getattr(self, "comfy_restarting", False):
            raise web.HTTPServiceUnavailable(text="ComfyUI перезапускается. Повторите запуск после подключения.")
        timing_submitted = time.monotonic()
        status, res = await self.comfy_json("POST", "/prompt", json={
            "prompt": graph, "client_id": CLIENT_ID,
            "extra_data": {"preview_method": "auto"}})
        if status != 200:
            return web.json_response({"error": comfy_error_text(res)}, status=400)
        pid = res["prompt_id"]
        self.jobs[pid] = {"prompt_id": pid, "state": "queued", "stages": stages, "stage": None, "meta": meta, "last_output": last_output, "titles": titles or {},
                          "graph": graph, "scenes": scenes,
                          "t0": asyncio.get_event_loop().time()}
        await self.start_generation_clock(pid, graph, submitted=timing_submitted)
        return web.json_response({"prompt_id": pid, "seed": meta["seed"], "queue_number": res.get("number")})

    async def comfy_old(self):
        """True when this ComfyUI is older than 0.45.0 (no MiniMax H3 Image / RelayVSR nodes)."""
        try:
            v = (await self.system_stats())["system"].get("comfyui_version") or ""
        except Exception:
            return False
        m = re.match(r"(\d+)\.(\d+)\.(\d+)", v)
        return bool(m) and int(m.group(1)) == 0 and int(m.group(2)) < 45

    async def need_models(self, mode, replaced=()):
        if scope := VIDEO_SCOPE.get():
            replaced = set(replaced) | set((scope["settings"].get("models") or {}))
        if RH_IMAGE.get():   # a picture for RunningHub: the models live there, this computer's ComfyUI is not asked about them
            if not self.model_names:
                await self.resolve_models()
            return
        if mode == "h3img" and not self.rh() and await self.comfy_old():
            how = ("Откройте «Настройки», блок «Движок», и нажмите «Обновить ComfyUI»." if self.config.get("engine") == "managed"
                   else "Закройте программу и ComfyUI, откройте в папке ComfyUI папку update и запустите update_comfyui.bat (только его), затем запустите снова.")
            raise web.HTTPBadRequest(text="MiniMax H3 Image нужен ComfyUI версии 0.45.0 или новее: ваш старше, поэтому нужного узла в нём нет. " + how)
        if mode == "moss" and not self.rh() and await self.comfy_old():
            how = ("Откройте «Настройки», блок «Движок», и нажмите «Обновить ComfyUI»." if self.config.get("engine") == "managed"
                   else "Закройте программу и ComfyUI, откройте в папке ComfyUI папку update и запустите update_comfyui.bat (только его), затем запустите снова.")
            raise web.HTTPBadRequest(text="MOSS-Image нужен ComfyUI версии 0.45.0 или новее: ваш старше, поэтому нужных узлов в нём нет. " + how)
        if mode == "moss" and self.rh():
            raise web.HTTPBadRequest(text="MOSS-Image пока работает только на своём ComfyUI, не на RunningHub.")
        if self.rh():  # models live on RunningHub
            if not self.model_names:
                self.model_names = {r: catalog.VARIANTS[r][v]["name"] for r, v in self.choice().items()}
            return
        if mode == "refs" and mode not in self.modes():
            # A clean or older profile may not list refs although the weights are
            # shared with Lipsync/Actor. Recheck actual categories before refusing.
            await self.resolve_models()
            if mode not in self.modes():
                required = catalog.MODE_ROLES[mode]
                entries = [catalog.model_entry(r, self.choice()[r]) for r in required if r not in self.model_found]
                if any(e["category"] not in self.model_checked for e in entries):
                    raise web.HTTPServiceUnavailable(text="Не удалось проверить модели референсов. Проверьте подключение ComfyUI и нажмите «Проверить снова».")
                raise web.HTTPBadRequest(text="ComfyUI не видит модели референсов: " + ", ".join(e["file"] for e in entries) + ". Откройте «Модели и файлы» в студии или нажмите «Проверить снова».")
        if mode not in self.modes():
            raise web.HTTPBadRequest(text="Этот режим не установлен. Добавьте его в разделе «Настройки».")
        if not self.model_names:
            await self.resolve_models()
        lost = [m["file"] for m in self.missing if m["role"] in catalog.MODE_ROLES[mode] and m["role"] not in replaced]
        if lost:  # the answer may be stale (ComfyUI was still starting, files finished downloading later): ask ComfyUI again before refusing
            await self.resolve_models()
            lost = [m["file"] for m in self.missing if m["role"] in catalog.MODE_ROLES[mode] and m["role"] not in replaced]
        if lost:
            raise web.HTTPBadRequest(text="ComfyUI не видит модели: " + ", ".join(lost)
                                     + ". Откройте раздел «Настройки».")

    # ---------- the user's own workflows (API format), for those with their own ComfyUI ----------

    def wf_path(self, wid):
        if not wid.isalnum():
            raise web.HTTPNotFound()
        return WORKFLOWS_DIR / f"{wid}.json"

    def wf_load(self, wid):
        p = self.wf_path(wid)
        if not p.exists():
            raise web.HTTPNotFound(text="Workflow не найден")
        return json.loads(p.read_text(encoding="utf-8"))

    async def h_wf_list(self, _req):
        items = []
        for p in sorted(WORKFLOWS_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True) if WORKFLOWS_DIR.exists() else []:
            try:
                items.append({"id": p.stem, "name": json.loads(p.read_text(encoding="utf-8")).get("name", p.stem)})
            except (OSError, ValueError):
                pass
        return web.json_response(items)

    async def h_wf_add(self, req):
        body = await req.json()
        graph = body.get("graph")
        try:
            customwf.validate_api(graph)
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e))
        WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
        wid = uuid.uuid4().hex[:10]
        name = (body.get("name") or "Мой workflow").strip()[:80]
        self.wf_path(wid).write_text(json.dumps({"name": name, "graph": graph}, ensure_ascii=False), encoding="utf-8")
        return web.json_response({"id": wid, "name": name})

    async def h_wf_delete(self, req):
        p = self.wf_path(req.match_info["id"])
        p.unlink(missing_ok=True)
        return web.json_response({"ok": True})

    async def wf_infos(self, graph):
        """/object_info of every node class the workflow uses (a class ComfyUI does not know is left out)."""
        async def one(cls):
            try:
                status, data = await self.comfy_json("GET", f"/object_info/{cls}", timeout=aiohttp.ClientTimeout(total=15))
            except Exception:
                raise web.HTTPServiceUnavailable(text="ComfyUI не отвечает")
            return cls, (data[cls] if status == 200 and isinstance(data, dict) and cls in data else None)
        pairs = await asyncio.gather(*(one(c) for c in {n["class_type"] for n in graph.values()}))
        return {c: i for c, i in pairs if i is not None}

    async def h_wf_get(self, req):
        wf_file = self.wf_load(req.match_info["id"])
        report = customwf.analyze(wf_file["graph"], await self.wf_infos(wf_file["graph"]))
        return web.json_response({"id": req.match_info["id"], "name": wf_file["name"], **report})

    async def h_generate_custom(self, req):
        form, uploads = {}, {}
        async for field in await req.multipart():
            if field.name.startswith("f:") and field.filename:
                uploads[field.name[2:]] = await self.upload_input(field)
            else:
                form[field.name] = await field.text()
        wf_file = self.wf_load(form.get("wf", ""))
        graph = wf_file["graph"]
        report = customwf.analyze(graph, await self.wf_infos(graph))
        if report["missing_nodes"]:
            raise web.HTTPBadRequest(text="В вашем ComfyUI нет нод: " + ", ".join(sorted({m["cls"] for m in report["missing_nodes"]})))
        try:
            values = json.loads(form.get("values") or "{}")
        except ValueError:
            values = {}
        graph = customwf.apply_values(graph, values, uploads)
        await self.stop_llm()
        prompt = next((str(values.get(w["key"], w["value"])) for w in report["widgets"] if w["role"] == "prompt"), "")
        seed = next((values.get(w["key"], w["value"]) for w in report["widgets"] if w["role"] == "seed"), None)
        return await self.queue(graph, customwf.stage_map(graph), {
            "mode": "custom", "sub": wf_file["name"], "wf": form.get("wf"), "cw_values": values,
            "prompt": prompt, "aspect": "", "q": "", "len": 0.0, "res": "",
            "seed": seed if isinstance(seed, (int, float)) else None}, last_output=True,
            titles={nid: (n.get("_meta") or {}).get("title", "") for nid, n in graph.items() if n["class_type"].startswith("Save")})

    async def read_image_form(self, req):
        """Multipart form of the picture sections: text fields plus one optional file `image`."""
        form, image, extra, mask, crop = {}, None, [], None, None
        rh = RH_IMAGE.get()
        async for field in await req.multipart():
            if field.name == "image" and field.filename:
                image = await self.upload_input(field, rh)
            elif field.name == "mask" and field.filename:
                mask = await self.upload_input(field, rh)
            elif field.name == "crop" and field.filename:
                crop = await self.upload_input(field, rh)
            elif field.name == "orig" and field.filename:
                form["_orig"] = await self.upload_input(field, rh)
            elif field.name in ("image2", "image3", "image4", "image5") and field.filename:
                extra.append(await self.upload_input(field, rh))
            else:
                form[field.name] = await field.text()
        form["_extra"] = extra
        IMAGE_PROJECT.set(studio_project_of(form))
        if mask:
            form["_mask"] = mask
        if crop:
            form["_crop"] = crop
        seed = int(form["seed"]) if form.get("seed", "").isdigit() else random.randrange(2 ** 50)
        return form, image, seed

    async def need_relay_node(self):
        """The fast upscale uses a node that ComfyUI has had only since 0.45.0: say so in plain words instead of a node error."""
        try:
            _, oi = await self.comfy_json("GET", "/object_info/RelayVSRConditioning", timeout=aiohttp.ClientTimeout(total=15))
        except Exception:
            return   # ComfyUI does not answer: the usual error will tell
        if oi:
            return
        how = ("Закройте программу, откройте папку установки, затем ComfyUI_windows_portable\\update и запустите "
               "update_comfyui.bat. После этого запустите программу снова." if self.config.get("engine") == "managed" else
               "Обновите ComfyUI (в его папке update запустите update_comfyui.bat) и перезапустите его.")
        raise web.HTTPBadRequest(text="Для быстрого увеличения нужен ComfyUI версии 0.45.0 или новее: в вашем нет нужной функции. " + how
                                      + " Обычное («Качественнее — SeedVR2») работает и на старой версии.")

    async def h_upscale(self, req):
        """Improve the quality of a finished video or picture from the library (SeedVR2), the sound stays."""
        peek = await req.json()
        soft = peek.get("method") == "soft2k"  # "up to 2K", soft (pictures only)
        relay = peek.get("engine") == "relay"   # the fast RelayVSR x2 (video only) instead of SeedVR2
        dlss = peek.get("engine") == "dlss"
        if dlss:
            await self.need_dlss_node((self.library.get(peek.get("id", "")) or {}).get("kind") == "image")
        else:
            await self.need_models("relayvsr" if relay else "upscale")
        if relay:
            await self.need_relay_node()
        if self.rh():
            raise web.HTTPBadRequest(text="Увеличение работает только на своём ComfyUI (не в облаке RunningHub).")
        body = peek
        item = self.library.get(body.get("id", ""))
        if not item:
            raise web.HTTPBadRequest(text="Файл не найден")
        if soft and item.get("kind") != "image":
            raise web.HTTPBadRequest(text="«До 2К» работает для изображений. Для видео выберите «Увеличить в 1,5 или 2 раза».")
        path = self.file_path(item)
        content = None
        if path and path.exists():
            content = path.read_bytes()
            suffix = path.suffix
        else:
            # output folder unknown (own ComfyUI without --output-directory): take the file from ComfyUI itself
            f = item["file"]
            params = {"filename": f.get("filename", ""), "subfolder": f.get("subfolder", ""), "type": f.get("type", "output")}
            try:
                async with self.session.get(self.comfy + "/view", params=params) as r:
                    if r.status == 200:
                        content = await r.read()
            except aiohttp.ClientError:
                content = None
            suffix = Path(f.get("filename", "")).suffix
        if not content:
            raise web.HTTPBadRequest(text="Файл не найден")
        return await self._upscale_core(body, item, content, suffix, relay, soft)

    async def h_dlss_check(self, req):
        """Does the user's ComfyUI have the DLSS 5 node (video / picture)? The window shows instructions instead of the settings if not."""
        out = {}
        for key, pic in (("video", False), ("image", True)):
            try:
                out[key] = bool(await self.need_dlss_node(pic))
            except web.HTTPBadRequest:
                out[key] = False
        out["managed"] = self.config.get("engine") == "managed"
        nd = self.dlss_nodes_dir()
        out["folder"] = bool(nd)
        out["comfy_dir"] = str(nd.parent) if nd else ""
        pack = nd / "ComfyUI-DLSS5-orex" if nd else None
        out["pack_dir"] = bool(pack and (pack / "__init__.py").is_file())
        out["runtime_file"] = bool(pack and (pack / "runtime" / "nvngx_dlssnr.dll").is_file())
        return web.json_response(out)

    def dlss_nodes_dir(self):
        """custom_nodes of the ComfyUI in use (the app's own, or the folder the user gave once), if known."""
        if self.config.get("engine") == "managed":
            root = self.comfy_root()
            d = root / "ComfyUI" / "custom_nodes" if root else None
        else:
            raw = str(self.config.get("own_comfy_dir") or "").strip().strip('"')
            base = Path(raw) if raw else None
            d = next((c for c in (base / "custom_nodes", base / "ComfyUI" / "custom_nodes") if c.is_dir()), None) if base else None
        return d if d and d.is_dir() else None

    async def h_dlss_open(self, req):
        """Opens the node's GitHub page or the custom_nodes folder: the user installs the DLSS 5 node and the NVIDIA file by hand."""
        body = await req.json()
        if body.get("what") == "github":
            webbrowser.open("https://github.com/orex2121/ComfyUI-DLSS5-orex/releases")
            return web.json_response({"ok": True})
        if body.get("what") == "dll":   # the link the node's author gives in his runtime\README.txt; the user downloads it himself
            webbrowser.open("https://github.com/orex2121/ComfyUI-DLSS5-orex/releases/download/nvngx-v1/nvngx_dlssnr.dll")
            return web.json_response({"ok": True})
        nd = self.dlss_nodes_dir()
        if not nd:
            raise web.HTTPBadRequest(text="Папка custom_nodes вашего ComfyUI не известна программе: откройте её сами (рядом с main.py ComfyUI).")
        pack = nd / "ComfyUI-DLSS5-orex" / "runtime"
        os.startfile(str(pack if body.get("what") == "runtime" and pack.is_dir() else nd))
        return web.json_response({"ok": True})

    async def need_dlss_node(self, pic=False):
        """Checks the unofficial DLSS 5 node; for a picture returns the class of the node named «DLSS 5 (OreX)» (its class name is not fixed here)."""
        try:
            if not pic:
                _, oi = await self.comfy_json("GET", "/object_info/DLSS5NeuralRenderingVideo", timeout=aiohttp.ClientTimeout(total=15))
                found = "DLSS5NeuralRenderingVideo" if oi else ""
            else:
                _, oi = await self.comfy_json("GET", "/object_info/DLSS5NeuralRendering", timeout=aiohttp.ClientTimeout(total=15))
                if oi:
                    return "DLSS5NeuralRendering"
                _, oi = await self.comfy_json("GET", "/object_info", timeout=aiohttp.ClientTimeout(total=60))
                found = next((k for k, v in (oi or {}).items() if "DLSS" in k.upper() and "VIDEO" not in k.upper()
                              and "image" in (v.get("input", {}).get("required", {}) or {})), "")
        except Exception:
            return "" if pic else None   # ComfyUI does not answer: the usual error will tell
        if not found:
            raise web.HTTPBadRequest(text="В вашем ComfyUI нет узла " + ("«DLSS 5 (OreX)» для картинок" if pic else "«DLSS 5 Video (OreX)»")
                                          + ". Откройте окно увеличения, вкладку DLSS 5: там установка по шагам. После установки перезапустите ComfyUI.")
        return found

    async def h_upscale_file(self, req):
        """The same enlarge for ANY file of the user (made elsewhere): the file comes with the request, not from the library."""
        form, content, name = {}, None, ""
        async for part in await req.multipart():
            if part.name == "file":
                name = part.filename or ""
                content = await part.read()
            else:
                form[part.name] = (await part.text()).strip()
        if not content:
            raise web.HTTPBadRequest(text="Файл не получен")
        suffix = Path(name).suffix.lower()
        pic = suffix in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
        relay = form.get("engine") == "relay"
        soft = form.get("method") == "soft2k"
        if form.get("engine") == "dlss":
            await self.need_dlss_node(pic)
        else:
            await self.need_models("relayvsr" if relay else "upscale")
        if relay:
            await self.need_relay_node()
        if self.rh():
            raise web.HTTPBadRequest(text="Увеличение работает только на своём ComfyUI (не в облаке RunningHub).")
        if soft and not pic:
            raise web.HTTPBadRequest(text="«До 2К» работает для изображений. Для видео выберите «Увеличить в 1,5 или 2 раза».")
        item = {"id": "", "kind": "image" if pic else "video", "res": form.get("res", ""), "len": float(form.get("len") or 0),
                "prompt": "Увеличение: " + name[:60], "aspect": "", "q": ""}
        return await self._upscale_core(form, item, content, suffix, relay, soft)

    async def _upscale_core(self, body, item, content, suffix, relay, soft):
        pic = item.get("kind") == "image"
        dlss = body.get("engine") == "dlss"
        if relay:
            if pic:
                raise web.HTTPBadRequest(text="Быстрое увеличение работает только для видео. Для изображения выберите SeedVR2.")
            try:
                w0, h0 = (int(x) for x in str(item.get("res", "")).split("×"))
                secs = float(item.get("len") or 0)
            except ValueError:
                w0 = h0 = 0; secs = 0.0
            if w0 and secs and w0 * h0 * secs > wf.RELAY_PIXEL_SECONDS:   # decoded in memory as a whole: longer clips do not fit
                ok_secs = wf.RELAY_PIXEL_SECONDS / (w0 * h0)
                raise web.HTTPBadRequest(text=f"Видео слишком большое для быстрого увеличения: оно целиком загружается в память. "
                                              f"При размере {w0}×{h0} можно не больше {ok_secs:.0f} с (у вас {secs:.0f} с). "
                                              f"Выберите SeedVR2 или сделайте ролик короче.")
        scale = 2.0 if relay else wf.UPSCALE_SCALES.get(str(body.get("scale")), 1.5)
        data = aiohttp.FormData()
        name = f"h3s_{uuid.uuid4().hex[:8]}{suffix or ('.png' if pic else '.mp4')}"
        data.add_field("image", content, filename=name, content_type="image/png" if pic else "video/mp4")
        data.add_field("subfolder", "h3studio")
        data.add_field("type", "input")
        status, res = await self.comfy_json("POST", "/upload/image", data=data)
        if status != 200:
            raise web.HTTPBadGateway(text="Не удалось передать файл в ComfyUI")
        video = f'{res["subfolder"]}/{res["name"]}' if res.get("subfolder") else res["name"]
        src_file = {"filename": res["name"], "subfolder": res.get("subfolder", ""), "type": "input"}  # the "before" of the before/after slider
        seed = random.randrange(2 ** 40)
        try:
            w, h = (int(x) for x in str(item.get("res", "")).split("×"))
            res = f"{round(w * scale / 2) * 2}×{round(h * scale / 2) * 2}"
        except ValueError:
            res = ""
        if soft:  # long side 2048, SeedVR2 mixed half with the plain enlarge
            try:
                w0, h0 = (int(x) for x in str(item.get("res", "")).split("×"))
            except ValueError:
                raise web.HTTPBadRequest(text="Не знаю размер изображения, увеличить до 2К не получится.")
            scale = max(1.0, 2048 / max(w0, h0))
            graph, stages = wf.upscale_image_graph(self.model_names, video, scale, seed, soften=0.5)
            return await self.queue(graph, stages, {
                "mode": "upscale", "sub": "До 2К, мягко", "prompt": item.get("prompt", "") or "Увеличение до 2К",
                "aspect": item.get("aspect", ""), "q": "2K", "len": 0.0, "res": f"{round(w0 * scale / 2) * 2}×{round(h0 * scale / 2) * 2}", "seed": seed, "src": item.get("id", ""), "src_file": src_file})
        def num(key, default):   # a slider value 0..1 from the window (a string when it comes with an uploaded file)
            try:
                return min(1.0, max(0.0, float(body.get(key))))
            except (TypeError, ValueError):
                return default
        if dlss:
            dp = body.get("dlss", {})
            if isinstance(dp, str):
                try:
                    dp = json.loads(dp)
                except ValueError:
                    dp = {}
            dp = dp if isinstance(dp, dict) else {}
            if pic:
                graph, stages = wf.dlss_image_graph(self.model_names, video, dp, await self.need_dlss_node(True))
            else:
                graph, stages = wf.dlss_graph(self.model_names, video, dp)
            return await self.queue(graph, stages, {
                "mode": "upscale", "sub": "DLSS 5 (" + str(dp.get("upscaling_mode", "")) + ")", "prompt": item.get("prompt", "") or "DLSS",
                "aspect": item.get("aspect", ""), "q": item.get("q", ""), "len": item.get("len", 0.0), "res": "", "seed": seed,
                "src": item.get("id", ""), "src_file": src_file, **({"studio_project": item["studio_project"]} if item.get("studio_project") else {})})
        if relay:
            graph, stages = wf.relay_graph(self.model_names, video, seed, detail=num("detail", 0.7))
        else:
            soften = round(1.0 - num("sharp", 1.0), 2)   # 0 = full sharpness of SeedVR2, more = mixed with the plain enlarge
            graph, stages = (wf.upscale_image_graph if pic else wf.upscale_graph)(self.model_names, video, scale, seed, soften=soften)
        return await self.queue(graph, stages, {
            "mode": "upscale", "sub": "Быстрое увеличение ×2 (RelayVSR)" if relay else f"Увеличение ×{body.get('scale', '1.5')}", "prompt": item.get("prompt", "") or "Увеличение",
            "aspect": item.get("aspect", ""), "q": item.get("q", ""), "len": item.get("len", 0.0), "res": res, "seed": seed,
                "src": item.get("id", ""), "src_file": src_file, **({"studio_project": item["studio_project"]} if item.get("studio_project") else {})})

    async def quant_runtime_target(self):
        """Resolve the engine actually selected by the user; never guess a different install."""
        if self.rh() or urllib.parse.urlparse(self.comfy).hostname not in ("127.0.0.1","localhost","::1"):
            return None
        managed=self.config.get("engine")=="managed"
        if managed:
            base=self.comfy_root()
            if not base:return None
            py=base/"python_embeded"/"python.exe";root=base/"ComfyUI"
            env=engine.local_env(base)
        else:
            py=await self.running_comfy_python()
            if not py:
                known=self.config.get("own_comfy_python")
                py=Path(known) if known and Path(known).is_file() else None
            if not py:
                known=self.config.get("own_comfy_dir")
                if known:
                    base=Path(known)
                    py=next((p for p in (base/"python_embeded"/"python.exe",base.parent/"python_embeded"/"python.exe") if p.is_file()),None)
            if not py:return None
            candidates=[py.parent.parent/"ComfyUI"]
            known=self.config.get("own_comfy_dir")
            if known:candidates.extend([Path(known),Path(known)/"ComfyUI"])
            root=next((p for p in candidates if (p/"requirements.txt").is_file() and (p/"comfy").is_dir()),None)
            if not root:return None
            env={k:v for k,v in os.environ.items() if k.upper() not in ("PYTHONHOME","PYTHONPATH")}
        if not py.is_file() or not (root/"requirements.txt").is_file():return None
        return root,py,env,managed

    async def quant_runtime_status(self, force=False):
        if getattr(self,"quant_repairing",False):
            return {"state":"checking","message":"Идёт исправление библиотек INT8.","packages":[],"specs":[],"repairable":False}
        try:
            # Do not launch a Python probe for every progress refresh. Force checks on generation and explicit recheck.
            cache=getattr(self,"_quant_runtime_cache",None)
            if cache and not force and time.monotonic()-cache[0]<10:
                return cache[1]
            target=await self.quant_runtime_target()
            if not target:return {"state":"unknown","message":"Не определена локальная копия ComfyUI для проверки INT8-библиотек.","packages":[],"specs":[],"repairable":False}
            root,py,env,managed=target
            out=await asyncio.to_thread(quant_runtime.check,root,py,env,engine.CREATE_NO_WINDOW)
            out["managed"]=managed
            self._quant_runtime_cache=(time.monotonic(),out)
            return out
        except Exception as exc:
            return {"state":"unknown","message":"Не удалось проверить INT8-библиотеки: "+str(exc),"packages":[],"specs":[],"repairable":False}

    async def require_quant_runtime(self):
        if getattr(self,"quant_repairing",False):
            raise web.HTTPServiceUnavailable(text="Подождите окончания исправления библиотек INT8.")
        status=await self.quant_runtime_status()
        if status["state"]=="incompatible":
            raise web.HTTPBadRequest(text=status["message"]+". Откройте «Настройки» → «Движок» → «Исправить библиотеки INT8». Веса моделей менять не нужно.")

    async def h_quant_runtime_status(self,req):
        return web.json_response(await self.quant_runtime_status(force=req.query.get("force")=="1"))

    async def h_quant_runtime_repair(self,req):
        body=await req.json()
        if getattr(self,"quant_repairing",False) or getattr(self,"comfy_updating",False) or self.installer or self.jobs or getattr(self,"ff_procs",{}) or await self.app_busy_quant():
            raise web.HTTPConflict(text="Дождитесь завершения генераций и установок.")
        target=await self.quant_runtime_target()
        status=await self.quant_runtime_status(force=True)
        if not target or not status.get("repairable") or status.get("state")!="incompatible":
            raise web.HTTPBadRequest(text="Исправление не требуется или точная версия не определена. Сначала проверьте библиотеки.")
        root,py,env,managed=target
        if str(root.resolve())!=status.get("root") or str(py.resolve())!=status.get("python") or body.get("root")!=status.get("root") or body.get("specs")!=status.get("specs") or body.get("confirmed") is not True:
            raise web.HTTPBadRequest(text="Папка или версии изменились. Проверьте снова и подтвердите исправление.")
        if not managed:
            try:
                code,_=await self.comfy_json("GET","/system_stats",timeout=aiohttp.ClientTimeout(total=3))
            except Exception:code=0
            if code==200:raise web.HTTPConflict(text="Сначала закройте свой ComfyUI (не Workspace), затем нажмите «Исправить библиотеки INT8» ещё раз.")
        if self.jobs or await self.comfy_busy():
            raise web.HTTPConflict(text="Сейчас идёт генерация. Дождитесь окончания.")
        self.quant_repairing=True;self.comfy_updating=True
        restart=managed and self.process is not None
        try:
            if restart:await asyncio.to_thread(self.process.stop)
            cmd=quant_runtime.repair_args(py,status["specs"])
            try:
                result=await asyncio.to_thread(subprocess.run,cmd,cwd=str(root),env=env,capture_output=True,timeout=600,creationflags=engine.CREATE_NO_WINDOW)
            except (OSError,subprocess.TimeoutExpired) as exc:
                self.note_error("Исправление INT8: "+str(exc))
                raise web.HTTPBadRequest(text="Установка библиотек не завершилась. Проверьте интернет и повторите проверку.")
            tail=(result.stdout+result.stderr).decode("utf-8","replace")[-600:]
            if result.returncode:
                self.note_error("Исправление INT8: "+tail)
                raise web.HTTPBadRequest(text="Не удалось установить указанные библиотеки. Проверьте интернет. "+tail)
            self._quant_runtime_cache=None
            checked=await asyncio.to_thread(quant_runtime.check,root,py,env,engine.CREATE_NO_WINDOW)
            checked["managed"]=managed
            self._quant_runtime_cache=(time.monotonic(),checked)
            if checked["state"]!="ready":
                raise web.HTTPBadRequest(text="Библиотеки установлены, но проверка не пройдена: "+checked["message"]+". Пришлите отчёт разработчику.")
            return web.json_response({"ok":True,"status":checked,"restart_external":not managed})
        finally:
            try:
                if restart:
                    self.start_managed()
                    await self.watch_start()
            finally:
                self.quant_repairing=False;self.comfy_updating=False

    async def app_busy_quant(self):
        return await self.comfy_busy() or bool(getattr(self,"ideogram_magic_busy",False))

    async def ideogram_models(self, magic=False, edit=False, compose=False):
        if RH_IMAGE.get() or self.rh():
            raise web.HTTPBadRequest(text="Ideogram 4.6 в этом разделе работает только в локальном ComfyUI, не на RunningHub.")
        await self.require_quant_runtime()
        await self.resolve_models()
        roles = (*ideogram.ROLES, ideogram.MAGIC_ROLE) if magic else ideogram.ROLES
        missing = []
        names = {}
        for role in roles:
            entry = catalog.VARIANTS[role][self.choice()[role]]
            name = self.model_names.get(role, "")
            basename = name.replace(chr(92), "/").rsplit("/", 1)[-1]
            # The Qwen/FLUX encoders are shared with two other existing workflows.
            # Use the exact file shipped for this workflow if the user picked a different model there.
            if role in ("qwen_clip", "flux_vae") and basename != entry["file"]:
                code, candidates = await self.comfy_json("GET", "/models/"+entry["category"])
                name = next((n for n in (candidates if code==200 and isinstance(candidates,list) else []) if n.replace(chr(92),"/").rsplit("/",1)[-1]==entry["file"]), "")
                basename = name.replace(chr(92),"/").rsplit("/",1)[-1]
            if not name or basename not in getattr(self,"visible",{}).get(entry["category"],set()):
                missing.append(entry["file"])
            names[role]=name
        if missing:
            raise web.HTTPBadRequest(text="ComfyUI не видит нужные файлы Ideogram: " + ", ".join(missing) + ". Проверьте «Файлы модели» в разделе генерации.")
        for node in (["Ideogram4Scheduler"] + (["ReferenceMultiLatent","ResizeImageMaskNode"] + (["EmptyFlux2LatentImage"] if compose else ["Ideogram46Snapback"]) if edit else ["EmptyFlux2LatentImage"]) + (["Ideogram46MagicPrompt"] if magic else [])):
            code, data = await self.comfy_json("GET","/object_info/"+node)
            if code!=200 or not isinstance(data,dict) or node not in data:
                raise web.HTTPBadRequest(text="В вашем ComfyUI нет узла "+node+". Обновите ComfyUI штатным способом.")
        return names

    async def ideogram_samplers(self):
        try:
            _, info = await self.comfy_json("GET", "/object_info/KSamplerSelect", timeout=aiohttp.ClientTimeout(total=10))
            spec=info["KSamplerSelect"]["input"]["required"]["sampler_name"]
            values=spec[0] if isinstance(spec[0],list) else spec[1].get("options",[])
            return ["euler", *[s for s in values if isinstance(s,str) and s!="euler" and "cfg_pp" not in s and "cfgpp" not in s]]
        except Exception:
            return ["euler"]

    async def h_ideogram_status(self, _req):
        if self.rh():
            return web.json_response({"online":False,"reason":"Ideogram 4.6 поддерживается только локально."})
        try:
            await self.resolve_models()
            roles = []
            for role in (*ideogram.ROLES,ideogram.MAGIC_ROLE):
                e=catalog.VARIANTS[role][self.choice()[role]]
                roles.append({"role":role,"file":e["file"],"category":e["category"],"gated":bool(e.get("gated")),
                              "have":e["file"] in getattr(self,"visible",{}).get(e["category"],set()),"optional":role==ideogram.MAGIC_ROLE})
            folder=await self.model_download_root()
            return web.json_response({"online":True,"files":roles,"samplers":await self.ideogram_samplers(),"model_folder":str(folder) if folder else "","managed":self.config.get("engine")=="managed","quant_runtime":await self.quant_runtime_status()})
        except Exception:
            return web.json_response({"online":False,"reason":"ComfyUI не отвечает."})

    def ideogram_composition(self, form, refs):
        kind=form.get("kind")
        if kind not in ("story","sheet"):raise ValueError("Неизвестная задача Ideogram.")
        if len(refs)>5:raise ValueError("Не более пяти референсов.")
        prompt=form.get("prompt","").strip()
        separate=kind=="story" and form.get("frames")=="1"
        aspect=storyboard_aspect(form) if kind=="story" else "11:5" if form.get("panels")=="6" else "16:9"
        w,h=ideogram.edit_size(form)
        if separate and w*h>8.1*1024*1024:raise ValueError("Для режима по кадрам максимум 8 МП на кадр.")
        if kind=="sheet":
            if not refs:raise ValueError("Загрузите фото персонажа.")
            panels={"6":6,"own":"own"}.get(form.get("panels"),4)
            if panels=="own" and not prompt:raise ValueError("Напишите, какой лист вы хотите.")
            text=wf.sheet_prompt(headless=form.get("headless","1")!="0",background=form.get("background","grey"),panels=panels,desc=prompt,refs=len(refs))
            prompts=[re.sub(r"<image(\d+)>",r"image \1",text)]
        elif not prompt:raise ValueError("Опишите историю по кадрам.")
        elif separate:
            parts=split_frames(prompt)
            if len(parts) not in wf.FRAME_COLS:raise ValueError(f"Нужно 2, 3, 4, 6, 8 или 9 кадров, указано {len(parts)}.")
            common="Create one cinematic shot, not a grid or contact sheet. Keep character identity, outfit, location and visual style consistent with the supplied references and requested story. " if refs else "Create one cinematic shot, not a grid or contact sheet. "
            prompts=[common+p for p in parts]
        else:
            prompts=["Create a single storyboard contact sheet on a "+aspect+" canvas, in reading order, distinct panels, consistent character identity, costume, location and visual style. Follow this story: "+prompt]
        return prompts,w,h,aspect,separate

    async def h_ideogram_caption(self, req):
        body=await req.json()
        try:
            count=int(body.get("frame_count") or 0)
            if count and count not in wf.FRAME_COLS:raise ValueError("Недопустимое число кадров.")
            captions=ideogram.composition_captions(body.get("caption"),bool(body.get("edit")),count)
            caption=json.dumps([json.loads(c) for c in captions],ensure_ascii=False) if count else captions[0]
        except (ValueError,TypeError) as exc: return web.json_response({"error":str(exc)},status=400)
        return web.json_response({"caption":caption})

    async def h_ideogram_magic(self, req):
        if self.jobs or getattr(self,"ideogram_magic_busy",False):
            return web.json_response({"error":"Дождитесь окончания текущей генерации или подготовки JSON."},status=409)
        self.ideogram_magic_busy=True
        try:
            multipart=req.content_type.startswith("multipart/")
            compose=False; separate=False
            if multipart:
                if self.rh():raise ValueError('Редактирование Ideogram доступно только локально.')
                body,image,_seed=await self.read_image_form(req)
                refs=([image] if image else [])+body.get("_extra",[])
                compose=body.get("kind") in ("story","sheet")
                if compose:prompts,w,h,_,separate=self.ideogram_composition(body,refs)
                else:
                    if not image:raise ValueError("Загрузите исходное изображение.")
                    w,h=ideogram.edit_size(body)
            else:
                body=await req.json();refs=[]
                w,h=ideogram.size(body.get("aspect","1:1"),body.get("mp",2),body.get("width"),body.get("height"))
            edit=bool(refs)
            prompt=str(body.get("prompt") or "").strip()
            if not compose and not prompt:raise ValueError("Напишите промпт.")
            names=await self.ideogram_models(magic=True,edit=edit,compose=compose)
            await self.stop_llm()
            if compose:graph=ideogram.composition_magic_graph(names,prompts,refs,w,h,body.get("ideo_small_refs")=="1")
            else:graph=ideogram.edit_magic_graph(names,prompt,refs,w,h,body.get("ideo_small_refs")=="1") if edit else ideogram.magic_graph(names,prompt,w,h)
            count=len(prompts) if compose else 1
            code,res=await self.comfy_json("POST","/prompt",json={"prompt":graph,"client_id":CLIENT_ID})
            if code!=200:return web.json_response({"error":comfy_error_text(res)},status=400)
            pid=res["prompt_id"]
            until=asyncio.get_running_loop().time()+900
            while asyncio.get_running_loop().time()<until:
                if req.transport is None or req.transport.is_closing():
                    return web.json_response({"error":"Запрос прерван."},status=499)
                await asyncio.sleep(1)
                _,history=await self.comfy_json("GET","/history/"+pid)
                record=(history or {}).get(pid)
                if not record:continue
                texts=[(((record.get("outputs") or {}).get(str(52+i)) or {}).get("text") or []) for i in range(count)]
                if all(texts):
                    validate=ideogram.validate_edit_caption if edit else ideogram.validate_caption
                    captions=[validate(t[0]) for t in texts]
                    return web.json_response({"caption":json.dumps([json.loads(c) for c in captions],ensure_ascii=False) if separate else captions[0]})
                if (record.get("status") or {}).get("status_str")=="error":
                    messages=(record.get("status") or {}).get("messages") or []
                    detail=next((m[1].get("exception_message","") for m in messages if m[0]=="execution_error" and isinstance(m[1],dict)),"")
                    raise RuntimeError(detail or "Magic Prompt не завершился.")
                if (record.get("status") or {}).get("completed"):
                    raise RuntimeError("Magic Prompt не вернул JSON.")
            raise RuntimeError("Magic Prompt не ответил за отведённое время.")
        except web.HTTPException as exc:
            return web.json_response({"error":exc.text},status=exc.status)
        except (ValueError,RuntimeError,aiohttp.ClientError,asyncio.TimeoutError) as exc:
            return web.json_response({"error":str(exc)},status=400)
        finally:
            self.ideogram_magic_busy=False

    async def h_generate_krea(self, req):
        form, image, seed = await self.read_image_form(req)
        prompt = form.get("prompt", "").strip()
        if not prompt:
            raise web.HTTPBadRequest(text="Напишите промпт")
        lab = {"label": form["batch_label"][:20]} if form.get("batch_label") else {}  # "3 из 8" for a series from a prompt list
        aspect = form.get("aspect", "16:9")
        if aspect not in wf.KREA_SIZES:
            raise web.HTTPBadRequest(text="Неизвестный формат")
        width, height = wf.KREA_SIZES[aspect]
        custom = round_size(form)
        if custom:
            width, height = custom
        engine = form.get("engine", "krea")
        refs = ([image] if image else []) + form["_extra"]
        ref_limit = {"h3img": 5, "moss": 4, "flux": 3, "qwen": 3}.get(engine, 0)
        if len(refs) > ref_limit:
            raise web.HTTPBadRequest(text=f"Допустимое количество фото для этой модели: {ref_limit}")
        conditioned = wf.image_ref_prompt(prompt, engine) if refs else prompt
        if engine == "ideogram":
            if getattr(self,"ideogram_magic_busy",False):
                raise web.HTTPConflict(text="Дождитесь подготовки JSON.")
            mode=form.get("ideo_mode","text")
            if mode not in ("text","magic","agent"):raise web.HTTPBadRequest(text="Неизвестный способ подготовки промпта.")
            caption=form.get("ideo_caption","").strip() if mode!="text" else ""
            try:
                w,h=ideogram.size(aspect,form.get("ideo_mp","2"),form.get("width"),form.get("height"))
                opts=ideogram.options(form, await self.ideogram_samplers() if form.get("ideo_sampler","euler")!="euler" else ("euler",))
                if caption:caption=ideogram.validate_caption(caption)
                if mode=="agent" and not caption:raise ValueError("Сначала сформируйте JSON с помощью Агента.")
                names=await self.ideogram_models(magic=mode=="magic" and not caption)
                graph,stages=ideogram.graph(names,prompt,w,h,seed,mode,caption,opts)
            except ValueError as exc:raise web.HTTPBadRequest(text=str(exc))
            return await self.queue(graph,stages,{"mode":"krea","model":"ideogram","engine":"ideogram","sub":"Изображение (Ideogram 4.6 Dev)","prompt":prompt,"aspect":aspect,"q":f"{w*h/1e6:.1f} МП","len":0.0,"res":f"{w}×{h}","seed":seed,**lab})
        if engine == "flux":
            await self.need_models("flux")
            if refs:
                graph, stages = wf.flux_edit_graph(self.model_names, conditioned, refs[0], 1.0, seed, refs[1:], (width, height))
            else:
                graph, stages = wf.flux_t2i_graph(self.model_names, prompt, width, height, seed)
            graph = self.with_loras(graph, "flux")
            return await self.queue(graph, stages, {
                "mode": "krea", "sub": "Изображение (FLUX.2)", "prompt": prompt, "aspect": aspect, "q": "1K",
                "len": 0.0, "res": f"{width}×{height}", "seed": seed, **lab})
        if engine == "h3img":   # MiniMax H3 Image: the size comes from the format and the area (megapixels), not from the 1 MP table
            await self.need_models("h3img")
            mp = wf.H3IMG_MP.get(form.get("mp", "4"), 4.0)
            width, height = round_size(form, high=8192, max_px=H3IMG_MAX_PX) or wf.h3img_size(aspect, mp)   # the own size is not cut to 2 MP here
            if refs:
                graph, stages = wf.h3img_edit_graph(self.model_names, conditioned, refs, mp, seed, (width, height), min(mp, 4.0))
            else:
                graph, stages = wf.h3img_t2i_graph(self.model_names, prompt, width, height, seed)
            graph = self.with_loras(graph, "h3img")
            return await self.queue(graph, stages, {
                "mode": "krea", "engine": "h3img", "sub": "Изображение (MiniMax H3 Image)", "prompt": prompt, "aspect": aspect, "q": f"{mp:g} МП",
                "len": 0.0, "res": f"{width}×{height}", "seed": seed, **lab})
        if engine == "moss":   # MOSS-Image: all the settings of its workflow come from the page
            await self.need_models("moss")
            try:
                o = mossimg.options(form, "edit" if refs else "t2i")
            except ValueError as e:
                raise web.HTTPBadRequest(text=str(e))
            mp = mossimg.MP.get(form.get("moss_mp", "1"), 1.0)
            width, height = round_size(form, step=16, high=4096, max_px=4_200_000) or mossimg.size(aspect, mp)
            if refs:
                graph, stages = mossimg.edit_graph(self.model_names, conditioned, refs[0], seed, o, (width, height), refs[1:])
            else:
                graph, stages = mossimg.t2i_graph(self.model_names, prompt, width, height, seed, o)
            graph = self.with_loras(graph, "moss")
            return await self.queue(graph, stages, {
                "mode": "krea", "model": "moss", "sub": "Изображение (MOSS-Image)", "prompt": prompt, "aspect": aspect, "q": f"{mp:g} МП",
                "len": 0.0, "res": f"{width}×{height}", "seed": seed, **lab})
        if engine == "qwen":
            await self.need_models("qwen")
            negative = form.get("negative", "").strip()[:600]
            if refs:
                graph, stages = wf.qwen_edit_graph(self.model_names, conditioned, refs[0], 1.0, seed, (width, height), refs[1:])
                graph["7"]["inputs"]["negative_prompt"] = negative
            else:
                graph, stages = wf.qwen_t2i_graph(self.model_names, prompt, negative, width, height, seed)
            graph = self.with_loras(graph, "qwen")
            return await self.queue(graph, stages, {
                "mode": "krea", "sub": "Изображение (Qwen 2.1)", "prompt": prompt, "aspect": aspect, "q": "1K",
                "len": 0.0, "res": f"{width}×{height}", "seed": seed, **lab})
        if form.get("style") == "real":
            await self.need_models("kreareal")
            scale = wf.KREA_REAL_SCALES.get(form.get("scale", "2k"), 1.5)
            graph, stages = wf.krea_real_graph(self.model_names, prompt, width, height, seed, scale)
            graph = self.tuned(graph, "krea")
            return await self.queue(graph, stages, {
                "mode": "krea", "sub": "Изображение: реализм", "prompt": prompt, "aspect": aspect, "q": "4K" if scale > 2 else "2K",
                "len": 0.0, "res": f"{int(width * scale)}×{int(height * scale)}", "seed": seed, **lab})
        await self.need_models("krea")
        graph, stages = wf.krea_graph(self.model_names, prompt, width, height, seed)
        graph = self.with_loras(graph, "krea")
        return await self.queue(graph, stages, {
            "mode": "krea", "sub": "Изображение по тексту", "prompt": prompt, "aspect": aspect, "q": "1K",
            "len": 0.0, "res": f"{width}×{height}", "seed": seed, **lab})

    async def h_generate_qwen(self, req):
        form, image, seed = await self.read_image_form(req)
        if form.get("engine")=="ideogram":
            kind=form.get("kind","edit")
            if kind in ("story","sheet"):
                if getattr(self,"ideogram_magic_busy",False):raise web.HTTPConflict(text="Дождитесь подготовки JSON.")
                refs=([image] if image else [])+form.get("_extra",[])
                mode=form.get("ideo_mode","text")
                if mode not in ("text","magic","agent"):raise web.HTTPBadRequest(text="Неизвестный режим промпта.")
                caption=form.get("ideo_caption","").strip() if mode!="text" else ""
                try:
                    prompts,w,h,aspect,separate=self.ideogram_composition(form,refs)
                    opts=ideogram.options(form,await self.ideogram_samplers() if form.get("ideo_sampler","euler")!="euler" else ("euler",))
                    opts["small_refs"]=form.get("ideo_small_refs","0")=="1"
                    captions=ideogram.composition_captions(caption,bool(refs),len(prompts) if separate else 0) if caption else []
                    if mode=="agent" and not captions:raise ValueError("Сначала сформируйте JSON.")
                    names=await self.ideogram_models(magic=mode=="magic" and not captions,edit=bool(refs),compose=True)
                    graph,stages,titles,decoded=ideogram.composition_graph(names,prompts,refs,w,h,seed,mode,captions,opts,separate)
                    if separate:wf._glue(graph,stages,titles,decoded,form.get("line","white"))
                except ValueError as e:raise web.HTTPBadRequest(text=str(e))
                sub="Лист персонажа" if kind=="sheet" else "Раскадровка по кадрам" if separate else "Раскадровка по изображениям"
                return await self.queue(graph,stages,{"mode":"qwen","model":"ideogram","engine":"ideogram","kind":kind,"sub":sub,
                    "prompt":form.get("prompt","").strip(),"aspect":aspect,"q":f"{w*h/1e6:.2f} МП","len":0.,"res":"" if separate else f"{w}×{h}","seed":seed},titles=titles or None)
            if kind!="edit":raise web.HTTPBadRequest(text="Этот режим Ideogram не поддерживается.")
            if getattr(self,"ideogram_magic_busy",False):raise web.HTTPConflict(text="Дождитесь подготовки JSON.")
            prompt=form.get("prompt","").strip()
            if not image or not prompt:raise web.HTTPBadRequest(text="Загрузите исходное изображение и опишите изменение.")
            if RH_IMAGE.get() or self.rh():raise web.HTTPBadRequest(text="Ideogram доступен только локально.")
            mode=form.get("ideo_mode","text")
            if mode not in ("text","magic","agent"):raise web.HTTPBadRequest(text="Неизвестный режим промпта.")
            caption=form.get("ideo_caption","").strip() if mode!="text" else ""
            try:
                w,h=ideogram.edit_size(form)
                opts=ideogram.edit_options(form,await self.ideogram_samplers() if form.get("ideo_sampler","euler")!="euler" else ("euler",))
                names=await self.ideogram_models(magic=mode=="magic" and not caption,edit=True)
                graph,stages=ideogram.edit_graph(names,prompt,[image,*form["_extra"]],w,h,seed,mode,caption,opts,form.get("_mask"))
            except ValueError as e:raise web.HTTPBadRequest(text=str(e))
            return await self.queue(graph,stages,{"mode":"qwen","model":"ideogram","engine":"ideogram","sub":"Правка изображения (Ideogram 4.6 Dev)","prompt":prompt,"aspect":"","q":f"{w*h/1e6:.2f} МП","len":0.,"res":f"{w}×{h}","seed":seed})
        flux = form.get("engine") == "flux"
        h3 = form.get("engine") == "h3img" and form.get("kind", "edit") in ("edit", "story", "sheet")   # MiniMax H3 Image: edit / storyboard / character sheet, up to 5 reference pictures
        moss = form.get("engine") == "moss" and form.get("kind", "edit") in ("edit", "sheet", "story")   # MOSS-Image: edit by text, one picture
        await self.need_models("moss" if moss else "h3img" if h3 else "flux" if flux else "qwen")
        moss_refs = (form.get("_extra") or [])[:3] if moss else ()
        if form.get("kind", "edit") in ("edit", "story", "sheet"):
            engine = "moss" if moss else "h3img" if h3 else "flux" if flux else "qwen"
            form["prompt"] = wf.image_ref_prompt(form.get("prompt", ""), engine)
        if moss and form.get("kind", "edit") == "edit":
            prompt = form.get("prompt", "").strip()
            if not image:
                raise web.HTTPBadRequest(text="Загрузите изображение")
            if not prompt:
                raise web.HTTPBadRequest(text="Напишите, что изменить на изображении")
            try:
                o = mossimg.options(form, "edit")
            except ValueError as e:
                raise web.HTTPBadRequest(text=str(e))
            aspect = form.get("aspect", "")
            if aspect and aspect not in wf.KREA_SIZES:
                raise web.HTTPBadRequest(text="Неизвестный формат кадра")
            size = mossimg.size(aspect, o["mp"]) if aspect else None
            graph, stages = mossimg.edit_graph(self.model_names, prompt, image, seed, o, size=size, extras=moss_refs)
            graph = self.with_loras(graph, "moss")
            return await self.queue(graph, stages, {
                "mode": "qwen", "model": "moss", "sub": "Правка изображения (MOSS-Image)", "prompt": prompt, "aspect": aspect,
                "q": f"{o['mp']:g} МП", "len": 0.0, "res": "%d×%d" % size if size else "", "seed": seed})
        if form.get("kind") == "bg":   # one click: the background becomes plain white, the subject stays untouched
            if not image:
                raise web.HTTPBadRequest(text="Загрузите изображение")
            mp = wf.QWEN_MP.get(form.get("size", "1"), 1.0)
            graph, stages = wf.qwen_edit_graph(self.model_names, wf.BG_REMOVE_PROMPT, image, mp, seed)
            graph = self.tuned(graph, "qwen")
            return await self.queue(graph, stages, {
                "mode": "qwen", "sub": "Убрать фон", "prompt": "", "aspect": "",
                "q": "", "len": 0.0, "res": "", "seed": seed})
        if form.get("kind") == "outpaint":   # extend the picture: client builds the larger canvas and the offset
            if not image or not form.get("_orig"):
                raise web.HTTPBadRequest(text="Загрузите изображение")
            try:
                w, h, x, y = (max(0, int(form.get(k, "0"))) for k in ("width", "height", "x", "y"))
            except ValueError:
                raise web.HTTPBadRequest(text="Неверный размер холста")
            if not (320 <= w <= 4096 and 320 <= h <= 4096):
                raise web.HTTPBadRequest(text="Слишком большой или маленький холст")
            user_text = form.get("prompt", "").strip()
            prompt = wf.OUTPAINT_PROMPT + (f" Scene: {user_text}" if user_text else "")
            lora = None
            try:
                _, loras = (200, []) if RH_IMAGE.get() else await self.comfy_json("GET", "/models/loras", timeout=aiohttp.ClientTimeout(total=15))
                lora = next((f for f in (loras or []) if f.lower().endswith("qwen-image-2.1-outpaint-v2.safetensors")), None)
            except Exception:
                pass
            try:
                ow, oh = int(form.get("ow", "0")), int(form.get("oh", "0"))
            except ValueError:
                ow = oh = 0
            graph, stages = wf.qwen_outpaint_graph(self.model_names, prompt, image, form["_orig"], x, y, (w, h), seed, lora,
                                                   (ow, oh) if ow > 0 and oh > 0 else None)
            graph = self.tuned(graph, "qwen")
            return await self.queue(graph, stages, {
                "mode": "qwen", "sub": "Расширение изображения", "prompt": prompt, "aspect": "",
                "q": "", "len": 0.0, "res": f"{w}×{h}", "seed": seed})
        if form.get("kind") == "story" and form.get("frames") == "1":
            # storyboard frame by frame (FLUX.2 klein): every frame is its own picture, the sheet is glued from them
            use_qwen = form.get("engine") == "qwen"
            await self.need_models("moss" if moss else "h3img" if h3 else "qwen" if use_qwen else "flux")
            frames = split_frames(form.get("prompt", ""))
            if len(frames) not in wf.FRAME_COLS:
                raise web.HTTPBadRequest(text=f"Нужно 2, 3, 4, 6, 8 или 9 кадров, а в описании их {len(frames)}. Напишите каждый кадр с новой строки: «1: ...», «2: ...».")
            refs = [x for x in ([image] if image else []) + list(form.get("_extra") or [])]
            try:aspect=storyboard_aspect(form)
            except ValueError as exc:raise web.HTTPBadRequest(text=str(exc)) from exc
            if moss:
                try:
                    options = mossimg.story_options(form, bool(refs))
                except ValueError as exc:
                    raise web.HTTPBadRequest(text=str(exc)) from exc
                size = mossimg.size(aspect, options["mp"])
                graph, stages, titles = mossimg.frames_graph(self.model_names, frames, refs[0] if refs else None, seed, options, size, form.get("line", "white"), extras=refs[1:4])
                return await self.queue(self.with_loras(graph, "moss"), stages, {
                    "mode": "qwen", "model": "moss", "sub": "Раскадровка по кадрам",
                    "prompt": form.get("prompt", "").strip(), "aspect": aspect,
                    "q": "", "len": 0.0, "res": "", "seed": seed}, titles=titles)
            build = wf.h3img_frames_graph if h3 else wf.qwen_frames_graph if use_qwen else wf.flux_frames_graph
            size=storyboard_size(form,"h3img" if h3 else "qwen" if use_qwen else "flux",True)
            graph, stages, titles = build(self.model_names, refs, frames, seed, size=size,
                                          line=form.get("line", "white"))
            graph = self.tuned(graph, "h3img" if h3 else "qwen" if use_qwen else "flux")
            return await self.queue(graph, stages, {
                "mode": "qwen", "sub": "Раскадровка по кадрам", "prompt": form.get("prompt", "").strip(), "aspect": aspect,
                "q": "", "len": 0.0, "res": "", "seed": seed}, titles=titles)
        if not image and form.get("kind") != "story":
            raise web.HTTPBadRequest(text="Загрузите изображение")
        if form.get("kind") == "story":
            prompt = form.get("prompt", "").strip()
            if not prompt:
                raise web.HTTPBadRequest(text="Опишите историю по кадрам")
            refs = ([image] if image else []) + list(form.get("_extra") or [])
            try:aspect=storyboard_aspect(form);sz=storyboard_size(form,"h3img" if h3 else "qwen" if not flux else "flux",False)
            except ValueError as exc:raise web.HTTPBadRequest(text=str(exc)) from exc
            if moss:
                try:
                    options = mossimg.story_options(form, bool(refs))
                except ValueError as exc:
                    raise web.HTTPBadRequest(text=str(exc)) from exc
                sz = mossimg.size(aspect, options["mp"])
                if refs:
                    graph, stages = mossimg.edit_graph(self.model_names, prompt, refs[0], seed, options, size=sz, extras=refs[1:4])
                else:
                    graph, stages = mossimg.t2i_graph(self.model_names, prompt, *sz, seed, options)
                return await self.queue(self.with_loras(graph, "moss"), stages, {
                    "mode": "qwen", "model": "moss", "sub": "Раскадровка по изображениям",
                    "prompt": prompt, "aspect": aspect, "q": "", "len": 0.0,
                    "res": "%d×%d" % sz, "seed": seed})
            if h3:
                graph, stages = wf.h3img_story_graph(self.model_names, refs, prompt, seed, sz)
            elif not refs:
                if flux:
                    graph, stages = wf.flux_t2i_graph(self.model_names, prompt, *sz, seed)
                else:
                    graph, stages = wf.qwen_t2i_graph(self.model_names, prompt, "", *sz, seed)
            elif flux:
                graph, stages = wf.flux_story_graph(self.model_names, refs, prompt, seed, sz)
            else:
                graph, stages = wf.qwen_story_graph(self.model_names, refs, prompt, seed, sz)
            graph = self.tuned(graph, "h3img" if h3 else "flux" if flux else "qwen")
            return await self.queue(graph, stages, {
                "mode": "qwen", "sub": "Раскадровка по изображениям", "prompt": prompt, "aspect": aspect,
                "q": "", "len": 0.0, "res": "%d×%d" % sz, "seed": seed})
        if h3 and form.get("kind", "edit") == "edit":
            prompt = form.get("prompt", "").strip()
            if not prompt:
                raise web.HTTPBadRequest(text="Напишите, что сделать с изображениями")
            mp = wf.H3IMG_MP.get(form.get("size", "4"), 4.0)
            size = round_size(form, high=8192, max_px=H3IMG_MAX_PX) or (wf.h3img_size(form["aspect"], mp) if form.get("aspect") else None)
            refs = [image] + list(form.get("_extra") or [])
            graph, stages = wf.h3img_edit_graph(self.model_names, prompt, refs, mp, seed, size, min(mp, 4.0))
            graph = self.with_loras(graph, "h3img")
            return await self.queue(graph, stages, {
                "mode": "qwen", "sub": f"Правка (MiniMax H3 Image, картинок: {len(refs)})", "prompt": prompt, "aspect": form.get("aspect", ""),
                "q": f"{mp:g} МП", "len": 0.0, "res": "%d×%d" % size if size else "", "seed": seed})
        if flux and form.get("kind") != "sheet":
            prompt = form.get("prompt", "").strip()
            if not prompt:
                raise web.HTTPBadRequest(text="Напишите, что изменить на изображении")
            mp = wf.QWEN_MP.get(form.get("size", "1"), 1.0)
            graph, stages = wf.flux_edit_graph(self.model_names, prompt, image, mp, seed, form.get("_extra") or (), round_size(form))
            graph = self.with_loras(graph, "flux")
            return await self.queue(graph, stages, {
                "mode": "qwen", "sub": "Правка изображения (FLUX.2)", "prompt": prompt, "aspect": "",
                "q": "", "len": 0.0, "res": "", "seed": seed})
        if form.get("kind") == "sheet":
            panels = {"6": 6, "own": "own"}.get(form.get("panels"), 4)
            if panels == "own" and not form.get("prompt", "").strip():
                raise web.HTTPBadRequest(text="Напишите, какой лист вы хотите")
            if not image:
                raise web.HTTPBadRequest(text="Загрузите фото персонажа")
            if flux or moss:
                sheet_model = "moss" if moss else "flux"
                extras = moss_refs if moss else (form.get("_extra") or ())
                prompt = wf.sheet_prompt(
                    headless=form.get("headless", "1") != "0", background=form.get("background", "grey"),
                    marks=form.get("marks", "")[:300], panels=panels, desc=form.get("prompt", "")[:1500],
                    refs=1 + len(extras))
                aspect = "11:5" if panels == 6 else "16:9"
                if moss:
                    for index in range(1, 5):
                        prompt = prompt.replace(f"<image{index}>", f"image {index}")
                    try:
                        options = mossimg.options(form, "edit")
                    except ValueError as exc:
                        raise web.HTTPBadRequest(text=str(exc)) from exc
                    size = mossimg.size(aspect, options["mp"])
                    graph, stages = mossimg.edit_graph(self.model_names, prompt, image, seed, options, size=size, extras=extras)
                else:
                    for index in range(1, 4):
                        prompt = prompt.replace(f"<image{index}>", f"image {index}")
                    size = wf.SHEET6_SIZE if panels == 6 else wf.SHEET_SIZE
                    graph, stages = wf.flux_edit_graph(self.model_names, prompt, image, 1.0, seed, extras)
                    graph["13"]["inputs"].update(width=size[0], height=size[1])
                    graph["14"]["inputs"].update(width=size[0], height=size[1])
                graph = self.with_loras(graph, sheet_model)
                return await self.queue(graph, stages, {
                    "mode": "qwen", "model": sheet_model, "sub": "Лист персонажа", "prompt": prompt,
                    "aspect": aspect, "q": "", "len": 0.0, "res": "%d×%d" % size, "seed": seed})
            sheet_mp = wf.H3IMG_MP.get(form.get("size", "16"), 16.0)
            kw = {"mp": sheet_mp} if h3 else {}
            kw["extras"] = form.get("_extra") or ()   # more photos of the same character
            graph, stages, prompt = (wf.h3img_sheet_graph if h3 else wf.qwen_sheet_graph)(
                self.model_names, image, seed, headless=form.get("headless", "1") != "0",
                background=form.get("background", "grey"), marks=form.get("marks", "")[:300], panels=panels, desc=form.get("prompt", "")[:1500], **kw)
            graph = self.tuned(graph, "h3img" if h3 else "qwen")
            sub, res = "Лист персонажа", "%d×%d" % (wf.h3img_size("11:5" if panels == 6 else "16:9", sheet_mp) if h3 else (wf.SHEET6_SIZE if panels == 6 else wf.SHEET_SIZE))
            prompt = "Лист персонажа" + (" (6 панелей)" if panels == 6 else " (свой)" if panels == "own" else "") + (": " + (form.get("prompt", "").strip() or form.get("marks", "").strip())[:80] if (form.get("prompt", "").strip() or form.get("marks", "").strip()) else "")
        else:
            prompt = form.get("prompt", "").strip()
            if not prompt:
                raise web.HTTPBadRequest(text="Напишите, что изменить на изображении")
            mp = wf.QWEN_MP.get(form.get("size", "1"), 1.0)
            size = round_size(form) or wf.qwen_edit_size(form.get("aspect", ""), mp)
            graph, stages = wf.qwen_edit_graph(self.model_names, prompt, image, mp, seed, size, form.get("_extra") or ())
            graph = self.with_loras(graph, "qwen")
            sub, res = "Правка изображения", ("%d×%d" % size if size else "")
        return await self.queue(graph, stages, {
            "mode": "qwen", "sub": sub, "prompt": prompt, "aspect": form.get("aspect", "") if form.get("kind") != "sheet" else "",
            "q": "", "len": 0.0, "res": res, "seed": seed})

    async def finish_inpaint_blend(self, job, outputs):
        from inpaint_blend import blend

        pid = job["prompt_id"]
        meta = dict(job["meta"])
        edit = meta.pop("_inpaint_blend")

        async def read_image(file):
            params = {key: file[key] for key in ("filename", "subfolder", "type") if key in file}
            async with self.session.get(self.comfy + "/view", params=params) as response:
                response.raise_for_status()
                return await response.read()

        def input_file(name):
            directory, _, filename = name.rpartition("/")
            return {"filename": filename, "subfolder": directory, "type": "input"}

        try:
            patch = outputs["11"]["images"][0]
            original, generated, mask = await asyncio.gather(
                read_image(input_file(edit["image"])), read_image(patch), read_image(input_file(edit["mask"])))
            encoded = await asyncio.to_thread(blend, original, generated, mask, edit["x"], edit["y"],
                                              sprite_background=edit.get("sprite_background"))
            folder = self.results_dir()
            if project := meta.get("studio_project"):
                folder = self.project_results_path(project["id"]) or (folder / "Проекты" / project["folder"])
            folder.mkdir(parents=True, exist_ok=True)
            iid = uuid.uuid4().hex[:12]
            path = folder / f"Инпейнт_{iid}.png"
            path.write_bytes(encoded)
            item = dict(meta, id=iid, prompt_id=pid, date=datetime.now().isoformat(timespec="seconds"),
                        kind="image", ext="png", fav=False,
                        file={"type": "local", "path": str(path), "filename": path.name})
            self.library.add(item)
            public = self.public(item)
            await self.broadcast({"type": "done", "prompt_id": pid, "item": public, "items": [public]})
        except Exception as error:
            self.note_error(f"Инпейнт: не удалось согласовать цвет дорисовки: {error}")
            await self.broadcast({"type": "error", "prompt_id": pid, "message": "Не удалось обработать дорисовку Инпейнта."})

    async def h_generate_inpaint(self, req):
        form, image, seed = await self.read_image_form(req)
        await self.need_models("qwen")
        if not image:
            raise web.HTTPBadRequest(text="Загрузите изображение")
        if not form.get("_mask") or not form.get("_crop"):
            raise web.HTTPBadRequest(text="Закрасьте кисточкой место, которое нужно переделать")
        prompt = form.get("prompt", "").strip()
        if not prompt:
            raise web.HTTPBadRequest(text="Напишите, что должно быть в закрашенном месте")
        try:
            x, y = int(form.get("x", "0")), int(form.get("y", "0"))
        except ValueError:
            x, y = 0, 0
        mp = wf.QWEN_MP.get(form.get("size", "1"), 1.0)
        try:
            cw, ch = int(form.get("cw", "0")), int(form.get("ch", "0"))
        except ValueError:
            cw = ch = 0
        fill = form.get("fill_color") or ("#000000" if form.get("black_fill") == "1" else "")
        if fill and not re.fullmatch(r"#[0-9a-fA-F]{6}", fill):
            raise web.HTTPBadRequest(text="Укажите цвет заливки в формате #RRGGBB.")
        size = (cw, ch) if cw > 0 and ch > 0 else None
        try:
            mask_width, mask_height = int(form.get("mw", "0")), int(form.get("mh", "0"))
        except ValueError:
            mask_width, mask_height = 0, 0
        sprite = form.get("sprite_edges") == "1"
        if sprite and (not fill or not size or self.rh() or RH_IMAGE.get()):
            raise web.HTTPBadRequest(text="Для режима «Чёткий контур, мягкий стык» нужен выбранный цвет фона и локальный ComfyUI.")
        crisp = form.get("crisp_edge") == "1" and not sprite
        max_feather = 0 if crisp or sprite else 16 if fill else 3
        feather = min(max_feather, min(mask_width, mask_height) // 24) if mask_width > 0 and mask_height > 0 else max_feather
        graph, stages = wf.qwen_inpaint_graph(self.model_names, prompt, image, form["_crop"], form["_mask"], x, y, mp, seed,
                                             size, fill_color=int(fill[1:], 16) if fill and not sprite else None, feather=feather, crisp=crisp)
        graph = self.tuned(graph, "qwen")
        meta = {
            "mode": "qwen", "sub": "Инпейнт", "prompt": prompt, "aspect": "",
            "q": "", "len": 0.0, "res": "", "seed": seed}
        if sprite or (not crisp and not fill and size and not self.rh() and not RH_IMAGE.get()):
            graph["11"] = {"class_type": "PreviewImage", "inputs": {"images": ["23", 0]}}
            meta["_inpaint_blend"] = {"image": image, "mask": form["_mask"], "x": x, "y": y}
            if sprite:
                meta["_inpaint_blend"]["sprite_background"] = [int(fill[i:i + 2], 16) for i in (1, 3, 5)]
        return await self.queue(graph, stages, meta)

    async def h_generate_video(self, req):
        await self.need_models("video")
        form, images, prompt, aspect, quality, seed = await self.read_form(req, ("first", "last"))
        seconds = min(MAX_SECONDS, max(3.0, float(form.get("duration", 5))))
        width, height = wf.resolution(aspect, quality, form)
        first, last = images.get("first"), images.get("last") if images.get("first") else None
        loop = bool(first) and form.get("loop") == "1"
        if loop:  # seamless loop (live wallpaper): the video ends on the same picture it starts with
            last = first

        fast = None
        if form.get("accel") == "sla":
            miss = {mm["role"] for mm in self.missing}
            if not self.video_model_override("sla_lora") and ("sla_lora" in miss or "sla_lora" not in self.model_names):
                raise web.HTTPBadRequest(text="Для быстрого режима нужен файл Turbo-SLA (около 2 ГБ). Нажмите «Скачать» под переключателем «Режим генерации» "
                                              "или выберите «Нормальное качество».")
            fast = self.model_names["sla_lora"]
        graph, stages = wf.video_graph(self.model_names, prompt, width, height, seconds, seed, first, last, self.custom_loras("video"), fast)
        sub = "Зацикленное видео" if loop else "Кадр → кадр" if last else "Изображение → видео" if first else "Текст → видео"
        if fast:
            sub += " · быстрый черновик"
        return await self.queue(graph, stages, {
            "mode": "video", "sub": sub, "prompt": prompt, "aspect": aspect, "q": quality,
            "len": seconds, "res": f"{width}×{height}", "seed": seed})

    async def h_generate_lipsync(self, req):
        await self.need_models("lipsync")
        ref_fields = tuple(f"ref{i}" for i in range(9))
        form, files, prompt, aspect, quality, seed = await self.read_form(req, ref_fields + ("audio", "rvid0", "rvid1", "rvid2"))
        rvids = [files[f"rvid{i}"] for i in range(3) if f"rvid{i}" in files]   # RefMod videos of the cards
        if "audio" not in files:
            raise web.HTTPBadRequest(text="Загрузите аудио")
        refs = [files[f] for f in ref_fields if f in files]
        if not refs and not rvids:
            raise web.HTTPBadRequest(text="Добавьте хотя бы один референс — лицо персонажа")
        seconds = float(form.get("audio_len", 0))
        if not 1 <= seconds <= 15:
            raise web.HTTPBadRequest(text="Фрагмент аудио должен быть от 1 до 15 секунд")

        ref_size = form.get("ref_size") if form.get("ref_size") in ("match", "max") else "max"
        scale = wf.lipsync_scale(quality)
        out_w, out_h = wf.resolution(aspect, quality, form)
        width, height = wf.r32(out_w / scale), wf.r32(out_h / scale)
        extra = self.optional_loras(form, (("realism", "realism_lora"),)) + self.custom_loras("lipsync")
        graph, stages = wf.lipsync_graph(self.model_names, wf.lipsync_prompt(prompt, len(refs)), width, height,
                                         seconds, seed, files["audio"], refs, scale, ref_size, extra, rvids,
                                         output_size=(out_w, out_h))
        speed = "максимум" if ref_size == "max" else "быстро"
        return await self.queue(graph, stages, {
            "mode": "lipsync", "sub": f"{len(refs)} реф. ({speed}) · аудио {seconds:.1f} с", "prompt": prompt,
            "aspect": aspect, "q": quality, "len": seconds, "res": f"{out_w}×{out_h}", "seed": seed,
            "ref_size": ref_size})

    async def read_ref_form(self, req, max_images, rh=None):
        fields = tuple(f"img{i}" for i in range(max_images)) + tuple(f"vid{i}" for i in range(3)) + \
            tuple(f"rvid{i}" for i in range(3)) + tuple(f"aud{i}" for i in range(3))
        form, files, prompt, aspect, quality, seed = await self.read_form(req, fields, rh=rh)
        pick = lambda p, n: [files[f"{p}{i}"] for i in range(n) if f"{p}{i}" in files]
        images, videos, audios = pick("img", max_images), pick("vid", 3), pick("aud", 3)
        form["_nown"] = str(len(videos))   # the user's own reference videos come first: only they are described as "motion, camera and setting"
        videos = (videos + pick("rvid", 3))[:3]   # then the RefMod videos of the Reference Mode cards (the heroes)
        if not images and not videos:
            raise web.HTTPBadRequest(text="Добавьте хотя бы одно референс-изображение")
        if len(images) + len(videos) + len(audios) > 12:
            raise web.HTTPBadRequest(text="Всего не больше 12 референсов (изображения + видео + аудио)")
        seconds = min(MAX_SECONDS, max(3.0, float(form.get("duration", 6))))
        return form, prompt, aspect, quality, seed, images, videos, audios, seconds

    def custom_loras(self, mode=None):
        """(file, strength) for the LoRAs the user added by hand on the Models screen (not used with the cloud).
        A LoRA can be switched off in single modes (right in the mode, in the «Модель» row): its `skip` lists those modes."""
        if self.rh() or RH_IMAGE.get() or self.locked():   # «Я новичок»: only the LoRAs of the ready workflows
            return []
        return [(x["file"], float(x["strength"])) for x in self.unique_loras() if self.lora_here(x, mode)]

    @staticmethod
    def lora_here(x, mode):
        """Is an own LoRA on in this mode. A LoRA added from a mode block has `use` (the modes it works in: a new one works NOWHERE else);
        the older ones (added on the Models screen) keep their rule: on everywhere except the modes of `skip`."""
        if x.get("paused"):
            return False
        if "use" in x:
            return mode in (x.get("use") or [])
        return bool(x.get("on", True)) and mode not in (x.get("skip") or [])

    def with_loras(self, graph, mode):
        """A picture graph with the user's own LoRAs of this mode (krea / flux / qwen / h3img) and the user's own picture settings."""
        return self.tuned(wf.add_loras(graph, self.custom_loras(mode)), mode)

    def tuned(self, graph, mode):
        """The user's own CFG, steps, sampler... of a picture model; nothing set = the recommended values of the graph."""
        t = (self.config.get("image_tune") or {}).get(mode) or {}
        t = {k: v for k, v in t.items() if k in IMAGE_TUNE_KEYS and v not in (None, "")}
        if mode not in ("krea", "qwen"):
            t.pop("shift", None)
        if t and not ((self.rh() and not RH_IMAGE.get()) or self.locked()):
            wf.tune_sampling(graph, **t)
        return graph

    async def sampler_lists(self):
        """The samplers and schedulers this ComfyUI has."""
        try:
            _, info = await self.comfy_json("GET", "/object_info/KSampler", timeout=aiohttp.ClientTimeout(total=20))
            req = info["KSampler"]["input"]["required"]
            out = []
            for key in ("sampler_name", "scheduler"):
                spec = req[key]
                out.append(list(spec[0]) if isinstance(spec[0], list) else list((spec[1] or {}).get("options") or []))
            self._samplers = tuple(out)
        except Exception:
            pass
        return getattr(self, "_samplers", ([], []))

    async def h_image_tune(self, req):
        """The picture settings of a model, set in the «Модели и LoRA» block; empty = the recommended value."""
        body = await req.json()
        mode = body.get("mode")
        if mode not in ("krea", "flux", "qwen", "h3img"):
            raise web.HTTPBadRequest(text="Неизвестная модель")
        def num(key, lo, hi, cast):
            v = body.get(key)
            if v in (None, ""):
                return None
            try:
                return max(lo, min(hi, cast(float(v))))
            except (TypeError, ValueError):
                return None
        tune = dict(self.config.get("image_tune") or {})
        names = {k: str(body.get(k) or "").strip() for k in ("sampler", "scheduler")}
        for v in names.values():
            if v and not re.fullmatch(r"[A-Za-z0-9_+\-.]{1,60}", v):
                raise web.HTTPBadRequest(text="Неизвестный сэмплер или планировщик")
        new = {"cfg": num("cfg", 0.0, 20.0, float), "steps": num("steps", 1, 80, int), "sampler": names["sampler"] or None,
               "scheduler": names["scheduler"] or None, "shift": num("shift", 0.0, 20.0, float), "refine": num("refine", 0.05, 0.95, float)}
        tune[mode] = {k: v for k, v in new.items() if v is not None}
        if not tune[mode]:
            tune.pop(mode)
        self.config.update(image_tune=tune)
        return web.json_response({"ok": True, "tune": tune.get(mode) or {}})

    async def h_lora_strength(self, req):
        """The strength of a LoRA the program puts in itself (speed-up, realism...): set by the user, empty = as the program has it."""
        body = await req.json()
        key = str(body.get("file") or "").replace("/", "\\").split("\\")[-1].lower()
        if not key:
            raise web.HTTPBadRequest(text="Не указана LoRA")
        ov = dict(self.config.get("lora_strengths") or {})
        v = body.get("value")
        if v in (None, ""):
            ov.pop(key, None)
        else:
            try:
                ov[key] = max(-4.0, min(4.0, float(v)))
            except (TypeError, ValueError):
                raise web.HTTPBadRequest(text="Сила LoRA должна быть числом")
        self.config.update(lora_strengths=ov)
        return web.json_response({"ok": True})

    def apply_lora_strengths(self, graph):
        """The user's strengths for the program's own LoRAs go into every LoRA node of the graph; the strength the program had is remembered to show it."""
        ov, seen = self.config.get("lora_strengths") or {}, dict(self.config.get("lora_seen") or {})
        changed = False
        for v in graph.values():
            if v.get("class_type") not in ("LoraLoaderModelOnly", "LoraLoader"):
                continue
            inp = v.get("inputs", {})
            name = inp.get("lora_name")
            if not isinstance(name, str):
                continue
            key = name.replace("/", "\\").split("\\")[-1].lower()
            if key in ov and not (self.rh()):
                inp["strength_model"] = ov[key]
            elif isinstance(inp.get("strength_model"), (int, float)) and seen.get(key) != inp["strength_model"]:
                seen[key] = inp["strength_model"]
                changed = True
        if changed:
            self.config.update(lora_seen=seen)

    @staticmethod
    def lora_key(file):
        return str(file or "").replace("/", "\\").casefold()

    def unique_loras(self, items=None):
        """The user's own LoRAs, one entry per file (older versions let one file be added several times: it was mixed in again and again)."""
        seen, out = set(), []
        for x in self.config.get("custom_loras") or [] if items is None else items:
            if not isinstance(x, dict):
                continue
            key = self.lora_key(x.get("file"))
            if key and key not in seen:
                seen.add(key)
                out.append(x)
        return out

    # which model a LoRA is made for: the family of the mode it is used in
    LORA_FAMILY_OF_MODE = {"krea": "krea", "kreareal": "krea", "flux": "flux", "qwen": "qwen", "h3img": "h3img", "moss": "moss",
                           "video": "h3video", "lipsync": "h3video", "refs": "h3video", "actor": "h3video", "swap": "h3video", "long": "h3video", "action": "h3video"}

    @staticmethod
    def lora_family_guess(text):
        """The model a LoRA file is for, by its folder / file name / the model written in the file (None = cannot tell)."""
        t = re.sub(r"[^a-z0-9]+", " ", str(text or "").lower())
        if re.search(r"moss", t):
            return "moss"
        if re.search(r"krea", t):
            return "krea"
        if re.search(r"flux", t):
            return "flux"
        if re.search(r"qwen", t):
            return "qwen"
        if re.search(r"minimax|h3", t):
            return "h3img" if re.search(r"image|img|t2i", t) and not re.search(r"video|fl2v|ref2v|ref2va|fl2va|i2v|t2v|r2v", t) else "h3video"
        return None

    def lora_header_text(self, name):
        """What the LoRA file says about its base model (the metadata of the .safetensors header), '' when the file is not at hand."""
        cache = self.__dict__.setdefault("_lora_meta", {})
        if name in cache:
            return cache[name]
        out = ""
        roots = []
        ext = (self.config.get("ext_models_dir") or "").strip()
        if ext:
            roots.append(Path(ext) / "loras")
        own = self.config.get("own_comfy_dir") or self.config.get("install_dir")
        if own:
            roots.append(Path(own) / "ComfyUI" / "models" / "loras")
        for r in roots:
            f = r / name.replace("/", os.sep).replace(chr(92), os.sep)
            try:
                if f.is_file():
                    with open(f, "rb") as fh:
                        n = struct.unpack("<Q", fh.read(8))[0]
                        if n < 4_000_000:
                            md = (json.loads(fh.read(n)) or {}).get("__metadata__") or {}
                            out = " ".join(str(md.get(k, "")) for k in ("ss_base_model_version", "base_model", "modelspec.architecture", "modelspec.title"))
                    break
            except (OSError, ValueError, struct.error):
                pass
        cache[name] = out
        return out

    def lora_family(self, name):
        mine = (self.config.get("lora_family") or {}).get(name)
        if mine:
            return mine
        return self.lora_family_guess(name) or self.lora_family_guess(self.lora_header_text(name))

    async def h_loras_custom(self, req):
        files = await self.lora_inventory()
        items = self.unique_loras()
        if len(items) != len(self.config.get("custom_loras") or []):
            self.config.update(custom_loras=items)   # the doubles are removed for good
        mode = req.query.get("mode", "")
        fam = self.LORA_FAMILY_OF_MODE.get(mode)
        lst = [{"file": f, "family": await asyncio.to_thread(self.lora_family, f)} for f in (files or [])] if mode else []
        return web.json_response({"files": files, "items": items, "family": fam, "list": lst})

    async def lora_inventory(self):
        try:
            status, files = await self.comfy_json("GET", "/models/loras", timeout=aiohttp.ClientTimeout(total=8))
            if status == 200 and isinstance(files, list) and all(isinstance(file, str) for file in files):
                return files
        except Exception:
            pass
        return None

    async def save_custom_loras(self, items, removed):
        updates = {"custom_loras": items}
        if removed:
            updates["lora_family"] = {file: fam for file, fam in (self.config.get("lora_family") or {}).items()
                                      if self.lora_key(file) not in removed}
        self.config.update(**updates)
        memory = None
        if removed:
            try:
                status, _ = await self.comfy_json("POST", "/free", json={"unload_models": True, "free_memory": True},
                                                  timeout=aiohttp.ClientTimeout(total=5))
                memory = "requested" if status < 300 else "unavailable"
            except Exception:
                memory = "unavailable"
        return web.json_response({"ok": True, "items": self.unique_loras(), "removed": len(removed), "memory": memory})

    async def h_loras_custom_set(self, req):
        if self.locked():
            raise web.HTTPForbidden(text="В режиме «Я новичок» свои LoRA не подключаются: всё уже настроено.")
        body = await req.json()
        action = body.get("action")
        if action:
            files = await self.lora_inventory() if action in ("remove_missing", "add") else None
            if action in ("remove_missing", "add") and files is None:
                raise web.HTTPServiceUnavailable(text="ComfyUI не отвечает. Список сохранённых LoRA доступен, наличие файлов пока неизвестно.")
            items = self.unique_loras()
            key = self.lora_key(body.get("file"))
            hit = next((x for x in items if self.lora_key(x["file"]) == key), None)
            removed = set()
            if action == "add":
                file = next((f for f in files if self.lora_key(f) == key), None)
                if not file:
                    raise web.HTTPBadRequest(text="ComfyUI не видит этот файл LoRA.")
                if not hit:
                    items.append({"file": file, "strength": 0.8, "on": True, "skip": [], "use": []})
            elif action == "edit" and hit:
                hit = dict(hit)
                items = [hit if self.lora_key(x["file"]) == key else x for x in items]
                if "paused" in body:
                    hit["paused"] = bool(body["paused"])
                    if not hit["paused"] and "use" not in hit:
                        hit["on"] = True
                if "strength" in body:
                    try:
                        hit["strength"] = max(-4.0, min(4.0, float(body["strength"])))
                    except (TypeError, ValueError):
                        raise web.HTTPBadRequest(text="Недопустимая сила LoRA") from None
            elif action in ("remove", "remove_missing", "clear"):
                available = {self.lora_key(f) for f in files or []}
                keys = {self.lora_key(x["file"]) for x in items}
                removed = keys if action == "clear" else keys - available if action == "remove_missing" else keys & {key}
                items = [x for x in items if self.lora_key(x["file"]) not in removed]
            else:
                raise web.HTTPBadRequest(text="Неизвестное действие или LoRA уже убрана из списка.")
            return await self.save_custom_loras(items, removed)
        items = []
        for x in body.get("items", []):
            if not isinstance(x, dict):
                continue
            try:
                strength = max(-4.0, min(4.0, float(x.get("strength", 0.8))))
            except (TypeError, ValueError):
                strength = 0.8
            if isinstance(x.get("file"), str) and x["file"]:
                skip = [m for m in (x.get("skip") or []) if m in catalog.MODE_ROLES][:20]
                item = {"file": x["file"], "strength": strength, "on": bool(x.get("on", True)), "skip": skip}
                if x.get("paused"):
                    item["paused"] = True
                if "use" in x:
                    item["use"] = [m for m in (x.get("use") or []) if m in catalog.MODE_ROLES][:20]
                items.append(item)
        items = self.unique_loras(items)
        removed = {self.lora_key(x["file"]) for x in self.unique_loras()} - {self.lora_key(x["file"]) for x in items}
        return await self.save_custom_loras(items, removed)

    async def h_loras_custom_mode(self, req):
        """The «Модели и LoRA» block of a mode: switch an own LoRA on / off for THIS mode, set its strength, or add a file from the ComfyUI folder
        (`create`: a LoRA that is new to the program works only in this mode until it is switched on somewhere else)."""
        if self.locked():
            raise web.HTTPForbidden(text="В режиме «Я новичок» свои LoRA не подключаются: всё уже настроено.")
        body = await req.json()
        file, mode = body.get("file"), body.get("mode")
        if mode not in catalog.MODE_ROLES:
            raise web.HTTPBadRequest(text="Неизвестный режим")
        if mode in catalog.IMAGE_MODES and body.get("create") and body.get("on") and not body.get("force"):
            expected = self.LORA_FAMILY_OF_MODE.get(mode)
            actual = await asyncio.to_thread(self.lora_family, file) if isinstance(file, str) and file else None
            if expected and actual != expected:
                detail = "LoRA похожа на файл для другой модели." if actual else "По имени и метаданным семейство LoRA определить не удалось."
                return web.json_response({"ok": False, "warn":
                    f"{detail} Возможны ошибки или слабый эффект. Всё равно подключить LoRA?"})
        items = self.unique_loras()
        hit = next((x for x in items if self.lora_key(x.get("file")) == self.lora_key(file)), None)
        if not hit:
            if not (body.get("create") and isinstance(file, str) and file):
                raise web.HTTPBadRequest(text="Такой LoRA нет в списке")
            hit = {"file": file, "strength": 0.8, "on": True, "skip": [], "use": []}
            items.append(hit)
            fam = self.LORA_FAMILY_OF_MODE.get(mode)
            if fam and body.get("assign") and not self.lora_family(file):   # taken from the full list: the program remembers it is for this model
                lf = dict(self.config.get("lora_family") or {})
                lf[file] = fam
                self.config.update(lora_family=lf)
        if "use" not in hit:   # an older LoRA: its modes become an explicit list, the behaviour stays the same
            legacy = {**hit, "paused": False}
            hit["use"] = [m for m in catalog.MODE_ROLES if self.lora_here(legacy, m)]
        if body.get("strength") is not None:
            try:
                hit["strength"] = max(-4.0, min(4.0, float(body["strength"])))
            except (TypeError, ValueError):
                pass
        if "on" in body:
            use = [m for m in hit["use"] if m != mode]
            if body.get("on"):
                use.append(mode)
                hit.pop("paused", None)
            hit["use"] = use
        self.config.update(custom_loras=items)
        return web.json_response({"ok": True})

    def optional_loras(self, form, pairs):
        """(file name, strength) for the optional LoRAs the user switched on and this ComfyUI has."""
        missing = {m["role"] for m in self.missing}
        out = []
        for key, role in pairs:
            v = lora_strength(form, key, None)
            if v is not None and role not in missing and role in self.model_names:
                out.append((self.model_names[role], v))
        return out

    async def h_generate_refs(self, req):
        await self.need_models("refs")
        form, prompt, aspect, quality, seed, images, videos, audios, seconds = await self.read_ref_form(req, 9)
        steps = int(form.get("steps", 6)) if form.get("steps", "6").isdigit() else 6
        steps = min(8, max(4, steps))
        ref_size = form.get("ref_size") if form.get("ref_size") in ("match", "max") else "max"
        extra = self.optional_loras(form, (("realism", "realism_lora"), ("motion", "motion_repair_lora"))) + self.custom_loras("refs")
        width, height = wf.resolution(aspect, quality, form)
        pika = None
        if form.get("accel") == "pika":
            if not self.video_model_override("pika_lora") and "pika_lora" in {m["role"] for m in self.missing}:
                raise web.HTTPBadRequest(text="Файл Pika (pika_h3_flex_turbo_8step_hd_ref2va) не найден в ComfyUI. "
                                              "Скачайте его в разделе «Настройки» или выберите прежнее ускорение.")
            pika, steps = self.model_names["pika_lora"], max(6, steps)
        graph, stages = wf.ref_graph(self.model_names, wf.lipsync_prompt(prompt, len(images), int(form.get("_nown") or 0)), width, height, seconds, seed, images, videos, audios,
                                     steps, ref_size, extra, pika)
        sub = f"{len(images)} карт." + (f", {len(videos)} видео" if videos else "") + (f", {len(audios)} аудио" if audios else "") \
            + f" · {steps} шагов" + (" · Pika" if pika else "")
        return await self.queue(graph, stages, {
            "mode": "refs", "sub": sub, "prompt": prompt, "aspect": aspect, "q": quality, "len": seconds,
            "res": f"{width}×{height}", "seed": seed, "steps": steps, "ref_size": ref_size})

    async def long_source(self, item_id, uploaded, first_sec):
        """A video the user already has (from the library, or a file from the computer) to continue from: put it into ComfyUI and
        find out how many frames it has. Returns (file name in ComfyUI input, frames)."""
        if uploaded:
            name = uploaded   # read_form already uploaded it to ComfyUI
        else:
            it = self.library.get(item_id)
            if not it or it.get("kind") == "image":
                raise web.HTTPBadRequest(text="Видео для продолжения не найдено в Библиотеке")
            data = await self.item_bytes(it)
            fd = aiohttp.FormData()
            nm = f"h3s_c_{uuid.uuid4().hex[:10]}.{it.get('ext') or 'mp4'}"
            fd.add_field("image", data, filename=nm, content_type="video/mp4")
            fd.add_field("type", "input")
            status, res = await self.comfy_json("POST", "/upload/image", data=fd)
            if status != 200:
                raise web.HTTPBadGateway(text="Не удалось передать видео в ComfyUI")
            name = res["name"]
        # how long is it: a tiny job that only opens the video and reports its number of frames
        probe = {"L": {"class_type": "LoadVideo", "inputs": {"file": name}},
                 "G": {"class_type": "GetVideoComponents", "inputs": {"video": ["L", 0]}},
                 "Z": {"class_type": "GetImageSize", "inputs": {"image": ["G", 0]}},
                 "N": {"class_type": "PreviewAny", "inputs": {"source": ["Z", 2]}},
                 "F": {"class_type": "PreviewAny", "inputs": {"source": ["G", 2]}}}
        status, res = await self.comfy_json("POST", "/prompt", json={"prompt": probe, "client_id": CLIENT_ID})
        if status != 200:
            raise web.HTTPBadRequest(text="ComfyUI не смог открыть это видео: " + comfy_error_text(res))
        pid = res["prompt_id"]
        loop = asyncio.get_running_loop()
        end = loop.time() + 180
        meta = None
        while loop.time() < end and not meta:
            await asyncio.sleep(0.7)
            _, hist = await self.comfy_json("GET", f"/history/{pid}")
            e = (hist or {}).get(pid)
            if e:
                if e.get("status", {}).get("status_str") == "error":
                    break
                try:
                    meta = {"frame_count": int(float(e["outputs"]["N"]["text"][0])), "fps": float(e["outputs"]["F"]["text"][0])}
                except (KeyError, IndexError, ValueError):
                    break
        if not meta:
            raise web.HTTPBadRequest(text="Не удалось прочитать это видео. Подойдёт обычный mp4.")
        frames = int(meta["frame_count"])
        need = wf.long_plan([first_sec], cont_first=True)[0]["ov"]
        if frames < need:
            raise web.HTTPBadRequest(text=f"Видео слишком короткое для продолжения: в нём {frames} кадров, нужно не меньше {need} (около 2,5 секунд).")
        return (name, frames)

    async def preview_opts(self, mode=None):
        """Settings for the animated live preview, or None when ComfyUI has no KJNodes' Model Preview Override.
        Only the action scenes use it (there the motion is what has to be judged, as in the original workflow); in the
        other modes it is off: the animated preview made generation noticeably slower, the usual single-frame preview is used."""
        if mode not in ("action", "long"):
            return None
        try:
            status, oi = await self.comfy_json("GET", "/object_info/ModelPreviewOverrideKJ")
        except Exception:
            return None
        node = (oi or {}).get("ModelPreviewOverrideKJ") if status == 200 else None
        if not node:
            return None
        tiny = "none"
        try:
            spec = node["input"].get("optional", {}).get("tiny_vae") or []
            options = (spec[1] or {}).get("options") if len(spec) > 1 and isinstance(spec[1], dict) else spec[0]
            tiny = next((o for o in options or [] if o.replace("\\", "/").split("/")[-1].startswith("taeh3")), "none")
        except Exception:
            pass
        return {"tiny_vae": tiny}

    def keep_long_refs(self, run, captured):
        """The reference pictures (and the sound) of a long video project, next to its saved scene states."""
        if not run:
            return
        d = LONG_DIR / run / "refs"
        d.mkdir(parents=True, exist_ok=True)
        for key, (ext, raw) in captured.items():
            if key.startswith(("img", "aud", "simg")) and len(raw) < 80_000_000:
                for old in d.glob(key + ".*"):
                    old.unlink(missing_ok=True)
                (d / (key + ext)).write_bytes(raw)

    async def h_long_project(self, req):
        """The project of a long video (scenes, settings) is kept on disk too, so it survives anything that happens to the browser storage."""
        if req.method == "POST":
            body = await req.json()
            run = re.sub(r"[^A-Za-z0-9]", "", str(body.get("run", "")))[:32]
            if not run or not isinstance(body.get("project"), dict):
                raise web.HTTPBadRequest(text="bad project")
            d = LONG_DIR / run
            d.mkdir(parents=True, exist_ok=True)
            (d / "project.json").write_text(json.dumps(body["project"], ensure_ascii=False), encoding="utf-8")
            return web.json_response({"ok": True})
        if req.query.get("list"):   # the saved projects on the disk, newest first (to open an earlier one)
            out = []
            files = sorted(LONG_DIR.glob("*/project.json"), key=lambda f: f.stat().st_mtime, reverse=True) if LONG_DIR.is_dir() else []
            workspace = req.query.get("workspace")
            studio_only = workspace in {"long", "rhlong", "clip", "rhclip", "actionsc", "rhactionsc"}
            for f in (files if studio_only else files[:60]):
                try:
                    pr = json.loads(f.read_text(encoding="utf-8"))
                    sc = pr.get("scenes") or []
                except (OSError, ValueError):
                    continue
                if studio_only:
                    project = pr.get("studioProject") or {}
                    if pr.get("workspace") != workspace or not isinstance(project, dict) or not project.get("id"):
                        continue
                    out.append({"run": f.parent.name, "t": int(f.stat().st_mtime * 1000),
                                "scenes": len(sc), "studioProject": project})
                    continue
                if len(sc) < 2:
                    continue
                out.append({"run": f.parent.name, "t": int(f.stat().st_mtime * 1000), "scenes": len(sc), "title": str(pr.get("title") or "")[:60],
                            "done": sum(1 for x in sc if x.get("done") or x.get("draftDone")),
                            "first": re.sub(r"<[^>]*>", "", str((sc[0] or {}).get("prompt", "")))[:80]})
            return web.json_response(out)
        run = re.sub(r"[^A-Za-z0-9]", "", req.query.get("run", ""))[:32]
        if not run and req.query.get("last"):   # the most recently saved project
            files = sorted(LONG_DIR.glob("*/project.json"), key=lambda f: f.stat().st_mtime, reverse=True) if LONG_DIR.is_dir() else []
            workspace = req.query.get("workspace")
            if workspace:
                files = [f for f in files if self._project_workspace(f) == workspace]
            run = files[0].parent.name if files else ""
        f = LONG_DIR / run / "project.json" if run else None
        if not f or not f.exists():
            return web.json_response({})
        refs = sorted(p.name for p in (LONG_DIR / run / "refs").glob("*")) if (LONG_DIR / run / "refs").is_dir() else []
        return web.json_response({"run": run, "project": json.loads(f.read_text(encoding="utf-8")), "refs": refs})

    @staticmethod
    def _project_workspace(path):
        try:
            return (json.loads(path.read_text(encoding="utf-8")) or {}).get("workspace")
        except (OSError, ValueError, AttributeError):
            return None

    async def h_long_stage(self, req):
        """A saved stage of a long video: the scene continuation points and the reference pictures are copied aside, so redoing a
        scene later does not spoil the stage. action: save | restore | delete."""
        body = await req.json()
        run = re.sub(r"[^A-Za-z0-9]", "", str(body.get("run", "")))[:32]
        sid = re.sub(r"[^A-Za-z0-9]", "", str(body.get("id", "")))[:32]
        act = body.get("action")
        if not run or not sid or act not in ("save", "restore", "delete"):
            raise web.HTTPBadRequest(text="bad stage")
        base = LONG_DIR / run
        st = base / "stages" / sid
        names = ("state_*.latent", "state_*.json")

        def work():
            if act == "save":
                if st.exists():
                    shutil.rmtree(st)
                st.mkdir(parents=True, exist_ok=True)
                n = 0
                for pat in names:
                    for f in base.glob(pat):
                        shutil.copy2(f, st / f.name)
                        n += 1
                if (base / "refs").is_dir():
                    shutil.copytree(base / "refs", st / "refs")
                return {"ok": True, "states": n, "refs": (st / "refs").is_dir()}
            if act == "delete":
                if st.exists() and st.parent.name == "stages":
                    shutil.rmtree(st)
                return {"ok": True}
            if not st.is_dir():   # a stage saved by an older version: only the texts and settings come back
                return {"ok": False}
            for pat in names:
                for f in base.glob(pat):
                    f.unlink(missing_ok=True)
            for f in st.glob("state_*"):
                shutil.copy2(f, base / f.name)
            if (st / "refs").is_dir():
                if (base / "refs").is_dir():
                    shutil.rmtree(base / "refs")
                shutil.copytree(st / "refs", base / "refs")
            return {"ok": True, "refs": (st / "refs").is_dir()}
        return web.json_response(await asyncio.to_thread(work))

    async def h_long_ref(self, req):
        run = re.sub(r"[^A-Za-z0-9]", "", req.match_info["run"])[:32]
        name = Path(req.match_info["name"]).name
        f = LONG_DIR / run / "refs" / name
        if not f.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(f)

    async def h_studio_settings(self, req):
        if self.rh():
            raise web.HTTPBadRequest(text="Эти настройки доступны для локального ComfyUI.")
        mode = req.query.get("mode", "long")
        if mode not in VIDEO_MODES:
            raise web.HTTPBadRequest(text="Неизвестный видеораздел.")
        roles, presets = video_settings_spec(mode)
        stored = dict(self.video_settings(mode))
        picks = dict(stored.get("models") or {})
        tuning = dict(stored.get("tuning") or {})
        if req.method == "POST":
            body = await req.json()
            role = body.get("role")
            if role in roles:
                name = body.get("name") or ""
                if name:
                    files = await self.studio_files(role)
                    if name not in files:
                        raise web.HTTPBadRequest(text="ComfyUI не видит выбранный файл.")
                    expected = self.studio_lora_fits(role, name)
                    if not expected and not body.get("force"):
                        return web.json_response({"warn": f"Имя файла не соответствует роли «{roles[role]}». "
                                                  "Совместимость с графом не подтверждена. Возможны ошибки генерации. Оставить этот файл на свой риск?"})
                    picks = dict(self.video_settings(mode).get("models") or {})
                    picks[role] = name
                else:
                    picks.pop(role, None)
            else:
                preset, key, value = body.get("preset"), body.get("key"), body.get("value")
                if preset not in presets or key not in presets[preset]:
                    raise web.HTTPBadRequest(text="Неизвестный параметр Видеостудии.")
                samplers, schedulers = await self.sampler_lists() if value not in ("", None) and key in ("sampler", "scheduler") else ([], [])
                tuning = dict(self.video_settings(mode).get("tuning") or {})
                values = dict(tuning.get(preset) or {})
                if value in ("", None):
                    values.pop(key, None)
                else:
                    try:
                        if key in ("steps", "split") and type(value) is int and 1 <= value <= 100:
                            values[key] = value
                        elif (key == "strength" or key.endswith("_strength")) and -10 <= float(value) <= 10:
                            values[key] = float(value)
                        elif (key == "sampler" and value in samplers) or (key == "scheduler" and value in schedulers):
                            values[key] = value
                        else:
                            raise ValueError
                    except (ValueError, TypeError):
                        raise web.HTTPBadRequest(text="Недопустимое значение параметра.")
                tuning[preset] = values
            latest = dict(self.video_settings(mode))
            if role in roles:
                latest["models"] = picks
            else:
                latest["tuning"] = tuning
            if mode == "long":
                self.config.update(studio_settings=latest)
            else:
                workspaces = dict(self.config.get("video_workspaces") or {})
                workspaces[mode] = latest
                self.config.update(video_workspaces=workspaces)
            return web.json_response({"ok": True})

        role = req.query.get("role")
        if role in roles:
            return web.json_response({"files": await self.studio_files(role)})
        if req.query.get("steps") == "1":
            return web.json_response({"presets": presets, "tuning": tuning})
        if not self.model_names:
            await self.resolve_models()
        samplers, schedulers = await self.sampler_lists()
        defaults = dict(self.model_names)
        if "draft_lora" in roles or "action_dmad" in roles:
            try:
                loras = await self.studio_files("draft_lora")
            except web.HTTPServiceUnavailable:
                loras = []
            for key in ("draft_lora", "action_dmad"):
                defaults[key] = next((x for x in loras if self.studio_lora_fits(key, x)), "")
        return web.json_response({
            "models": [{"role": role, "title": title, "default": defaults.get(role, ""), "picked": picks.get(role, "")}
                       for role, title in roles.items()],
            "presets": presets, "tuning": tuning, "samplers": samplers, "schedulers": schedulers,
        })

    @staticmethod
    def studio_lora_fits(role, name):
        if role == "draft_lora":
            return bool(STUDIO_DRAFT.search(name))
        if role == "action_dmad":
            return catalog.is_action_dmad(name)
        return catalog.looks_right(role, name)

    async def studio_files(self, role):
        category = "loras" if role in ("draft_lora", "action_dmad") else next(iter(catalog.VARIANTS[role].values()))["category"]
        try:
            _, names = await self.comfy_json("GET", f"/models/{category}")
        except Exception:
            raise web.HTTPServiceUnavailable(text="ComfyUI не отвечает")
        return names or []

    async def h_generate_long(self, req):
        studio = req.query.get("studio") in ("1", "clip") and req.query.get("kind") != "action" and not self.rh()
        settings = self.video_settings("clip" if req.query.get("studio") == "clip" else "long") if studio else {}
        if not studio and req.query.get("kind") != "action":   # the action scenes need the action models instead
            await self.need_models("long")
        capture = {"refs": {}, "run": ""}
        token = LONG_CAPTURE.set(capture)
        try:
            return await self.generate_long(req, settings if studio else None)
        finally:
            LONG_CAPTURE.reset(token)
            if capture["run"]:
                self.keep_long_refs(capture["run"], capture["refs"])

    async def generate_long(self, req, studio_settings=None):
        form, files, prompt, aspect, quality, seed = await self.read_form(req, ("img0", "img1", "img2", "img3", "img4", "img5", "img6", "img7", "img8", "aud0", "aud1", "aud2", "srcvid", "rvid0", "rvid1", "rvid2", "uvid0", "uvid1", "aref0", "aref1") + tuple(f"simg{i}_{j}" for i in range(80) for j in range(9)) + tuple(f"svoice{i}" for i in range(80)) + tuple(f"samp{i}_{j}" for i in range(80) for j in range(2)) + ("rmaud0", "rmaud1", "rmaud2"), need_prompt=False)   # the texts are in the scenes, there is no single prompt
        if capture := LONG_CAPTURE.get():
            capture["run"] = re.sub(r"[^A-Za-z0-9]", "", form.get("run", ""))[:32]
        try:
            scenes = [(str(x.get("prompt", "")).strip(), float(x.get("sec", 10)), bool(x.get("fresh"))) for x in json.loads(form.get("scenes") or "[]")]
        except (ValueError, TypeError, AttributeError):
            scenes = []
        kept = [i for i, (p, _s, _f) in enumerate(scenes) if p][:80]
        samps = [[(files[f"samp{i}_{j}"], form.get(f"samplab{i}_{j}", "")) for j in range(2) if f"samp{i}_{j}" in files] for i in kept]   # voice samples of each scene (timbre; a dialogue has two)
        scenes = [(p, min(wf.LONG_MAX_SCENE, max(3.0, sec)), [files[f"simg{i}_{j}"] for j in range(9) if f"simg{i}_{j}" in files], fr, files.get(f"svoice{i}"))
                  for i, (p, sec, fr) in enumerate(scenes) if p][:80]   # every scene may bring its own references (instead of the common ones)
        fresh = [sc_[3] for sc_ in scenes]   # a scene marked as a NEW SHOT does not continue the previous one (no quality loss)
        scenes = [(p, sec, extra, vo) for p, sec, extra, _, vo in scenes]   # vo: the own voice recording of the scene
        test = form.get("test") == "1"   # a size test of one scene: stand-alone, does not touch the other scenes
        action = form.get("kind") == "action"   # action scenes: the action model, 8+4 steps, scene by scene (see wf.action_part_graph)
        settings = {} if action else (studio_settings or {})
        project = studio_project_of(form) if studio_settings is not None and not action else None
        if project:
            project["folder"] = self.studio_project_folder(project)
            project["workspace"] = (VIDEO_SCOPE.get() or {}).get("mode", "long")
        project_meta = {"studio_project": project} if project else {}
        picks = settings.get("models") or {}
        sing = False
        if action:
            if not form.get("part", "").isdigit():
                raise web.HTTPBadRequest(text="Экшн-видеостудия считает по частям: выберите режим «По частям».")
            if not self.model_names:
                await self.resolve_models()
            # a file counts only when ComfyUI really sees it (the list of «missing» models knows only the installed sections)
            base_of = lambda n: str(n or "").replace("/", "\\").split("\\")[-1]
            seen_in = lambda role, cat: base_of(self.model_names.get(role)) in (getattr(self, "visible", None) or {}).get(cat, set())
            # the base model: Singularity of the Video studio (default) when its files are there, else the action hybrid
            sing = (form.get("amodel", "sing") != "action" and seen_in("lipsync_unet", "diffusion_models")
                    and seen_in("text_encoder", "text_encoders") and seen_in("video_vae", "vae") and seen_in("audio_vae", "vae"))
            if not sing:
                await self.need_models("action")
        draft = form.get("draft") == "1" and not test and not action   # quick draft: 4 steps, smaller frame; the finished row is made later with the same seed
        no_pika = form.get("accel") == "old" and not self.locked()
        if studio_settings is not None and not action:
            await self.need_models("long", set(picks) | ({"pika_lora"} if draft or no_pika else set()))
        models = {**self.model_names, **picks}
        sfx = "_d" if draft else ""
        if form.get("run") and not form.get("seed"):   # one seed for the whole project: the draft and the finished version look alike
            seed = int(hashlib.md5(form["run"].encode()).hexdigest()[:12], 16)
        try:   # «redo this scene»: every redo is another variant, otherwise the same seed would give the same clip again
            seed += max(0, min(1000, int(form.get("variant") or 0))) * 1000003
        except ValueError:
            pass
        if not scenes:
            raise web.HTTPBadRequest(text="Напишите хотя бы одну сцену")
        images = [files[f"img{i}"] for i in range(9 if not action else 5) if f"img{i}" in files]   # the Video studio and the clip take up to 9 pictures, the action studio 5
        audio = None if action else files.get("aud0")   # the action studio takes up to 3 audio SAMPLES instead of one track
        auds = [files[f"aud{i}"] for i in range(3) if f"aud{i}" in files] if action else []
        rvids = [files[f"rvid{i}"] for i in range(3) if f"rvid{i}" in files]   # RefMod videos of the Reference Mode cards (heroes as <Video N>)
        n_rm = len(rvids)   # the user's own camera videos (<Video N> after the Reference Mode ones) and voice / sound references
        uvids = [files[f"uvid{i}"] for i in range(2) if f"uvid{i}" in files][:max(0, 3 - n_rm)]
        rvids = rvids + uvids
        cam = list(range(n_rm + 1, n_rm + 1 + len(uvids)))
        rm_a = [] if action else [files[f"rmaud{i}"] for i in range(3) if f"rmaud{i}" in files]   # voices of the Reference Mode heroes: <Audio 1..> (the text of the scene already names them)
        arefs = [] if action else [files[f"aref{i}"] for i in range(2) if f"aref{i}" in files]
        try:
            start = max(0.0, float(form.get("start") or 0))
        except ValueError:
            start = 0.0
        vocals = None
        if audio and form.get("vocals") == "1":
            if "vocal_model" not in models or ("vocal_model" not in picks and "vocal_model" in {m["role"] for m in self.missing}):
                raise web.HTTPBadRequest(text="Для «Только вокал» нужна модель MelBand. Скачайте её в разделе «Настройки».")
            vocals = models["vocal_model"]
        needs_pika = not action and not no_pika and (not draft or studio_settings is None)
        if needs_pika and "pika_lora" not in picks and "pika_lora" in {m["role"] for m in self.missing}:
            raise web.HTTPBadRequest(text="Файл Pika (pika_h3_flex_turbo_8step_hd_ref2va) не найден. Скачайте его в разделе «Настройки» или выберите «Без Pika».")
        fin = models["pika_lora"] if needs_pika else None
        width, height = wf.resolution(aspect, quality, form)
        dmad = None
        if draft:
            dmad = picks.get("draft_lora")
            if not dmad:
                _, loras = await self.comfy_json("GET", "/models/loras")
                dmad = next((n for n in loras or [] if STUDIO_DRAFT.search(n)), None)
            if not dmad:
                raise web.HTTPBadRequest(text="Для черновика нужен файл minimax_h3_DMAD_4step_full_lora в папке loras. Или сделайте сцену сразу в хорошем качестве.")
        extras = self.custom_loras("long")
        if not action:   # the clip page can add DMAD and Speed Slider for a fast scene (off unless the user switched them on)
            for key in ("dmad", "speed"):
                st = lora_strength(form, key, None)
                if not st:
                    continue
                if key == "dmad":
                    fn = picks.get("action_dmad")
                    if not fn:
                        _, la = await self.comfy_json("GET", "/models/loras")
                        fn = next((n for n in la or [] if catalog.is_action_dmad(n)), None)
                else:
                    fn = models.get("speed_slider_lora")
                if not fn:
                    raise web.HTTPBadRequest(text=f"Нет файла LoRA {'DMAD' if key == 'dmad' else 'Speed Slider'}: выключите её или установите (раздел «Экшн-видео»).")
                extras = extras + [(fn, st)]
        sc_ar = [(rm_a + ([x[0] for x in sm] or arefs))[:3] for sm in samps] if not action else [[] for _ in scenes]   # a scene with its own samples uses them, the others the common ones
        sc_lb = [[x[1] for x in sm] if sm else [] for sm in samps]
        scenes = [(wf.lipsync_prompt(p, len(own or images), 0, cam, len(sc_ar[n]) - len(rm_a), sc_lb[n], len(rm_a)), sec, own, vo) for n, (p, sec, own, vo) in enumerate(scenes)]
        part = form.get("part", "")
        tune = (settings.get("tuning") or {}).get("draft" if draft else "pika" if fin else "quality") or {}
        if part.isdigit():  # one scene at a time: scene k continues from the saved tail of scene k-1
            k = int(part)
            run = re.sub(r"[^A-Za-z0-9]", "", form.get("run", ""))[:32]
            if not run or k >= len(scenes):
                raise web.HTTPBadRequest(text="Неверный номер сцены")
            state, cont = None, None
            if k == 0 and (form.get("src_item") or files.get("srcvid")):
                cont = await self.long_source(form.get("src_item"), files.get("srcvid"), scenes[0][1])
            if test:
                fresh = list(fresh); fresh[k] = True
            if k and not fresh[k]:
                src = LONG_DIR / run / f"state_{k - 1}{sfx}.latent"
                if not src.exists():
                    raise web.HTTPBadRequest(text=f"Сначала сделайте сцену {k}: следующая продолжает её конец.")
                try:  # the saved tail only fits a scene of the same frame size
                    info = json.loads(src.with_suffix(".json").read_text(encoding="utf-8"))
                    was, was_kind = info.get("res"), info.get("kind", "")
                except (OSError, ValueError):
                    was, was_kind = None, ""
                if was and was != f"{width}×{height}":
                    raise web.HTTPBadRequest(text=f"Сцена {k} сделана в формате {was}, а сейчас выбран {width}×{height}. "
                                                  "Верните прежний формат и качество или переделайте сцену 1 в новом.")
                if was and was_kind != ("action" if action else ""):
                    raise web.HTTPBadRequest(text=f"Сцена {k} сделана {'обычным' if action else 'экшн'}-путём, а сейчас выбран другой тип сцен. "
                                                  "Верните прежний тип или переделайте сцену 1 в новом.")
                state = await self.upload_state(src, f"h3s_long_{run}_{k - 1}.latent")
            if action:
                _, loras_all = await self.comfy_json("GET", "/models/loras")
                dmad_a = next((n for n in loras_all or [] if catalog.is_action_dmad(n)), None)
                if scope := VIDEO_SCOPE.get():
                    scope["action_dmad"] = dmad_a or self.video_model_override("action_dmad")
                dmad_a = dmad_a or self.video_model_override("action_dmad")
                if not dmad_a:
                    raise web.HTTPBadRequest(text="Для экшн-видео нужен файл DMAD (minimax_h3_dmad_full_dareties_v4_step600_comfy.safetensors) в папке loras. Он описан в разделе «Экшн-видео».")
                a_loras = [(dmad_a, lora_strength(form, "dmad", 0.8))]
                if seen_in("speed_slider_lora", "loras"):
                    a_loras.append((self.model_names["speed_slider_lora"], lora_strength(form, "speed", 4.0)))
                a_loras = [x for x in a_loras if x[1] is not None] + self.custom_loras("action")
                a_steps = 12
                if sing and form.get("apika") == "1" and seen_in("pika_lora", "loras"):
                    a_loras.append((self.model_names["pika_lora"], 1.0))   # the same speed LoRA as in the Video studio
                    a_steps = 8                                             # and its 8 steps
                # like the Video studio: one pass at full size, the continuation is kept by a noise mask (SelfLift cannot take such a mask)
                graph, stages = wf.action_part_graph(self.model_names, scenes, k, width, height, seed, images, a_loras,
                                                     await self.preview_opts("action") if form.get("preview") != "0" else None, state, fresh,
                                                     False, None, True, sing, a_steps, None, start, None, auds, rvids)
                plan = wf.long_plan([sc[1] for sc in scenes], fresh=fresh)
                return await self.queue(graph, stages, {
                    "mode": "long", "sub": f"экшн · сцена {k + 1} из {len(scenes)}" + (f" · аудио-образцов: {len(auds)}" if auds else "") + (f" · проба {width}×{height}" if test else ""),
                    "prompt": scenes[k][0], "aspect": aspect, "q": quality,
                    "len": round((plan[k]["total"] - plan[k]["ov"]) / wf.FPS, 1), "res": f"{width}×{height}", "seed": seed,
                    "long": {"run": run, "part": k, "n": len(scenes), "draft": False, "test": test, "kind": "action"}})
            end_state = None   # redoing ONE scene whose next scene is already made: the end of the old version is kept, the join to the next scene stays
            if form.get("anchor") == "1" and not test and k + 1 < len(scenes) and not fresh[k + 1]:
                old_end, old_next = LONG_DIR / run / f"state_{k}{sfx}.latent", LONG_DIR / run / f"state_{k + 1}{sfx}.latent"
                if old_end.exists() and old_next.exists():
                    try:
                        was_res = json.loads(old_end.with_suffix(".json").read_text(encoding="utf-8")).get("res")
                    except (OSError, ValueError):
                        was_res = None
                    if not was_res or was_res == f"{width}×{height}":
                        end_state = await self.upload_state(old_end, f"h3s_long_{run}_{k}_end{sfx}.latent")
            graph, stages = wf.long_part_graph(models, scenes, k, width, height, seed, images, audio, start,
                                               dmad if draft else fin, extras, "match", vocals, state,
                                               await self.preview_opts("long") if form.get("preview") != "0" else None, cont, form.get("src_project") == "1", fresh, draft, rvids,
                                               quiet=form.get("quiet") == "1", audios=sc_ar[k], end_state=end_state)
            name = studio_video_name(k, draft=draft, test=test)
            tag_studio_outputs(graph, project, name)
            plan = wf.long_plan([sc[1] for sc in scenes], cont_first=bool(cont) or form.get("src_project") == "1", fresh=fresh)
            anchored = bool(end_state) and wf.can_anchor(plan[k]["total"], 0 if ((k == 0 and not cont) or (k < len(fresh) and fresh[k])) else plan[k]["ov"], plan[k + 1]["ov"])
            sub = f"сцена {k + 1} из {len(scenes)}" + (" · музыка" if audio else " · звук от модели")
            return await self.queue(graph, stages, {
                "mode": "long", "sub": sub + (" · черновик" if draft else f" · проба {width}×{height}" if test else ""), "prompt": scenes[k][0], "aspect": aspect, "q": quality,
                "len": round((plan[k]["total"] - plan[k]["ov"]) / wf.FPS, 1), "res": f"{width}×{height}", "seed": seed,
                "long": {"run": run, "part": k, "n": len(scenes), "draft": draft, "test": test, "anchored": anchored},
                **({**project_meta, "studio_video_name": name} if project else {})},
                studio_tune=tune, studio_lora=dmad if draft else fin)
        graph, stages = wf.long_graph(models, scenes, width, height, seed, images, audio, start,
                                      dmad if draft else fin, extras, "match", vocals, await self.preview_opts("long") if form.get("preview") != "0" else None, fresh, False, draft, rvids, (rm_a + arefs)[:3])
        name = studio_video_name(draft=draft)
        tag_studio_outputs(graph, project, name)
        run = re.sub(r"[^A-Za-z0-9]", "", form.get("run", ""))[:32]
        total = wf.long_plan([sc[1] for sc in scenes], fresh=fresh)[-1]["acc"] / wf.FPS
        sub = f"{len(scenes)} сцен · {len(images)} карт." + (", музыка" if audio else ", звук от модели") + (" · черновик" if draft else "")
        meta = {"mode": "long", "sub": sub, "prompt": "\n\n".join(sc[0] for sc in scenes), "aspect": aspect, "q": quality,
                "len": round(total, 1), "res": f"{width}×{height}", "seed": seed,
                **({**project_meta, "studio_video_name": name} if project else {})}
        if run:
            meta["long"] = {"run": run, "part": len(scenes) - 1, "n": len(scenes), "all": True}
        return await self.queue(graph, stages, meta, studio_tune=tune, studio_lora=dmad if draft else fin)

    async def h_long_state(self, req):
        """Which scenes of a long video project have a saved continuation point (so the project can go on after a restart)."""
        run = re.sub(r"[^A-Za-z0-9]", "", req.query.get("run", ""))[:32]
        d = LONG_DIR / run
        names = [f.name for f in d.glob("state_*.latent")] if run and d.is_dir() else []
        parts = sorted(int(m.group(1)) for n in names if (m := re.match(r"state_(\d+)\.latent$", n)))
        dparts = sorted(int(m.group(1)) for n in names if (m := re.match(r"state_(\d+)_d\.latent$", n)))
        return web.json_response({"parts": parts, "draft_parts": dparts})

    async def item_bytes(self, item):
        """The file of a library item: from disk, or from ComfyUI when its output folder is not known to the app."""
        p = self.file_path(item)
        if p and p.exists():
            return await asyncio.to_thread(p.read_bytes)
        f = item["file"]
        async with self.session.get(self.comfy + "/view", params={
                "filename": f["filename"], "subfolder": f.get("subfolder", ""), "type": f.get("type", "output")}) as r:
            if r.status != 200:
                raise web.HTTPBadRequest(text="Не удалось найти один из клипов: он удалён с диска?")
            return await r.read()

    async def _montage_form(self, req):
        form, files, music_bytes, aud_files = {}, {}, None, {}
        async for field in await req.multipart():
            if field.name.startswith("file_"):   # a clip taken from the user's computer
                files[field.name[5:]] = (field.filename or "clip.mp4", bytes(await field.read()))
            elif field.name == "music":   # the song of a music clip: laid under the whole video in one piece
                music_bytes = bytes(await field.read())
            elif field.name.startswith("aud_"):   # an audio file the user put on an audio track
                aud_files[field.name[4:]] = (field.filename or "audio.wav", bytes(await field.read()))
            else:
                form[field.name] = await field.text()
        return form, files, music_bytes, aud_files

    def ffmpeg(self):
        return vmix.find_ffmpeg(ROOT)

    async def h_export_to(self, req):
        """Copy a Library file into a folder the user chose (the montage's «where to save»)."""
        b = await req.json()
        item = self.library.get(str(b.get("id") or ""))
        folder = Path(str(b.get("dir") or ""))
        if not item or not folder.is_dir():
            return web.json_response({"error": "Папка не найдена"}, status=400)
        name = re.sub(r'[\/:*?"<>|]+', "_", str(b.get("name") or "")).strip() or f"{item['id']}.{item.get('ext') or 'mp4'}"
        dest, k = folder / name, 1
        while dest.exists():
            dest = folder / f"{Path(name).stem} ({k}){Path(name).suffix}"
            k += 1
        try:
            src = self.file_path(item)
            if src and src.exists():
                await asyncio.to_thread(shutil.copy2, src, dest)
            else:
                dest.write_bytes(await self.item_bytes(item))
        except OSError as e:
            return web.json_response({"error": f"Не удалось сохранить: {e}"}, status=500)
        return web.json_response({"ok": True, "path": str(dest)})

    async def h_thumb(self, req):
        """A small picture of a Library video (made once, kept in data/thumbs): the Library list does not open the videos themselves."""
        iid = re.sub(r"[^A-Za-z0-9_-]", "", req.match_info["id"])[:40]
        item = self.library.get(iid)
        ff = self.ffmpeg()
        if not item or not ff or item.get("kind") == "image":
            raise web.HTTPNotFound()
        dest = DATA_DIR / "thumbs" / f"{iid}.jpg"
        if not dest.exists():
            src, tmp = self.file_path(item), None
            if not (src and src.exists()):
                try:
                    tmp = DATA_DIR / "thumbs" / f"{iid}.src"
                    tmp.parent.mkdir(parents=True, exist_ok=True)
                    tmp.write_bytes(await self.item_bytes(item))
                    src = tmp
                except Exception:
                    raise web.HTTPNotFound()
            if not hasattr(self, "_thumb_sem"):
                self._thumb_sem = asyncio.Semaphore(2)
            async with self._thumb_sem:
                ok = dest.exists() or await vmix.thumb(ff, str(src), dest)
            if tmp:
                tmp.unlink(missing_ok=True)
            if not ok:
                raise web.HTTPNotFound()
        return web.FileResponse(dest, headers={"Cache-Control": "max-age=604800"})

    async def h_ffmpeg(self, _req):
        ff = self.ffmpeg()
        return web.json_response({"ok": bool(ff), "encoder": await asyncio.to_thread(vmix.encoder, ff) if ff else ""})

    async def h_montage_ff(self, req):
        """The whole montage in one ffmpeg pass: join, trim, colour, grain, sound tracks. Runs in the background; progress goes to the page."""
        ff = self.ffmpeg()
        if not ff:
            raise web.HTTPBadRequest(text="ffmpeg не найден")
        form, files, music_bytes, aud_files = await self._montage_form(req)
        project = studio_project_of(form)
        if project:
            project["folder"] = self.studio_project_folder(project)
        try:
            ids = [i for i in json.loads(form.get("ids") or "[]") if isinstance(i, str)]
            durs = json.loads(form.get("durs") or "[]")
            starts_raw = json.loads(form.get("starts") or "[]")
            mute = [bool(x) for x in json.loads(form.get("mute") or "[]")]
            looks = json.loads(form.get("looks") or "[]")
            wanted = [x for x in json.loads(form.get("atracks") or "[]") if isinstance(x, dict)][:40]
        except ValueError:
            raise web.HTTPBadRequest(text="Неверные данные монтажа")
        try:
            grain = min(100.0, max(0.0, float(form.get("grain") or 0)))
        except ValueError:
            grain = 0.0
        quality = form.get("quality") if form.get("quality") in ("high", "normal", "small") else "normal"
        no_audio = form.get("noaudio") == "1"
        pid = "ff" + uuid.uuid4().hex[:10]
        jobdir = DATA_DIR / "tmp_mix" / pid
        jobdir.mkdir(parents=True, exist_ok=True)
        try:
            clips, first_item = [], None
            for n_, i in enumerate(ids):
                if i.startswith("up:"):
                    k = i[3:]
                    if k not in files:
                        raise web.HTTPBadRequest(text="Файл с компьютера не дошёл до программы, добавьте его ещё раз")
                    it, data, path = {"kind": "video"}, files[k][1], jobdir / f"c{n_}{Path(files[k][0]).suffix or '.mp4'}"
                    path.write_bytes(data)
                else:
                    it = self.library.get(i)
                    if not it or it.get("kind") == "image":
                        raise web.HTTPBadRequest(text="Добавьте только видео")
                    data = await self.item_bytes(it)
                    lp = self.file_path(it)
                    if lp and lp.exists():
                        path = lp
                    else:
                        path = jobdir / f"c{n_}.{it.get('ext') or 'mp4'}"
                        path.write_bytes(data)
                first_item = first_item or it
                tr = mp4info.track_seconds(data)
                full = tr.get("vide") or float(it.get("len") or 0)
                s_ = starts_raw[n_] if n_ < len(starts_raw) and isinstance(starts_raw[n_], (int, float)) and 0 < starts_raw[n_] < 3600 else 0.0
                cut = durs[n_] if n_ < len(durs) and isinstance(durs[n_], (int, float)) and 0.3 <= durs[n_] < 3600 else None
                dur = min(max(0.1, full - s_), cut) if cut and full else (cut or max(0.1, full - s_))
                clips.append({"path": str(path), "start": float(s_), "dur": float(dur), "has_audio": bool(tr.get("soun")),
                              "mute": mute[n_] if n_ < len(mute) else False,
                              "look": looks[n_] if n_ < len(looks) and isinstance(looks[n_], dict) else {}})
            if not clips:
                raise web.HTTPBadRequest(text="Добавьте видео на ленту")
            for c in clips:   # colour sliders come as percent from the page
                lk = c["look"]
                for key in ("bright", "contrast", "sat"):
                    lk[key] = float(lk.get(key, 100)) / 100
            size = vmix.probe(ff, clips[0]["path"])
            if not size:
                raise web.HTTPBadRequest(text="Не удалось прочитать первый клип")
            W, H, fps = size[0] - size[0] % 2, size[1] - size[1] % 2, size[2]
            total = sum(c["dur"] for c in clips)
            tracks = []
            if not no_audio:
                for j, x_ in enumerate(wanted):
                    try:
                        src_ = str(x_.get("src") or "")
                        if src_.startswith("lib:"):
                            a_item = self.library.get(src_[4:])
                            if not a_item or a_item.get("kind") == "image":
                                continue
                            a_data = await self.item_bytes(a_item)
                            ext = a_item.get("ext") or "mp4"
                        elif src_ in aud_files:
                            a_data, ext = aud_files[src_][1], (Path(aud_files[src_][0]).suffix.lstrip(".").lower() or "wav")[:5]
                        else:
                            continue
                        if ext in ("mp4", "mov", "webm", "mkv") and not mp4info.track_seconds(a_data).get("soun"):
                            continue
                        ap = jobdir / f"a{j}.{ext}"
                        ap.write_bytes(a_data)
                        dur = float(x_.get("dur") or 0)
                        if dur > 0:
                            tracks.append({"path": str(ap), "at": float(x_.get("at") or 0), "a": float(x_.get("a") or 0), "dur": dur, "vol": float(x_.get("vol") or 0)})
                    except (TypeError, ValueError):
                        continue
                if music_bytes:   # the song of a music clip goes under the whole video
                    try:
                        m_start = max(0.0, float(form.get("music_start") or 0))
                    except ValueError:
                        m_start = 0.0
                    mp = jobdir / "music.wav"
                    mp.write_bytes(music_bytes)
                    tracks.append({"path": str(mp), "at": 0.0, "a": m_start, "dur": total, "vol": 0.0})
            iid = uuid.uuid4().hex[:12]
            now = datetime.now()
            d = self.results_dir()
            if project:
                d = self.project_results_path(project["id"]) or (d / "Проекты" / project["folder"])
            d.mkdir(parents=True, exist_ok=True)
            dest = d / f"{now.strftime('%Y%m%d')}_{iid}_montage.mp4"
            # Match the ComfyUI complete_audio contract: the original song replaces embedded scene audio.
            # Explicitly added audio tracks remain additive.
            args = vmix.build_args(ff, jobdir, clips, (W, H), fps, tracks, grain, quality, no_audio, dest,
                                   replace_clip_audio=bool(music_bytes) and not no_audio)
        except Exception:
            shutil.rmtree(jobdir, ignore_errors=True)
            raise
        meta = {"mode": "montage", "sub": f"{len(clips)} клипов", "prompt": "", "aspect": (first_item or {}).get("aspect", ""), "q": "",
                "len": round(total, 1), "res": f"{W}×{H}", "seed": 0}
        if project:
            meta["studio_project"] = project
        self.ff_procs[pid] = {}
        await self.start_generation_clock(pid, {}, "ffmpeg", meta={**meta,"model":quality,"fps":fps})
        asyncio.create_task(self._montage_ff_run(ff, args, pid, jobdir, dest, iid, now, meta, total))
        return web.json_response({"prompt_id": pid})

    async def _montage_ff_run(self, ff, args, pid, jobdir, dest, iid, now, meta, total):
        box = self.ff_procs[pid]

        async def prog(x):
            await self.broadcast({"type": "ffprog", "prompt_id": pid, "pct": round(x * 100), "text": f"Записываем видео: {round(x * 100)}%"})
        try:
            await self.broadcast({"type": "ffprog", "prompt_id": pid, "pct": 0, "text": "Склеиваем и записываем видео…"})
            rc, tail = await vmix.run(ff, args, total, prog, box)
            if box.get("stopped"):
                dest.unlink(missing_ok=True)
                await self.broadcast({"type": "interrupted", "prompt_id": pid})
            elif rc != 0 or not dest.exists():
                dest.unlink(missing_ok=True)
                self.note_error(f"ffmpeg: {tail}")
                await self.broadcast({"type": "error", "prompt_id": pid, "message": "не удалось записать видео. " + (tail.splitlines()[-1] if tail else "")})
            else:
                item = dict(meta, id=iid, prompt_id=pid, date=now.isoformat(timespec="seconds"), fav=False, ext="mp4",
                            file={"type": "local", "path": str(dest), "filename": dest.name})
                self.library.add(item)
                await self.broadcast({"type": "done", "prompt_id": pid, "item": self.public(item), "items": [self.public(item)]})
        except Exception as e:
            dest.unlink(missing_ok=True)
            await self.broadcast({"type": "error", "prompt_id": pid, "message": str(e) or "ошибка при записи видео"})
        finally:
            self.ff_procs.pop(pid, None)
            shutil.rmtree(jobdir, ignore_errors=True)

    async def h_montage(self, req):
        """Join library clips in the given order with ComfyUI (no ffmpeg in the app)."""
        form, files, music_bytes, aud_files = await self._montage_form(req)
        try:
            ids = [i for i in json.loads(form.get("ids") or "[]") if isinstance(i, str)]
        except ValueError:
            ids = []
        try:
            durs = json.loads(form.get("durs") or "[]")
        except ValueError:
            durs = []
        items = []
        for i in ids:
            if i.startswith("up:"):
                k = i[3:]
                if k not in files:
                    raise web.HTTPBadRequest(text="Файл с компьютера не дошёл до программы, добавьте его ещё раз")
                try:
                    ln = float(form.get("len_" + k) or 0)
                except ValueError:
                    ln = 0.0
                items.append({"kind": "video", "_up": files[k], "res": form.get("res_" + k, ""), "len": ln,
                              "ext": (Path(files[k][0]).suffix.lstrip(".").lower() or "mp4")[:5]})
            else:
                items.append(self.library.get(i))
        if not items or any(not it or it.get("kind") == "image" for it in items):
            raise web.HTTPBadRequest(text="Добавьте видео на ленту")
        if len(items) > 100:   # the join node of ComfyUI takes 100 videos at most
            raise web.HTTPBadRequest(text=f"За один раз ComfyUI склеивает не больше 100 клипов, а на ленте {len(items)}. Склейте ролик двумя частями.")
        if self.rh():
            raise web.HTTPBadRequest(text="Монтаж работает только с локальным ComfyUI, не с облаком.")
        try:
            starts_raw = json.loads(form.get("starts") or "[]")
        except ValueError:
            starts_raw = []
        starts = []   # the second of the clip where its piece begins (0: from the start)
        for n_ in range(len(items)):
            s_ = starts_raw[n_] if n_ < len(starts_raw) else 0
            starts.append(round(float(s_), 3) if isinstance(s_, (int, float)) and 0 < s_ < 3600 else 0.0)
        cuts = []
        for n_, it in enumerate(items):   # trimmed length of a clip (seconds) or None
            d = durs[n_] if n_ < len(durs) else None
            cuts.append(round(float(d), 3) if isinstance(d, (int, float)) and 0.3 <= d < 3600 else None)
        names, sizes, timing = [], [], []
        for it in items:
            data = it["_up"][1] if "_up" in it else await self.item_bytes(it)
            tr = mp4info.track_seconds(data)   # picture / sound lengths: the montage fits the sound of every clip to its picture
            timing.append((tr["vide"], tr.get("soun")) if tr.get("vide") else None)
            name = f"h3s_m_{uuid.uuid4().hex[:10]}.{it.get('ext') or 'mp4'}"
            fd = aiohttp.FormData()
            fd.add_field("image", data, filename=name, content_type="video/mp4")
            fd.add_field("type", "input")
            status, res = await self.comfy_json("POST", "/upload/image", data=fd)
            if status != 200:
                raise web.HTTPBadGateway(text="Не удалось передать клип в ComfyUI")
            names.append(res["name"])
            mm = re.match(r"\s*(\d+)\D+(\d+)", it.get("res") or "")
            sizes.append((int(mm.group(1)), int(mm.group(2))) if mm else None)
        music = None
        if music_bytes and all(t for t in timing):
            try:
                m_start = max(0.0, float(form.get("music_start") or 0))
            except ValueError:
                m_start = 0.0
            m_name = f"h3s_mm_{uuid.uuid4().hex[:10]}.wav"
            fd = aiohttp.FormData()
            fd.add_field("image", music_bytes, filename=m_name, content_type="audio/wav")
            fd.add_field("type", "input")
            status, res = await self.comfy_json("POST", "/upload/image", data=fd)
            if status == 200:
                m_len = sum((min(max(0.1, t[0] - starts[n_]), cuts[n_]) if cuts[n_] else max(0.1, t[0] - starts[n_])) for n_, t in enumerate(timing))
                music = (res["name"], m_start, round(m_len, 3))
        try:
            mute = [bool(x) for x in json.loads(form.get("mute") or "[]")]
        except ValueError:
            mute = []
        v_total = sum((min(max(0.1, t[0] - starts[n_]), cuts[n_]) if cuts[n_] else max(0.1, t[0] - starts[n_])) for n_, t in enumerate(timing)) if timing and all(timing) else 0.0
        tracks = []
        try:
            wanted = [x for x in json.loads(form.get("atracks") or "[]") if isinstance(x, dict)][:40]
        except ValueError:
            wanted = []
        for x_ in wanted:   # sounds on the audio tracks: a piece of a Library clip or a file of the user
            try:
                src_ = str(x_.get("src") or "")
                if src_.startswith("lib:"):
                    a_item = self.library.get(src_[4:])
                    if not a_item or a_item.get("kind") == "image":
                        continue
                    a_data, a_ext = await self.item_bytes(a_item), (a_item.get("ext") or "mp4")
                elif src_ in aud_files:
                    a_data, a_ext = aud_files[src_][1], (Path(aud_files[src_][0]).suffix.lstrip(".").lower() or "wav")[:5]
                else:
                    continue
                a_name = f"h3s_ma_{uuid.uuid4().hex[:10]}.{a_ext}"
                afd = aiohttp.FormData()
                afd.add_field("image", a_data, filename=a_name, content_type="application/octet-stream")
                afd.add_field("type", "input")
                status, ares = await self.comfy_json("POST", "/upload/image", data=afd)
                if status != 200:
                    raise web.HTTPBadGateway(text="Не удалось передать звук в ComfyUI")
                tracks.append({"name": ares["name"], "at": float(x_.get("at") or 0), "a": float(x_.get("a") or 0),
                               "dur": float(x_.get("dur") or 0), "vol": float(x_.get("vol") or 0)})
            except (TypeError, ValueError):
                continue
        graph, stages = wf.montage_graph(names, sizes, cuts, timing, music, starts, mute, tracks, v_total or None)
        total = sum((cuts[n_] if cuts[n_] is not None else max(0.1, float(it.get("len") or 0) - starts[n_])) for n_, it in enumerate(items))
        meta = {
            "mode": "montage", "sub": f"{len(items)} клипов", "prompt": "", "aspect": items[0].get("aspect", ""), "q": "",
            "len": round(total, 1), "res": items[0].get("res", ""), "seed": 0}
        if project := studio_project_of(form):
            project["folder"] = self.studio_project_folder(project)
            tag_studio_outputs(graph, project, "Монтаж")
            meta["studio_project"] = project
        return await self.queue(graph, stages, meta, last_output=True)

    async def h_grain(self, req):
        """Film grain on ONE clip (a library clip or a file from the computer) as a job of its own: the frames of a clip are decoded
        in memory, so doing the clips one after another keeps memory free between them (all at once, in one graph, it does not fit)."""
        form, content, name, ref_bytes = {}, None, "", None
        async for part in await req.multipart():
            if part.name == "file":
                name = part.filename or ""
                content = bytes(await part.read())
            elif part.name == "ref_file":   # the colour reference clip, when it comes from the user's computer
                ref_bytes = bytes(await part.read())
            else:
                form[part.name] = (await part.text()).strip()

        def num(key, default, lo, hi):
            try:
                return min(hi, max(lo, float(form.get(key) or default)))
            except ValueError:
                return default
        strength = num("strength", 0.0, 0.0, 100.0) / 100
        look = {"bright": num("bright", 100.0, 0.0, 200.0) / 100, "contrast": num("contrast", 100.0, 0.0, 200.0) / 100,
                "sat": num("sat", 100.0, 0.0, 200.0) / 100,
                "temp": num("temp", 0.0, -100.0, 100.0), "tint": num("tint", 0.0, -100.0, 100.0),
                "black": num("black", 0.0, -100.0, 100.0), "white": num("white", 0.0, -100.0, 100.0), "lmid": num("lmid", 0.0, -100.0, 100.0)}   # levels: black point, white point (0..255), midtones shift   # temp: cold (-) .. warm (+); tint: green (-) .. magenta (+)
        want_match = form.get("match") == "1" and bool(form.get("match_id") or ref_bytes)
        look["match"] = num("ms", 100.0, 0.0, 100.0) / 100 if want_match else 0.0
        color_on = look["match"] > 0 or any(abs(look[k] - 1.0) > 0.005 for k in ("bright", "contrast", "sat")) or abs(look["temp"]) > 0.5 or abs(look["tint"]) > 0.5 or abs(look["black"]) > 0.5 or abs(look["white"]) > 0.5 or abs(look["lmid"]) > 0.5
        if strength <= 0 and not color_on:
            raise web.HTTPBadRequest(text="Зерно и цвет выключены")
        if self.rh():
            raise web.HTTPBadRequest(text="Зерно и цвет работают только с локальным ComfyUI.")
        need = []   # (node, what it is for, which pack has it)
        if strength > 0:
            need.append(("ImageNoiseAugmentation", "зерна плёнки", "ComfyUI-KJNodes"))
        if look["match"] > 0:
            need.append(("ColorMatch", "подгонки цвета", "ComfyUI-KJNodes"))
        if abs(look["bright"] - 1.0) > 0.005:
            need.append(("AdjustBrightness", "яркости", "ComfyUI (обновите его)"))
        if abs(look["contrast"] - 1.0) > 0.005:
            need.append(("AdjustContrast", "контраста", "ComfyUI (обновите его)"))
        if abs(look["sat"] - 1.0) > 0.005:
            need.append(("JWImageSaturation", "насыщенности", "comfyui-various"))
        if abs(look["black"]) > 0.5 or abs(look["white"]) > 0.5 or abs(look["lmid"]) > 0.5:
            need.append(("Image Levels Adjustment", "чёрной и белой точек", "was-node-suite-comfyui (WAS Node Suite)"))
        if abs(look["temp"]) > 0.5 or abs(look["tint"]) > 0.5:
            need.append(("ImageBlend", "температуры и оттенка", "ComfyUI (обновите его)"))
            need.append(("EmptyImage", "температуры и оттенка", "ComfyUI (обновите его)"))
        for node, what, pack in need:
            try:
                status, info = await self.comfy_json("GET", f"/object_info/{node}", timeout=aiohttp.ClientTimeout(total=15))
            except Exception:
                raise web.HTTPBadGateway(text="ComfyUI не отвечает. Проверьте, что он запущен.")
            if status != 200 or not isinstance(info, dict) or node not in info:
                raise web.HTTPBadRequest(text=f"Для {what} в вашем ComfyUI нужна нода {node} (пакет {pack}). "
                                              "Поставьте пакет (например, через ComfyUI Manager) или верните этот ползунок на исходное значение.")
        ref_name = None
        if look["match"] > 0:
            if ref_bytes is None:
                ref_item = self.library.get(form.get("match_id", ""))
                if not ref_item or ref_item.get("kind") == "image":
                    raise web.HTTPBadRequest(text="Клип-образец цвета не найден")
                ref_bytes = await self.item_bytes(ref_item)
            ref_name = f"h3s_cr_{uuid.uuid4().hex[:10]}.mp4"
            rfd = aiohttp.FormData()
            rfd.add_field("image", ref_bytes, filename=ref_name, content_type="video/mp4")
            rfd.add_field("type", "input")
            status, rres = await self.comfy_json("POST", "/upload/image", data=rfd)
            if status != 200:
                raise web.HTTPBadGateway(text="Не удалось передать клип-образец в ComfyUI")
            ref_name = rres["name"]
        item = {"kind": "video", "res": form.get("res", ""), "prompt": "", "aspect": ""}
        if content is None:
            item = self.library.get(form.get("id", ""))
            if not item or item.get("kind") == "image":
                raise web.HTTPBadRequest(text="Видео не найдено")
            content = await self.item_bytes(item)
            ext = item.get("ext") or "mp4"
        else:
            ext = Path(name).suffix.lstrip(".").lower()[:5] or "mp4"
        fname = f"h3s_g_{uuid.uuid4().hex[:10]}.{ext}"
        fd = aiohttp.FormData()
        fd.add_field("image", content, filename=fname, content_type="video/mp4")
        fd.add_field("type", "input")
        status, res = await self.comfy_json("POST", "/upload/image", data=fd)
        if status != 200:
            raise web.HTTPBadGateway(text="Не удалось передать клип в ComfyUI")
        graph, stages = wf.grain_graph(res["name"], strength, random.randrange(2 ** 31), look, ref_name)
        try:
            ln = float(item.get("len") or form.get("len") or 0)
        except ValueError:
            ln = 0.0
        return await self.queue(graph, stages, {
            "mode": "montage", "sub": ("Цвет и зерно" if color_on and strength > 0 else "Цвет" if color_on else "Зерно плёнки"), "prompt": (item.get("prompt") or name or "")[:100], "aspect": item.get("aspect", ""), "q": "",
            "len": ln, "res": item.get("res", ""), "seed": 0}, last_output=True)

    # ---------- 3D model from one picture: TripoSplat («Точно») and Trellis 2 («Чисто»); her two ComfyUI graphs in graphs3d/ ----------

    TD_DIR = "3D-модели"
    TD_FOLDERS = {"UNETLoader": "diffusion_models", "CLIPVisionLoader": "clip_vision", "VAELoader": "vae", "LoadBackgroundRemovalModel": "background_removal"}
    S_TOOLS_SHA = "7a3bc7f8acd2f495aac7e27d14fc2a51b703d2e2"   # sofiakholina-s_tools 1.0.1, read through before it was added (no network, no pip, no exec)
    S_TOOLS_ZIP = "https://codeload.github.com/sofiakholina/sofiakholina-s_tools/zip/" + S_TOOLS_SHA

    def td_dest(self):
        """The folder of the finished models: the one the user typed, else next to the ComfyUI results."""
        d = str(self.config.get("td_dir") or "").strip().strip('"')
        if d:
            return Path(d)
        out = getattr(self, "output_dir", None)
        return (Path(out) / "3D") if out else self.results_dir() / self.TD_DIR

    def td_staging(self):
        d = self.results_dir() / ".3d_tmp"
        d.mkdir(parents=True, exist_ok=True)
        return d

    async def td_check(self):
        """What is missing for each variant: nodes (class names) and model files. None for nodes when ComfyUI does not answer."""
        classes = sorted({c for v in wf.TD_NODES.values() for c in v})

        async def one(cls):
            try:
                status, d = await self.comfy_json("GET", f"/object_info/{cls}", timeout=aiohttp.ClientTimeout(total=15))
                return cls, status == 200 and isinstance(d, dict) and cls in d
            except Exception:
                return cls, None
        have = dict(await asyncio.gather(*(one(c) for c in classes)))
        out = {"online": all(v is not None for v in have.values()), "variants": {}, "models": {}}
        choices = {}
        for v in wf.TD_NODES:
            nodes = [c for c in wf.TD_NODES[v] if have.get(c) is False]
            lost, all_files = [], []
            for cls, field, name in wf.TD_MODELS[v]:
                if (cls, field) not in choices:
                    choices[(cls, field)] = await self.comfy_choices(cls, field, strict=True) if out["online"] else None
                base = name.split("/")[-1].lower()
                found = next((n for n in (choices[(cls, field)] or []) if n.replace(chr(92), "/").split("/")[-1].lower() == base), None)
                out["models"][base] = found or ""
                fl = wf.TD_FILES[base]
                record={"file": fl["file"], "folder": "models/"+self.TD_FOLDERS[cls]+"/3D", "sub": self.TD_FOLDERS[cls], "url": fl["url"], "page": fl["page"], "size": fl["size"], "found":found or '', "checked":choices[(cls,field)] is not None}
                all_files.append(record)
                if not found and record['checked']: lost.append(record)
            out["variants"][v] = {"nodes": nodes, "models": lost,'all_files':all_files}
        return out

    async def h_texture_info(self, _req):
        _, info = await texture3d.check(self, ROOT)
        return web.json_response(info)

    async def h_texture_prepare(self, req):
        return await texture3d.prepare(self, ROOT, req)

    async def h_texture_run(self, req):
        return await texture3d.run(self, ROOT, req)

    async def h_td_info(self, _req):
        c = await self.td_check()
        md, nd = await self.comfy_dirs()
        return web.json_response({"online": c["online"], "local": not self.rh(), "variants": c["variants"], "dest": str(self.td_dest()),
                                  "autosave": self.config.get("td_autosave", True), "nodes_dir": str(nd) if nd else "", "managed": self.config.get("engine") == "managed",
                                  "models_dir": str(md or ""),
                                  "s_tools_here": bool(nd and (nd / "s_tools").is_dir())})

    async def h_td_install(self, req):
        try:
            body = await req.json()
        except Exception:
            body = {}
        return await self.td_install_core(body)

    async def td_install_core(self, body):
        """Downloads the Save 3D node pack (s_tools) of one fixed, read-through version into custom_nodes. ComfyUI has to be restarted afterwards."""
        import zipfile
        import io
        nd = (await self.comfy_dirs(body.get("dir")))[1]
        if not nd:
            return web.json_response({"error": "Не нашла папку custom_nodes вашего ComfyUI. Укажите папку ComfyUI (где лежит custom_nodes)."}, status=400)
        if self.config.get("engine") != "managed":
            self.config.update(own_comfy_dir=str(nd.parent))
        target = nd / "s_tools"
        if target.exists():
            return web.json_response({"error": "Папка s_tools уже есть: " + str(target) + ". Перезапустите ComfyUI."}, status=409)
        try:
            async with self.session.get(self.S_TOOLS_ZIP, timeout=aiohttp.ClientTimeout(total=120)) as r:
                data = await r.read()
            if r.status != 200 or len(data) > 20_000_000:
                raise RuntimeError(f"GitHub ответил {r.status}")
        except Exception as e:
            return web.json_response({"error": f"Не удалось скачать ноды: {e}. Проверьте интернет и VPN."}, status=502)

        def unpack():
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = z.namelist()
                root = names[0].split("/")[0] + "/"
                tmp = nd / ("s_tools_tmp_" + uuid.uuid4().hex[:6])
                for n in names:
                    rel = n[len(root):]
                    if not rel or n.endswith("/"):
                        continue
                    dst = (tmp / rel).resolve()
                    if tmp.resolve() not in dst.parents:
                        raise RuntimeError("в архиве странный путь: " + n)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(z.read(n))
                if not (tmp / "__init__.py").is_file():
                    shutil.rmtree(tmp, ignore_errors=True)
                    raise RuntimeError("в архиве нет __init__.py")
                tmp.rename(target)
        try:
            await asyncio.to_thread(unpack)
        except Exception as e:
            return web.json_response({"error": f"Не удалось распаковать ноды: {e}"}, status=500)
        return web.json_response({"ok": True, "dir": str(target)})

    def td_models_root(self, raw=""):
        if self.config.get("engine") == "managed":
            return Path(self.config.get("install_dir") or "") / catalog.COMFY_DIRNAME / "ComfyUI" / "models"
        d = str(raw or self.config.get("ext_models_dir") or "").strip().strip('"')
        return Path(d) if d else None

    MODEL_SUBS = ("diffusion_models", "vae", "clip_vision", "checkpoints", "text_encoders", "loras", "latent_upscale_models")

    async def comfy_dirs(self, raw=""):
        """(models, custom_nodes) of the ComfyUI in use, None for what is not known. The user's own ComfyUI: the folder they chose (the ComfyUI
        folder, the portable folder or `models` itself), what was chosen before, else the folder of the ComfyUI that is running now."""
        if self.config.get("engine") == "managed":
            root = self.comfy_root()
            return (root / "ComfyUI" / "models", root / "ComfyUI" / "custom_nodes") if root else (None, None)
        is_models = lambda p: p.is_dir() and any((p / x).is_dir() for x in self.MODEL_SUBS)
        raw = str(raw or "").strip().strip('"')
        bases = [Path(raw)] if raw else []
        if raw and Path(raw).name.lower() in ("models", "custom_nodes"):
            bases.append(Path(raw).parent)
        models = next((c for b in bases for c in (b, b / "models", b / "ComfyUI" / "models") if is_models(c)), None)
        nodes = next((c for b in bases for c in (b / "custom_nodes", b / "ComfyUI" / "custom_nodes") if c.is_dir()), None)
        saved = str(self.config.get("ext_models_dir") or "").strip().strip('"')
        if not models and saved and is_models(Path(saved)):
            models = Path(saved)
        nodes = nodes or self.dlss_nodes_dir()
        if not models or not nodes:
            py = await self.running_comfy_python()
            base = py.parent.parent / "ComfyUI" if py else None
            if base and base.is_dir():
                models = models or (base / "models" if is_models(base / "models") else None)
                nodes = nodes or (base / "custom_nodes" if (base / "custom_nodes").is_dir() else None)
        if not models and nodes and is_models(nodes.parent / "models"):
            models = nodes.parent / "models"
        return models, nodes

    def file_roots(self, models=None):
        """The folders where an already downloaded model file is looked for: [(folder, kind, depth)]."""
        roots = []
        if models:
            roots.append((Path(models), "models", 8))
        for key, tail in (("ext_models_dir", ()), ("models_dir", ()), ("own_comfy_dir", ("ComfyUI", "models")), ("own_comfy_dir", ("models",))):
            raw = str(self.config.get(key) or "").strip().strip('"')
            if raw:
                roots.append((Path(raw, *tail), "models", 8))
        if self.config.get("install_dir"):
            roots.append((Path(self.config.get("install_dir")) / catalog.COMFY_DIRNAME / "ComfyUI" / "models", "models", 8))
        roots += [(Path.home() / "Downloads", "downloads", 2), (Path.home() / "Desktop", "downloads", 2)]
        return roots

    async def lora_folders(self, models):
        """Every folder this ComfyUI really reads LoRAs from (asked from ComfyUI itself, extra_model_paths.yaml included)."""
        out = []
        try:
            status, kinds = await self.comfy_json("GET", "/experiment/models", timeout=aiohttp.ClientTimeout(total=15))
            if status == 200:
                out = [Path(f) for k in kinds or [] if k.get("name") == "loras" for f in k.get("folders") or []]
        except Exception:
            pass
        if not out and models:
            out = [Path(models) / "loras"]
        return [p for p in out if p.is_dir()]

    async def extra_state(self, key, raw=""):
        """What is known about an additional file: does ComfyUI see it, where are copies of it, where it can be put."""
        info = extrafiles.FILES[key]
        try:
            status, la = await self.comfy_json("GET", "/models/loras", timeout=aiohttp.ClientTimeout(total=15))
            names = la if status == 200 and isinstance(la, list) else None
        except Exception:
            names = None
        if key == "draft":
            seen = [n for n in names or [] if re.search(r"dmad[_\-\s]?4[_\-\s]?step", n, re.I)]
        else:
            seen = [n for n in names or [] if catalog.is_action_dmad(n)]
        managed = self.config.get("engine") == "managed"
        models = (await self.comfy_dirs(""))[0]
        dirs = await self.lora_folders(models)
        if managed and models:
            dirs = [models / "loras"]
        counts = await asyncio.to_thread(extrafiles.count, dirs)
        best = dirs[counts.index(max(counts))] if dirs else None   # where the user already keeps LoRAs
        roots = [(d, "models", 6) for d in dirs] + self.file_roots(models)
        found = await asyncio.to_thread(extrafiles.find, key, roots)
        chosen = "" if managed else raw
        folder = extrafiles.folder_for(chosen, dirs) if chosen else (best / "MinimaxH3" if best else None)
        return {"online": names is not None, "seen": seen, "found": found, "name": info["name"], "size": info["size"], "download": bool(info["url"]),
                "managed": managed, "target": str(folder / info["name"]) if folder else "", "folder": str(folder) if folder else "",
                "dirs": [{"path": str(d), "put": str(d / "MinimaxH3"), "count": n, "best": d == best} for d, n in zip(dirs, counts)]}

    async def h_extra_file(self, req):
        key = req.query.get("key")
        if key not in extrafiles.FILES:
            raise web.HTTPBadRequest(text="Неизвестный файл")
        return web.json_response(await self.extra_state(key, str(req.query.get("dir") or "").strip()))

    async def h_extra_file_do(self, req):
        """«Скачать» or «Поставить в нужную папку» of an additional file. A file that is already on the computer is never downloaded again."""
        body = await req.json()
        key, action = body.get("key"), body.get("action")
        if key not in extrafiles.FILES or action not in ("download", "place"):
            raise web.HTTPBadRequest(text="Неизвестный файл")
        raw = str(body.get("dir") or "").strip().strip('"')
        d = await self.extra_state(key, raw)
        if d["seen"]:
            return web.json_response({"ok": True, "state": "seen", "text": "Этот файл уже есть, ComfyUI его видит: " + d["seen"][0]})
        if not d["target"]:
            return web.json_response({"need_dir": True, "error": "Нажмите «Другая папка» и выберите папку loras вашего ComfyUI."}, status=400)
        if action == "download" and not d["found"]:
            info = extrafiles.FILES[key]
            if not info["url"]:
                raise web.HTTPBadRequest(text="Этот файл скачивается только в браузере: нажмите «Открыть страницу скачивания».")
            files = [{"file": info["name"], "dest": d["target"], "url": info["url"], "size": info["size"]}]
            return await self.start_prepare("extra", "", files)
        if not d["found"]:
            raise web.HTTPNotFound(text="Не нашла этот файл ни в папках моделей, ни в «Загрузках», ни на рабочем столе. "
                                        "Если он скачивается, дождитесь окончания и нажмите ещё раз.")
        folders = [Path(x["path"]) for x in d["dirs"]]
        inside = None if raw else next((f for f in d["found"] if any(x in Path(f["path"]).parents for x in folders)), None)
        if inside:
            path, how = Path(inside["path"]), "there"
        else:
            src = d["found"][0]
            path = Path(d["target"])
            if src["size"] < extrafiles.FILES[key]["size"] * 0.995:   # a smaller variant keeps its own name
                path = path.with_name(extrafiles.clean_name(Path(src["path"]).name))
            if src["kind"] == "downloads" and not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                await asyncio.to_thread(shutil.move, src["path"], str(path))
                how = "move"
            else:
                how = await asyncio.to_thread(extrafiles.put, src["path"], path)
        after = await self.extra_state(key, raw)
        done = {"move": "Файл перенесён сюда", "link": "Файл подключён сюда (место на диске не занимает)", "copy": "Файл скопирован сюда",
                "there": "Файл уже лежит здесь"}[how]
        text = f"{done}: {path}. " + ("ComfyUI его видит." if after["seen"] else
                                      "ComfyUI его пока не видит: перезапустите ComfyUI. Если не поможет, ComfyUI не читает эту папку: выберите другую из списка.")
        return web.json_response({"ok": True, "state": "seen" if after["seen"] else "placed", "path": str(path), "text": text})

    async def start_prepare(self, page, raw, files, node_step=None):
        """Fetches the missing files of a page into the user's ComfyUI. files: dicts url, file, sub (folder in models), folder (subfolder inside it), size.
        node_step(custom_nodes) puts the missing nodes there; the built-in ComfyUI is then restarted, the user's own one the user restarts."""
        if self.rh():
            raise web.HTTPBadRequest(text="Это работает только с локальным ComfyUI.")
        if (getattr(self, "td_task", None) and not self.td_task.done()) or self.installer or getattr(self, "comfy_updating", False):
            raise web.HTTPConflict(text="Установка или обновление уже идёт. Дождитесь окончания.")
        if node_step and await self.comfy_busy():
            raise web.HTTPConflict(text="В ComfyUI сейчас идёт генерация. Дождитесь конца и нажмите ещё раз.")
        managed = self.config.get("engine") == "managed"
        models, nodes = await self.comfy_dirs(raw)
        if raw and not managed:
            selected=Path(str(raw).strip().strip('"')).resolve()
            def matches(p): return p and (p.resolve()==selected or selected in p.resolve().parents)
            if (files and not all(m.get('dest') for m in files) and not matches(models)) or (node_step and not matches(nodes)):
                return web.json_response({'need_dir':True,'error':'В выбранной папке не найдена нужная структура models/custom_nodes. Выберите правильную папку ComfyUI.'},status=400)
        ask = "Нужно один раз показать папку вашего ComfyUI (в ней лежат папки models и custom_nodes)."
        own_dest = bool(files) and all(m.get("dest") for m in files)   # the page chose the exact place itself
        if (files and not own_dest and (not models or not models.is_dir())) or (node_step and not nodes):
            return web.json_response({"need_dir": True, "error": ("В этой папке не нашлись models и custom_nodes. " if raw else "") + ask}, status=400)
        if not managed:
            if files and not own_dest:
                self.config.update(ext_models_dir=str(models))
            if nodes:
                self.config.update(own_comfy_dir=str(nodes.parent))
        total = sum(m["size"] for m in files)
        if files:
            where = Path(files[0]["dest"]) if own_dest else models
            free = shutil.disk_usage(next(p for p in (where, *where.parents) if p.is_dir())).free
            if free < total + 2 * 1024 ** 3:
                gb = lambda n: f"{n / 1024 ** 3:.1f}".replace(".", ",")
                raise web.HTTPBadRequest(text=f"На диске с папкой {where} мало места: нужно {gb(total)} ГБ и небольшой запас, свободно {gb(free)} ГБ.")
        inst = engine.Installer(ROOT, self.session, None)
        self.td_installer = inst

        async def emit(ev):
            await self.broadcast({"type": "td_dl", "page": page, "state": ev.get("state"), "label": ev.get("label"), "done": ev.get("overall_done"),
                                  "total": ev.get("overall_total"), "index": ev.get("index"), "count": ev.get("count"), "restart": ev.get("restart")})

        async def restart():
            await emit({"state": "running", "label": "Запускаю ComfyUI снова, чтобы он увидел новые ноды…"})
            self.start_managed()
            await self.watch_start()

        async def run():
            stopped, note = False, ""
            try:
                if node_step:
                    if managed and self.process:   # libraries cannot be replaced while ComfyUI holds them
                        await emit({"state": "running", "label": "Останавливаю ComfyUI на время установки…"})
                        stopped = True
                        await asyncio.to_thread(self.process.stop)
                    await emit({"state": "running", "label": "Ставлю нужные ноды…"})
                    note = await node_step(nodes, emit) or ""
                base = 0
                for i, m in enumerate(files):
                    dest = Path(m["dest"]) if m.get("dest") else models / m["sub"] / m.get("folder", "") / m["file"]

                    async def emit_overall(ev, base=base, idx=i, label=m["file"]):
                        if ev.get("done") is not None:
                            await emit({"state": "running", "overall_done": base + ev["done"], "overall_total": total, "index": idx + 1, "count": len(files), "label": label})
                    inst.emit = emit_overall
                    if not dest.exists():
                        have = await asyncio.to_thread(extrafiles.find_same, self.file_roots(models), m["file"], m["size"])
                        if have:
                            await emit({"state": "running", "label": f"{m['file']} у вас уже есть ({have.parent}), заново не скачиваю…"})
                            await asyncio.to_thread(extrafiles.put, have, dest)
                    await inst.download(m["url"], dest, "td", m["file"], m["size"])
                    base += m["size"]
                if node_step and managed:
                    stopped = False
                    await restart()
                    await emit({"state": "done", "label": ("Готово: скачано и установлено. " + note).strip()})
                elif node_step:
                    await emit({"state": "done", "restart": True, "label": ("Установлено. Остался один шаг: закройте ваш ComfyUI, запустите его снова и нажмите «Проверить снова». " + note).strip()})
                else:
                    await emit({"state": "done", "label": "Готово: скачано."})
            except engine.Cancelled:
                await emit({"state": "error", "label": "Скачивание остановлено. Скачанное сохранено: нажмите кнопку снова, и оно продолжится."})
            except Exception as ex:
                self.note_error(f"Установка ({page}): {ex}"[:600])
                await emit({"state": "error", "label": str(ex)[:600]})
            finally:
                if stopped:   # the install failed or was stopped: ComfyUI must not stay switched off
                    try:
                        self.start_managed()
                        await self.watch_start()
                    except Exception as ex:
                        print(f"ComfyUI restart after install: {type(ex).__name__}: {ex}", file=sys.stderr)
        self.td_page = page
        self.td_task = asyncio.create_task(run())
        return web.json_response({"ok": True, "count": len(files), "size": total, "nodes": bool(node_step)})

    async def h_td_prepare(self, req):
        """One button: the Save 3D nodes (when missing) and the model files of the chosen variant."""
        body = await req.json()
        variant = body.get("variant") if body.get("variant") in ("triposplat", "trellis") else "triposplat"
        c = await self.td_check()
        if not c["online"]:
            raise web.HTTPBadGateway(text="ComfyUI не отвечает. Запустите его и повторите.")
        v = c["variants"][variant]

        save_nodes = self.td_save_nodes
        need_nodes = any(n in ("SSave3D", "SMeshClay") for n in v["nodes"])
        files = [dict(m, folder="3D") for m in v["models"]]
        return await self.start_prepare("td", body.get("dir"), files, save_nodes if need_nodes else None)

    async def td_save_nodes(self, nodes, _emit=None):
        if (nodes / "s_tools").exists():
            return
        resp = await self.td_install_core({"dir": str(nodes.parent)})
        if resp.status >= 400 and resp.status != 409:
            raise RuntimeError(json.loads(resp.text).get("error", "не удалось поставить ноды"))

    async def comfy_busy(self):
        try:
            status, q = await self.comfy_json("GET", "/queue", timeout=aiohttp.ClientTimeout(total=10))
        except Exception:
            return False
        return status == 200 and isinstance(q, dict) and bool(q.get("queue_running") or q.get("queue_pending"))

    async def comfy_python(self, nodes):
        """(python.exe, environment) of the ComfyUI that owns custom_nodes, to install libraries into it."""
        if self.config.get("engine") == "managed":
            root = self.comfy_root()
            return (root / "python_embeded" / "python.exe", engine.local_env(root)) if root else (None, None)
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONHOME", "PYTHONPATH")}
        py = nodepacks.python_near(nodes) or await self.running_comfy_python()
        if not py:
            saved = Path(str(self.config.get("own_comfy_python") or ""))
            py = saved if saved.name.lower() == "python.exe" and saved.is_file() else None
        elif str(py) != self.config.get("own_comfy_python"):
            self.config.update(own_comfy_python=str(py))
        return py, env

    def pack_step(self, keys):
        """The node_step of start_prepare: the program's own nodes («own») and the outside packs."""
        async def step(nodes_dir, emit):
            notes = []
            if "own" in keys:
                await asyncio.to_thread(self.icons_copy_nodes, nodes_dir)
            for key in (k for k in keys if k in nodepacks.PACKS):
                py, env = await self.comfy_python(nodes_dir)

                async def progress(label, done=None, total=None):
                    if self.td_installer.cancelled:
                        raise engine.Cancelled()
                    if done is not None and total:
                        label = f"{label}: {done / 1048576:.0f} из {total / 1048576:.0f} МБ"
                    await emit({"state": "running", "label": label})
                note = await nodepacks.install(key, nodes_dir, py, self.td_installer, env, progress)
                if note:
                    notes.append(note)
            return " ".join(notes)
        return step

    async def h_prepare_location(self, req):
        body=await req.json();raw=str(body.get('dir') or '').strip().strip('"')
        if self.rh() or urllib.parse.urlparse(self.comfy).hostname not in ('127.0.0.1','localhost','::1'):
            raise web.HTTPBadRequest(text='Подключите локальный ComfyUI.')
        models,nodes=await self.comfy_dirs(raw)
        if raw and self.config.get('engine')!='managed':
            selected=Path(raw).resolve()
            def match(p): return p if p and (p.resolve()==selected or selected in p.resolve().parents) else None
            models,nodes=match(models),match(nodes)
        if body.get('open'):
            target=nodes if body.get('kind')=='node' else models
            if not target or not target.is_dir(): raise web.HTTPBadRequest(text='Папка не найдена.')
            subprocess.Popen(['explorer',str(target)])
        return web.json_response({'models':str(models or ''),'nodes':str(nodes or '')})

    async def h_prepare_item(self, req):
        """The «Скачать» button of ONE missing thing of a page: a node pack, the program's nodes, or model files."""
        body = await req.json()
        page = body.get("page") if body.get("page") in ("icons", "td") else "icons"
        item = str(body.get("item") or "")
        raw = str(body.get("dir") or "").strip().strip('"')
        files, step = [], None
        if page == "icons" and (item == "own" or item in nodepacks.PACKS):
            step = self.pack_step([item])
        elif page == "td" and item == "stools":
            step = self.td_save_nodes
        elif page == "icons" and item == "rmbgmodel":
            files = self.rmbg_model_files((await self.comfy_dirs(raw))[0])
        elif item.startswith("file:"):
            if page == "icons":
                files = [f for _g, _c, _f, f in self.icon_files() if f["file"] == item[5:]]
            else:
                c = await self.td_check()
                files = [dict(m, folder="3D") for v in c["variants"].values() for m in v["models"] if m["file"] == item[5:]][:1]
        if not step and not files:
            raise web.HTTPBadRequest(text="Это уже установлено. Нажмите «Проверить снова».")
        if raw and self.config.get("engine") != "managed":   # the folder the user chose must really be the one that gets used
            models, nodes = await self.comfy_dirs(raw)
            target, chosen = (nodes if step else models), Path(raw)
            if not target or not (target == chosen or chosen in target.parents):
                what = "папка custom_nodes" if step else "папка models (в ней должны быть папки вроде vae, loras, diffusion_models)"
                return web.json_response({"need_dir": True, "error": f"В выбранном месте не нашлась {what}. Выберите её или папку ComfyUI."}, status=400)
        return await self.start_prepare(page, raw, files, step)

    def rmbg_model_files(self, models):
        """Model files of the RMBG node that are not in <models>/RMBG/RMBG-2.0 yet (the node also fetches them itself on first use)."""
        if not models:
            return []
        out = []
        for name, size in (("config.json", 1000), ("BiRefNet_config.py", 1000), ("birefnet.py", 90000), ("model.safetensors", 884878856)):
            if not (models / "RMBG" / "RMBG-2.0" / name).is_file():
                out.append({"file": name, "sub": "RMBG", "folder": "RMBG-2.0", "size": size,
                            "url": "https://huggingface.co/1038lab/RMBG-2.0/resolve/main/" + name})
        return out

    async def h_comfy_update_own(self, req):
        """«Обновить ComfyUI» on a page card. The built-in one: the usual update. The user's own portable ComfyUI: its own
        update_comfyui.bat, only while that ComfyUI is closed."""
        if self.config.get("engine") == "managed":
            return await self.h_comfy_update(req)
        body = await req.json()
        if self.installer or getattr(self, "comfy_updating", False) or (getattr(self, "td_task", None) and not self.td_task.done()):
            return web.json_response({"error": "Сейчас идёт установка или обновление. Дождитесь конца."}, status=409)
        py = await self.running_comfy_python()
        if py:
            self.config.update(own_comfy_python=str(py))
        raw = str(body.get("dir") or "").strip().strip('"')
        saved_py = str(self.config.get("own_comfy_python") or "")
        own = str(self.config.get("own_comfy_dir") or "")
        if raw:
            bases = [Path(raw), Path(raw).parent]
        else:
            bases = ([Path(saved_py).parent.parent] if saved_py else []) + ([Path(own), Path(own).parent] if own else [])
        root = next((b for b in bases if (b / "update" / "update_comfyui.bat").is_file() and (b / "python_embeded" / "python.exe").is_file()), None)
        if not root:
            return web.json_response({"need_dir": True, "error": "Не нашла файл обновления. Выберите папку вашего ComfyUI_windows_portable (в ней лежат папки update и python_embeded)."}, status=400)
        try:
            status, _ = await self.comfy_json("GET", "/system_stats", timeout=aiohttp.ClientTimeout(total=6))
        except Exception:
            status = 0
        if status == 200:
            return web.json_response({"error": f"Сначала закройте ваш ComfyUI (чёрное окно), потом нажмите «Обновить ComfyUI» ещё раз. Будет обновлён ComfyUI в папке {root}"}, status=409)
        self.comfy_updating = True
        try:
            def run():
                env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONHOME", "PYTHONPATH")}
                p = subprocess.run(["cmd", "/c", str(root / "update" / "update_comfyui.bat"), "nopause"], cwd=root / "update", capture_output=True, stdin=subprocess.DEVNULL,
                                   timeout=1200, creationflags=engine.CREATE_NO_WINDOW, env=env)
                return p.returncode, (p.stdout or b"").decode("cp866", "replace") + (p.stderr or b"").decode("cp866", "replace")
            try:
                code, out = await asyncio.to_thread(run)
            except Exception as e:
                code, out = -1, f"{type(e).__name__}: {e}"
        finally:
            self.comfy_updating = False
        if code != 0:
            self.note_error("Обновление своего ComfyUI: " + out[-400:])
            return web.json_response({"error": "Обновление не получилось: " + out[-300:]}, status=500)
        return web.json_response({"ok": True, "own": True, "dir": str(root)})

    async def h_td_prepare_cancel(self, _req):
        inst = getattr(self, "td_installer", None)
        if inst:
            inst.cancelled = True
        return web.json_response({"ok": True})

    async def h_td_run(self, req):
        form, content, fname = {}, None, ""
        async for part in await req.multipart():
            if part.name == "file":
                fname = part.filename or ""
                content = bytes(await part.read())
            else:
                form[part.name] = (await part.text()).strip()
        if self.rh():
            raise web.HTTPBadRequest(text="3D работает только с локальным ComfyUI (не с облаком RunningHub).")
        variant = form.get("variant") if form.get("variant") in ("triposplat", "trellis") else "triposplat"
        if not content:
            raise web.HTTPBadRequest(text="Добавьте картинку персонажа.")
        c = await self.td_check()
        if not c["online"]:
            raise web.HTTPBadGateway(text="ComfyUI не отвечает. Проверьте, что он запущен.")
        v = c["variants"][variant]
        if v["nodes"]:
            if any(n in ("SSave3D", "SMeshClay") for n in v["nodes"]):
                raise web.HTTPBadRequest(text="Нет нод сохранения 3D (s_tools). Нажмите «Установить ноды» на странице и перезапустите ComfyUI.")
            raise web.HTTPBadRequest(text="В вашем ComfyUI нет нод: " + ", ".join(v["nodes"]) + ". Обновите ComfyUI до версии 0.45 или новее (Настройки, блок «Движок»).")
        if v["models"]:
            raise web.HTTPBadRequest(text="ComfyUI не видит файлы моделей для 3D: " + "; ".join(f"{m['file']} (папка {m['folder']})" for m in v["models"])
                                     + ". Что делать: на этой странице вверху нажмите кнопку скачивания моделей (или положите файлы в указанные папки), затем перезапустите ComfyUI и повторите.")
        try:
            faces = int(min(1000000, max(5000, float(form.get("faces") or 200000))))
            seed = int(form.get("seed") or 0) or random.randrange(2 ** 40)
        except ValueError:
            raise web.HTTPBadRequest(text="Неверное число")
        fmt = form.get("format") if form.get("format") in ("glb", "fbx", "obj") else "glb"
        autosave = form.get("autosave") != "0"
        self.config.update(td_autosave=autosave)
        folder = form.get("folder", "").strip().strip('"')
        if autosave:
            if folder:
                self.config.update(td_dir=folder)
            dest = self.td_dest()
            try:
                dest.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise web.HTTPBadRequest(text=f"Не могу создать папку {dest}: {e}")
        else:
            dest = self.td_staging()
        for old in self.td_staging().iterdir():   # leftovers of earlier runs (viewer files, models that were never saved)
            try:
                if old.is_file() and old.stat().st_mtime < datetime.now().timestamp() - 86400:
                    old.unlink()
            except OSError:
                pass
        name = re.sub(r"[^\w\-]+", "_", form.get("name") or Path(fname).stem or "model", flags=re.UNICODE).strip("_")[:40] or "model"
        ext = Path(fname).suffix.lstrip(".").lower()[:5] or "png"
        run = uuid.uuid4().hex[:8]
        fd = aiohttp.FormData()
        fd.add_field("image", content, filename=f"h3s_3d_{run}.{ext}", content_type="application/octet-stream")
        fd.add_field("type", "input")
        status, res = await self.comfy_json("POST", "/upload/image", data=fd)
        if status != 200:
            raise web.HTTPBadGateway(text="Не удалось передать картинку в ComfyUI")
        try:
            base = json.loads((ROOT / "graphs3d" / f"{variant}.json").read_text(encoding="utf-8"))
        except Exception:
            raise web.HTTPBadGateway(text=f"В программе нет файла графа {variant}.json")
        graph, stages = wf.td_api_graph(base, {"variant": variant, "image": res["name"], "seed": seed, "faces": faces, "format": fmt, "folder": str(dest),
                                               "name": name + ("" if autosave else "_" + run), "nobg": form.get("nobg") != "0", "models": c["models"],
                                               "preview_dir": str(self.td_staging())})
        td = {"run": run, "autosave": autosave, "dest": str(dest), "format": fmt, "variant": variant, "seed": seed}
        sub = {"triposplat": "3D · Точно (TripoSplat)", "trellis": "3D · Чисто (Trellis)"}[variant]
        try:
            return await self.queue(graph, stages, {"mode": "td", "sub": sub, "prompt": name, "aspect": "", "q": "", "len": 0.0, "res": "", "seed": seed, "td": td})
        except web.HTTPException as e:   # ComfyUI refused the graph: the reason goes to the screen with a plain explanation
            if e.text:
                raise type(e)(text=errorhelp.explain(e.text))
            raise

    async def finish_td(self, job, outputs):
        pid = job["prompt_id"]
        td = job["meta"]["td"]
        paths = [p for out in outputs.values() for p in (out.get("text") or []) if isinstance(p, str) and p.lower().endswith((".glb", ".fbx", ".obj"))]
        files, preview = [], ""
        for p in paths:
            f = Path(p)
            if not f.is_file():
                continue
            if "_pv_" in f.name and f.parent == self.td_staging():
                preview = f.name
            else:
                files.append({"name": f.name, "path": str(f), "size": f.stat().st_size})
        if not files:
            self.note_error("3D: ComfyUI закончил работу, но файл модели не появился")
            await self.broadcast({"type": "error", "prompt_id": pid, "message": "3D: ComfyUI закончил работу, но файл модели не появился. Проверьте, что ноды s_tools на месте, и повторите."})
            return
        if td.get("variant") == "texture":
            await texture3d.finish(self, td, outputs, files)
            preview = td["preview"]
        await self.broadcast({"type": "done", "prompt_id": pid, "items": [], "td": {**td, "files": files, "preview": preview}})

    async def h_td_file(self, req):
        """A model made with autosave off: the browser saves it where the user chooses."""
        name = Path(req.query.get("name", "")).name
        p = self.td_staging() / name
        if not name or not p.is_file():
            raise web.HTTPNotFound(text="Файл не найден: модель удалена или программа перезапускалась")
        if req.query.get("inline"):
            return web.FileResponse(p, headers={"Cache-Control": "no-store"})
        return web.FileResponse(p, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    TD_LIBRARY_EXTS = {".glb", ".fbx", ".obj", ".mtl", ".png"}

    async def h_td_library(self, _req):
        root = self.td_dest()

        def entries():
            files = []
            for folder in [root, *root.glob("Textures_*")]:
                if not folder.is_dir() or folder.is_symlink() or not folder.resolve().is_relative_to(root.resolve()):
                    continue
                for path in folder.iterdir():
                    if path.suffix.lower() not in self.TD_LIBRARY_EXTS or path.is_symlink() or not path.is_file():
                        continue
                    if path.suffix.lower() == ".png" and folder == root:
                        continue
                    stat = path.stat()
                    files.append({"name": path.name, "path": path.relative_to(root).as_posix(),
                                  "date": stat.st_mtime, "size": stat.st_size})
            return sorted(files, key=lambda item: item["date"], reverse=True)

        return web.json_response(await asyncio.to_thread(entries))

    async def h_td_library_file(self, req):
        root = self.td_dest().resolve()
        rel = Path(req.query.get("name", ""))
        path = (root / rel).resolve()
        if (rel.anchor or ".." in rel.parts or not path.is_relative_to(root)
                or len(rel.parts) not in (1, 2)
                or (len(rel.parts) == 2 and not rel.parts[0].startswith("Textures_"))
                or path.suffix.lower() not in self.TD_LIBRARY_EXTS
                or (path.suffix.lower() == ".png" and len(rel.parts) == 1) or not path.is_file()):
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def h_vendor(self, req):
        name = req.match_info["name"]
        if name not in ("three-viewer.js",):
            raise web.HTTPNotFound()
        return web.FileResponse(UI_DIR / "vendor" / name, headers={"Content-Type": "text/javascript"})

    async def h_td_save_to(self, req):
        """Moves a model made with autosave off to a folder the user typed (when the browser cannot ask where to save)."""
        body = await req.json()
        name = Path(str(body.get("name") or "")).name
        src = self.td_staging() / name
        if not name or not src.is_file():
            raise web.HTTPNotFound(text="Файл не найден")
        dest = Path(str(body.get("folder") or "").strip().strip('"')) if body.get("folder") else self.td_dest()
        try:
            dest.mkdir(parents=True, exist_ok=True)
            clean = re.sub(r"_[0-9a-f]{8}(_\d+\.\w+)$", lambda m: m.group(1), name)
            target, n = dest / clean, 1
            while target.exists():
                n += 1
                target = dest / f"{Path(clean).stem}_{n}{Path(clean).suffix}"
            shutil.copyfile(src, target)
        except OSError as e:
            raise web.HTTPBadRequest(text=f"Не удалось сохранить: {e}")
        return web.json_response({"ok": True, "path": str(target), "folder": str(dest)})

    async def h_td_open(self, req):
        body = await req.json()
        p = Path(str(body.get("path") or ""))
        bases = [self.td_dest().resolve(), self.td_staging().resolve(), self.results_dir().resolve()] + ([Path(self.output_dir).resolve()] if getattr(self, "output_dir", None) else [])
        try:
            r = p.resolve()
            ok = any(r == b or b in r.parents for b in bases)
        except OSError:
            ok = False
        if not ok or not p.exists():
            raise web.HTTPBadRequest(text="Папка не найдена")
        os.startfile(str(p if p.is_dir() else p.parent))
        return web.json_response({"ok": True})

    # ---------- animated icons: a video -> transparent frames (PNG), sprite sheet, animated WEBP, Telegram WebM ----------

    ICONS_DIR = "Анимированные иконки"
    ICON_NODE_FILES = ("loop_cleanup.py", "telegram_sticker_webm.py")   # the program's own two nodes: they are copied into custom_nodes

    ICON_OWN = ("LoopCleanup", "TelegramStickerWebM")
    ICON_IMAGE_NODES = {"fl2va": "105:6", "fl2v_lora": "105:121", "text_encoder": "105:13",
                        "video_vae": "105:11", "audio_vae": "105:24"}
    ICON_MOTION_LOADERS = {"lipsync_unet": ("UNETLoader", "unet_name"),
                           "ref2v_turbo_lora": ("LoraLoaderModelOnly", "lora_name"),
                           "text_encoder": ("CLIPLoader", "clip_name"),
                           "video_vae": ("VAELoader", "vae_name"), "audio_vae": ("VAELoader", "vae_name")}

    def icon_model_picks(self, profile):
        return (self.config.get("icon_model_picks") or {}).get(profile) or {}

    @staticmethod
    def icon_model_fits(role, name):
        filename = name.replace(chr(92), "/").rsplit("/", 1)[-1].lower()
        family = catalog.model_family(filename)
        if role in ("fl2va", "fl2v_lora"):
            return family == "fast" and (role == "fl2va" or "turbo" in filename or "lora" in filename)
        if role in ("lipsync_unet", "ref2v_turbo_lora"):
            return family == "ref2" and (role == "lipsync_unet" or "turbo" in filename)
        return "h3" in filename and catalog.looks_right(role, filename)

    async def h_icons_models(self, req):
        if self.rh():
            raise web.HTTPBadRequest(text="Эти модели выбираются для локального ComfyUI.")
        body = await req.json() if req.method == "POST" else req.query
        profile, role = body.get("profile"), body.get("role")
        if profile in ("image", "telegram"):
            loaders = {f["role"]: (cls, field) for _, cls, field, f in self.icon_files()}
        elif profile == "motion":
            loaders = self.ICON_MOTION_LOADERS
        else:
            raise web.HTTPBadRequest(text="Неизвестный режим 2D Animation.")
        if role not in loaders:
            raise web.HTTPBadRequest(text="Этот компонент в данном режиме заменить нельзя.")
        name = body.get("name", "")
        if not isinstance(name, str):
            raise web.HTTPBadRequest(text="Нужно указать имя файла.")
        if req.method == "GET" or name:
            cls, field = loaders[role]
            available = await self.comfy_choices(cls, field, strict=True)
            if available is None:
                raise web.HTTPServiceUnavailable(text="Не удалось получить список файлов от ComfyUI.")
            files = sorted({file for file in available if self.icon_model_fits(role, file)}, key=str.casefold)
            if req.method == "GET":
                return web.json_response({"files": files})
            if name not in files:
                raise web.HTTPBadRequest(text="Этот файл не найден в списке подходящих моделей ComfyUI.")
        all_picks = dict(self.config.get("icon_model_picks") or {})
        picks = dict(all_picks.get(profile) or {})
        if name:
            picks[role] = name
        else:
            picks.pop(role, None)
        all_picks[profile] = picks
        self.config.update(icon_model_picks=all_picks)
        return web.json_response({"ok": True})

    async def icons_nodes(self):
        """True / False for each node the page needs; None when ComfyUI does not answer."""
        out = {}
        for cls in ("RMBG", "MatAnyone2", "LoopCleanup", "TelegramStickerWebM", "ImageBlur", "GrowMask",
                    "JoinImageWithAlpha", "SplitImageWithAlpha", "ImageInvert", "LoadVideo",
                    "MiniMaxH3ImageToVideo", "MiniMaxH3ReferenceToVideo", "VHS_LoadVideo"):
            try:
                status, d = await self.comfy_json("GET", f"/object_info/{cls}", timeout=aiohttp.ClientTimeout(total=15))
                out[cls] = status == 200 and isinstance(d, dict) and cls in d
            except Exception:
                out[cls] = None
        return out

    def icon_files(self):
        """The model files of «picture -> video» on this page: (group, loader node, its field, description)."""
        hf = "https://huggingface.co/{}/resolve/main/{}"
        out = [("video", "UNETLoader", "unet_name", {"role": "fl2va", "file": wf.ICON_UNET, "sub": "diffusion_models", "folder": "MinimaxH3",
                "url": hf.format("Comfy-Org/MiniMax-H3", "diffusion_models/" + wf.ICON_UNET), "size": 20970379616,
                "what": "Основная модель · MiniMax H3 FL2VA"}),
               ("video", "LoraLoaderModelOnly", "lora_name", {"role": "fl2v_lora", "file": wf.ICON_LORA, "sub": "loras", "folder": "MinimaxH3",
                "url": hf.format("lightx2v/Minimax-h3-Turbo", wf.ICON_LORA), "size": 1956193000, "what": "Ускоритель · LoRA FL2V"})]
        for role, cls, field, what in (("text_encoder", "CLIPLoader", "clip_name", "Кодировщик текста"), ("video_vae", "VAELoader", "vae_name", "VAE видео"),
                                       ("audio_vae", "VAELoader", "vae_name", "VAE звука")):
            m = next(iter(catalog.VARIANTS[role].values()))
            out.append(("video", cls, field, {"role": role, "file": m["file"], "sub": m["category"], "folder": "MinimaxH3", "url": m["url"], "size": m["size"], "what": what}))
        return out

    async def icons_check(self, profile="image"):
        nodes = await self.icons_nodes()
        online = all(v is not None for v in nodes.values())
        files, choices = [], {}
        picks = self.icon_model_picks(profile)
        for group, cls, field, f in self.icon_files():
            have = None
            if online:
                if (cls, field) not in choices:
                    choices[(cls, field)] = await self.comfy_choices(cls, field, strict=True)
                have = choices[(cls, field)]
            picked = picks.get(f["role"], "")
            if picked:
                found = picked if picked in (have or []) else ""
            else:
                expected = f'{f["folder"]}/{f["file"]}'.lower()
                found = next((n for n in (have or []) if n.replace(chr(92), "/").lower() == expected), "")
                if not found:
                    found = next((n for n in (have or []) if n.replace(chr(92), "/").rsplit("/", 1)[-1].lower() == f["file"].lower()), "")
                if f.get("role") == "audio_vae":
                    found = next((n for n in (have or []) if n.replace(chr(92), "/").split("/")[-1].lower()
                                  == "minimax_h3_audio_vae_fp32.safetensors"), found)
            files.append(dict(f, group=group, found=found, picked=picked, missing=have is not None and not found))
        return nodes, online, files

    async def h_icons_info(self, req):
        nodes, online, files = await self.icons_check("telegram" if req.query.get("telegram") == "1" else "image")
        md, nd = (None, None) if self.rh() else await self.comfy_dirs()
        py = (await self.comfy_python(nd))[0] if nd else None
        managed = self.config.get("engine") == "managed"
        packs = {}
        for key, p in nodepacks.PACKS.items():
            folder = nodepacks.find_pack(nd, key) if nd else None
            lost = [w["file"] for w in p["weights"] if folder and not (folder / w["sub"] / w["file"]).is_file()]
            packs[key] = {"loaded": bool(nodes.get(p["cls"])), "folder": str(folder) if folder else "", "weights": lost}
        rmbg_model = self.rmbg_model_files(md) if managed else []
        motion_files = []
        choice = self.choice()
        missing = {model["role"] for model in self.missing}
        motion_picks = self.icon_model_picks("motion")
        for role in catalog.MODE_ROLES["refs"]:
            entry = catalog.model_entry(role, choice[role])
            picked = motion_picks.get(role, "")
            found = self.model_names.get(role, "") if online and role not in missing else ""
            absent = online and role in missing
            if picked and online:
                choices = await self.comfy_choices(*self.ICON_MOTION_LOADERS[role], strict=True)
                found = picked if picked in (choices or []) else ""
                absent = choices is not None and not found
            motion_files.append({"role": role, "what": entry["title"], "file": entry["file"], "url": entry["url"],
                                 "found": found, "picked": picked, "missing": absent, "sub":entry["category"], "size":entry["size"], "folder":catalog.SUB})
        return web.json_response({"packs": packs, "rmbg_model": sum(f["size"] for f in rmbg_model), "models_dir": str(md) if md else "",
                                  "nodes_dir": str(nd) if nd else "", "python": str(py) if py else "", "nodes": nodes, "comfy": online,
                                  "local": not self.rh(), "files": files, "motion_files": motion_files, "managed": managed,
                                  "dir": self.config.get("results_dir") or str(self.default_results_dir())})

    def icons_copy_nodes(self, nodes_dir):
        """The program's own nodes (LoopCleanup and TelegramStickerWebM) go into custom_nodes."""
        for fn in self.ICON_NODE_FILES:
            src = ROOT / "icon_nodes" / fn
            if not src.is_file():
                raise RuntimeError(f"В программе нет файла {fn}.")
            shutil.copyfile(src, nodes_dir / fn)

    async def h_icons_prepare(self, req):
        """One button: the program's nodes and every model file the chosen source needs."""
        body = await req.json()
        nodes, online, files = await self.icons_check("telegram" if body.get("telegram") else "image")
        if not online:
            raise web.HTTPBadGateway(text="ComfyUI не отвечает. Запустите его и повторите.")
        groups = {"video"} if body.get("src") == "image" else set()
        lost = [f for f in files if f["missing"] and not f["picked"] and f["group"] in groups]
        keys = ["own"] if any(not nodes.get(c) for c in self.ICON_OWN) else []
        md, nd = await self.comfy_dirs(body.get("dir"))
        for key, p in nodepacks.PACKS.items():
            if body.get("src") == "cut" and key != "rmbg":   # one picture: only the cut-out node
                continue
            folder = nodepacks.find_pack(nd, key) if nd else None
            if not nodes.get(p["cls"]) or (folder and any(not (folder / w["sub"] / w["file"]).is_file() for w in p["weights"])):
                keys.append(key)
        if self.config.get("engine") == "managed":
            lost += self.rmbg_model_files(md)
        if not lost and not keys:
            raise web.HTTPBadRequest(text="Всё нужное уже установлено.")
        return await self.start_prepare("icons", body.get("dir"), lost, self.pack_step(keys) if keys else None)

    def _resolve_icons_dir(self, path_str):
        p = Path(str(path_str or ""))
        bases = [(self.results_dir() / self.ICONS_DIR).resolve()] + ([Path(self.output_dir).resolve()] if getattr(self, "output_dir", None) else [])
        try:
            ok = any(p.resolve() == b or b in p.resolve().parents for b in bases)
        except OSError:
            ok = False
        if not ok or not p.exists():
            return None
        return p.resolve()

    async def h_icons_open(self, req):
        body = await req.json()
        p = self._resolve_icons_dir(body.get("path"))
        if not p:
            raise web.HTTPBadRequest(text="Папка не найдена")
        os.startfile(str(p))
        return web.json_response({"ok": True})

    async def h_icons_frame(self, req):
        dest = self._resolve_icons_dir(req.query.get("folder"))
        fname = str(req.query.get("file") or "")
        if not dest or not fname or "/" in fname or "\\" in fname or ".." in fname or not fname.lower().endswith(".png"):
            raise web.HTTPNotFound()
        target = (dest / "кадры" / fname).resolve()
        if not target.is_file() or (dest / "кадры").resolve() not in target.parents:
            raise web.HTTPNotFound()
        return web.FileResponse(target, headers={"Cache-Control": "no-store"})

    async def h_icons_frames(self, req):
        body = await req.json()
        dest = self._resolve_icons_dir(body.get("folder"))
        if not dest:
            raise web.HTTPBadRequest(text="Папка результатов не найдена")
        frames_dir = dest / "кадры"
        if not frames_dir.is_dir():
            raise web.HTTPBadRequest(text="В этой папке нет сохранённых PNG-кадров")
        files = sorted((p for p in frames_dir.iterdir() if p.is_file() and p.suffix.lower() == ".png"), key=lambda p: p.name)
        smart_indices = []
        if body.get("smart") and files:
            count = int(body.get("count") or 0)
            loop = bool(body.get("loop", True))
            idx0 = await asyncio.to_thread(iconpost.smart_select_indices, files, count, loop)
            smart_indices = [i + 1 for i in idx0]
        return web.json_response({
            "folder": str(dest),
            "frames": [{"index": i, "filename": p.name, "url": f"/api/icons/frame?folder={urllib.parse.quote(str(dest))}&file={urllib.parse.quote(p.name)}"}
                       for i, p in enumerate(files, 1)],
            "smart_indices": smart_indices,
        })

    async def h_icons_rebuild_sprite(self, req):
        body = await req.json()
        dest = self._resolve_icons_dir(body.get("folder"))
        if not dest:
            raise web.HTTPBadRequest(text="Папка результатов не найдена")
        frames_dir = dest / "кадры"
        if not frames_dir.is_dir():
            raise web.HTTPBadRequest(text="В этой папке нет сохранённых PNG-кадры")
        all_files = sorted((p for p in frames_dir.iterdir() if p.is_file() and p.suffix.lower() == ".png"), key=lambda p: p.name)
        if not all_files:
            raise web.HTTPBadRequest(text="Кадры PNG не найдены")
        raw_sel = body.get("selected") or []
        chosen_paths = []
        for idx in raw_sel:
            try:
                i = int(idx)
            except (TypeError, ValueError):
                continue
            if 1 <= i <= len(all_files):
                chosen_paths.append(all_files[i - 1])
        if not chosen_paths:
            raise web.HTTPBadRequest(text="Отметьте хотя бы один кадр")
        ff = self.ffmpeg()
        if not ff:
            raise web.HTTPBadRequest(text="Спрайт-лист не собран: в программе нет ffmpeg")
        name = re.sub(r"[^\w\-]+", "_", str(body.get("name") or "icon"), flags=re.UNICODE).strip("_")[:40] or "icon"
        sw = max(0, min(4096, int(body.get("w") or 0)))
        sh = max(0, min(4096, int(body.get("h") or 0)))
        cols = max(0, min(40, int(body.get("cols") or 0)))
        fps = float(body.get("fps") or 12.0)
        sheet = dest / f"{name}_спрайт-лист.png"
        cols, rows = await asyncio.to_thread(iconpost.build_sprite_from_list, ff, chosen_paths, sheet, sw, sh, cols)
        fw, fh = (sw, sh) if sw and sh else self.png_size(chosen_paths[0])
        info = {"frames": len(chosen_paths), "columns": cols, "rows": rows, "frame_width": fw, "frame_height": fh,
                "fps": round(fps, 2), "sheet_width": fw * cols, "sheet_height": fh * rows}
        (dest / f"{name}_спрайт-лист.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

        source = next((item for item in self.library.items
                       if item.get("mode") == "icons" and item.get("result_name") == name
                       and item.get("prompt") and item.get("file", {}).get("type") == "local"
                       and self.file_path(item).resolve().is_relative_to(dest)), {})

        def upsert_lib(path, kind, sub):
            existing = next((x for x in self.library.items if x.get("file", {}).get("type") == "local" and x["file"].get("path") == str(path)), None)
            if existing:
                existing["sub"] = sub
                existing["date"] = datetime.now().isoformat(timespec="seconds")
                if source and existing.get("prompt") in ("", name, None):
                    existing.update(prompt=source["prompt"], result_name=name, prompt_id=source.get("prompt_id", ""),
                                    seed=source.get("seed"))
                self.library.save()
                return self.public(existing)
            item = {"id": uuid.uuid4().hex[:12], "prompt_id": source.get("prompt_id", ""), "date": datetime.now().isoformat(timespec="seconds"), "fav": False,
                    "mode": "icons", "sub": sub, "prompt": source.get("prompt", ""), "result_name": name, "aspect": "", "q": "",
                    "len": 0, "res": f"{fw}×{fh}" if fw else "", "seed": source.get("seed"),
                    "file": {"type": "local", "path": str(path), "filename": path.name}, "ext": path.suffix.lstrip(".").lower(), "kind": kind}
            self.library.add(item)
            return self.public(item)

        items = [upsert_lib(sheet, "image", f"Спрайт-лист {cols}×{rows}, кадр {fw}×{fh} ({len(chosen_paths)} из {len(all_files)})")]
        if body.get("webp"):
            webp_path = dest / f"{name}.webp"
            await asyncio.to_thread(iconpost.build_webp_from_list, ff, chosen_paths, webp_path, fps, sw, sh)
            items.append(upsert_lib(webp_path, "image", f"Анимированный WEBP ({len(chosen_paths)} кадр.)"))
        return web.json_response({"ok": True, "items": items, "info": info})

    async def h_icons_cut(self, req):
        """The cut-out of ONE video (a Library clip or a file): method, edge, size and what to save come from the page."""
        form, content, fname = {}, None, ""
        async for part in await req.multipart():
            if part.name == "file":
                fname = part.filename or ""
                content = bytes(await part.read())
            else:
                form[part.name] = (await part.text()).strip()
        if self.rh():
            raise web.HTTPBadRequest(text="Анимированные иконки работают только с локальным ComfyUI.")
        item = None
        if content is None:
            item = self.library.get(form.get("id", ""))
            if not item or item.get("kind") == "image":
                raise web.HTTPBadRequest(text="Видео не найдено")
            content = await self.item_bytes(item)
            ext = item.get("ext") or "mp4"
        else:
            ext = Path(fname).suffix.lstrip(".").lower()[:5] or "mp4"

        def num(key, default, lo, hi):
            try:
                return int(min(hi, max(lo, float(form.get(key) or default))))
            except ValueError:
                return default
        method = form.get("method") if form.get("method") in ("green", "rmbg", "matanyone") else "matanyone"
        want = {k: form.get(k) == "1" for k in ("png", "sprite", "webp", "telegram")}
        if not any(want.values()):
            raise web.HTTPBadRequest(text="Отметьте, что сохранить: кадры PNG, спрайт-лист, WEBP или стикер Telegram")
        nodes = await self.icons_nodes()
        if any(v is None for v in nodes.values()):
            raise web.HTTPBadGateway(text="ComfyUI не отвечает. Проверьте, что он запущен.")
        pack = {"RMBG": "ComfyUI-RMBG (удаление фона)", "MatAnyone2": "ComfyUI-MatAnyone (автор FuouM) и файл matanyone2.pth",
                "LoopCleanup": "нода программы: нажмите «Установить ноды» на странице", "TelegramStickerWebM": "нода программы: нажмите «Установить ноды» на странице",
                "ImageBlur": "ComfyUI (обновите его)", "GrowMask": "ComfyUI (обновите его)", "JoinImageWithAlpha": "ComfyUI (обновите его)"}
        need = ["JoinImageWithAlpha", "LoopCleanup"] + {"green": ["GrowMask", "ImageBlur"], "rmbg": ["RMBG"], "matanyone": ["RMBG", "MatAnyone2", "GrowMask"]}[method]
        if form.get("key") == "magenta" and form.get("despill", "1") == "1":
            need += ["SplitImageWithAlpha", "ImageInvert"]
        if want["telegram"]:
            need.append("TelegramStickerWebM")
        miss = [c for c in need if not nodes.get(c)]
        if miss:
            raise web.HTTPBadRequest(text="В вашем ComfyUI нет нужных нод: " + "; ".join(f"{c} ({pack.get(c, '')})" for c in miss))
        # the size of the frames: the long side in pixels, the proportions of the video are kept
        w = h = 0
        side = num("size", 0, 0, 2048)
        ff = self.ffmpeg()
        if side and ff:
            import tempfile
            lp = self.file_path(item) if item else None
            tmp = None
            try:
                if not (lp and lp.exists()):
                    tmp = Path(tempfile.gettempdir()) / f"h3s_probe_{uuid.uuid4().hex[:8]}.{ext}"
                    tmp.write_bytes(content)
                    lp = tmp
                pr = await asyncio.to_thread(vmix.probe, ff, str(lp))
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)
            if pr:
                k = side / max(pr[0], pr[1])
                w, h = max(16, round(pr[0] * k / 2) * 2), max(16, round(pr[1] * k / 2) * 2)
        name = re.sub(r"[^\w\-]+", "_", form.get("name") or (item or {}).get("prompt", "")[:30] or "icon", flags=re.UNICODE).strip("_")[:40] or "icon"
        run = uuid.uuid4().hex[:8]
        folder = f"{name}_{run}"
        fname_in = f"h3s_i_{run}.{ext}"
        fd = aiohttp.FormData()
        fd.add_field("image", content, filename=fname_in, content_type="video/mp4")
        fd.add_field("type", "input")
        status, res = await self.comfy_json("POST", "/upload/image", data=fd)
        if status != 200:
            raise web.HTTPBadGateway(text="Не удалось передать видео в ComfyUI")
        opts = {"method": method, "edge": num("edge", -2, -8, 4), "threshold": num("threshold", 2, 1, 20) / 100, "loop": form.get("loop") == "1",
                "despill": form.get("despill", "1") == "1", "key": form.get("key", "green"), "width": w, "height": h, "prefix": folder,
                "png": want["png"] or want["sprite"], "webp": want["webp"], "telegram": want["telegram"],
                "r_erode": num("r_erode", 0, 0, 20), "r_dilate": num("r_dilate", 0, 0, 20)}
        graph, stages = wf.icons_graph(res["name"], opts)
        pick_mode = form.get("pick_mode") if form.get("pick_mode") in ("uniform", "smart", "manual") else "uniform"
        count = num("count", 0, 0, 200)
        if (count and want["webp"]) or (pick_mode in ("smart", "manual") and (want["sprite"] or want["webp"])):
            graph, stages = wf.icons_graph(res["name"], dict(opts, png=True))   # the WEBP with the chosen number of frames is put together from the PNG frames
        icons = {"run": run, "name": name, "folder": folder, "step": num("step", 1, 1, 12), "cols": num("cols", 0, 0, 40), "fps": 24.0, "w": w, "h": h,
                 "count": count, "loop": opts["loop"], "pick_mode": pick_mode, **want}
        sub = {"green": "по зелёному", "rmbg": "RMBG", "matanyone": "MatAnyone"}[method]
        return await self.queue(graph, stages, {"mode": "icons", "sub": "Анимированные иконки · " + sub, "prompt": name, "aspect": "", "q": "",
                                                "len": float((item or {}).get("len") or 0), "res": f"{w}×{h}" if w else (item or {}).get("res", ""),
                                                "seed": 0, "icons": icons})

    @staticmethod
    def video_seconds(ff, content, ext):
        """The length of a video in seconds (0 when it cannot be read)."""
        import subprocess, tempfile
        tmp = Path(tempfile.gettempdir()) / f"h3s_len_{uuid.uuid4().hex[:8]}{ext}"
        try:
            tmp.write_bytes(content)
            r = subprocess.run([ff, "-hide_banner", "-i", str(tmp)], capture_output=True, timeout=30, creationflags=engine.CREATE_NO_WINDOW)
            m = re.search(rb"Duration:\s*(\d+):(\d+):([\d.]+)", r.stderr)
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0
        except Exception:
            return 0
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def add_room(ff, content, ext, dims):
        """The hero gets smaller inside the same frame (80%), so a jump or a kick does not leave it. The added edges take the colour
        of the picture's corner (transparent stays transparent). Returns the PNG bytes."""
        import subprocess, tempfile
        run = uuid.uuid4().hex[:8]
        src, dst = (Path(tempfile.gettempdir()) / f"h3s_room_{run}{s}" for s in (f".{ext}", "_out.png"))
        try:
            src.write_bytes(content)
            px = subprocess.run([ff, "-v", "error", "-i", str(src), "-vf", "format=rgba,crop=1:1:4:4", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
                                capture_output=True, timeout=30, creationflags=engine.CREATE_NO_WINDOW).stdout
            if len(px) < 4:
                raise RuntimeError("no pixel")
            color = "black@0" if px[3] < 128 else f"0x{px[0]:02x}{px[1]:02x}{px[2]:02x}"
            w, h = dims
            sw, sh = round(w * 0.8), round(h * 0.8)
            vf = f"format=rgba,scale={sw}:{sh}:flags=lanczos,pad={w}:{h}:{(w - sw) // 2}:{round((h - sh) * 0.75)}:color={color},format=rgba"
            subprocess.run([ff, "-v", "error", "-y", "-i", str(src), "-vf", vf, "-frames:v", "1", str(dst)],
                           capture_output=True, timeout=60, creationflags=engine.CREATE_NO_WINDOW, check=True)
            return dst.read_bytes()
        except Exception:
            raise web.HTTPBadRequest(text="Не удалось добавить место вокруг персонажа. Сохраните картинку в PNG или JPG либо снимите галочку «Свободное место».")
        finally:
            src.unlink(missing_ok=True)
            dst.unlink(missing_ok=True)

    async def h_icons_run(self, req):
        """Animated icons: runs the user's own finished graph (see workflows.icons_api_graph). One job: picture -> video -> cut-out -> files."""
        form, content, fname, ref, rname = {}, None, "", None, ""
        async for part in await req.multipart():
            if part.name == "file":
                fname = part.filename or ""
                content = bytes(await part.read())
            elif part.name == "ref":
                rname = part.filename or ""
                ref = bytes(await part.read())
            else:
                form[part.name] = (await part.text()).strip()
        if self.rh():
            raise web.HTTPBadRequest(text="Анимированные иконки работают только с локальным ComfyUI.")
        mode = "video" if form.get("src") == "video" else "image"
        motion = form.get("src") == "motion"   # picture + a video whose movements the hero repeats, then the same cut-out
        item = None
        if mode == "video":
            if content is None:
                item = self.library.get(form.get("id", ""))
                if not item or item.get("kind") == "image":
                    raise web.HTTPBadRequest(text="Видео не найдено")
                content = await self.item_bytes(item)
                ext = item.get("ext") or "mp4"
            else:
                ext = Path(fname).suffix.lstrip(".").lower()[:5] or "mp4"
        else:
            if not content:
                raise web.HTTPBadRequest(text="Картинка не передана")
            ext = Path(fname).suffix.lstrip(".").lower()[:5] or "png"

        def num(key, default, lo, hi):
            try:
                return int(min(hi, max(lo, float(form.get(key) or default))))
            except ValueError:
                return default
        method = form.get("method") if form.get("method") in ("green", "rmbg", "matanyone") else "matanyone"
        want = {k: form.get(k) == "1" for k in ("png", "sprite", "webp", "telegram")}
        with_background = mode == "image" and form.get("with_background") == "1" and not want["telegram"]
        if not with_background and not any(want.values()):
            raise web.HTTPBadRequest(text="Отметьте, что сохранить: кадры PNG, спрайт-лист, WEBP или стикер Telegram")
        seed_text = form.get("seed", "")
        if seed_text and (not re.fullmatch(r"[0-9]{1,16}", seed_text) or int(seed_text) > 2 ** 53 - 1):
            raise web.HTTPBadRequest(text="Seed должен быть целым числом от 0 до 9007199254740991.")
        seed = int(seed_text) if seed_text else random.randrange(2 ** 50)
        prompt = form.get("prompt", "").strip()
        motion_picks = self.icon_model_picks("motion") if motion else {}
        if motion:
            await self.need_models("refs", replaced=motion_picks)
            for role, name in motion_picks.items():
                cls, field = self.ICON_MOTION_LOADERS[role]
                have = await self.comfy_choices(cls, field, strict=True)
                if name not in (have or []):
                    raise web.HTTPBadRequest(text=f"ComfyUI не видит {name}. Проверьте выбор в разделе «Модели и компоненты».")
            if ref is None:
                item = self.library.get(form.get("refid", ""))
                if not item or item.get("kind") == "image":
                    raise web.HTTPBadRequest(text="Выберите видео с движениями")
                ref = await self.item_bytes(item)
                rname = "ref." + (item.get("ext") or "mp4")
                item = None
        elif mode == "image" and not prompt:
            raise web.HTTPBadRequest(text="Напишите, что должен делать персонаж")
        try:
            base = json.loads((ROOT / "icon_nodes" / "icons_workflow_api.json").read_text(encoding="utf-8"))
        except Exception:
            raise web.HTTPBadGateway(text="В программе нет файла с графом иконок (icons_workflow_api.json)")
        # sizes: the picture (or the video) decides the proportions
        dims = (0, 0)
        ff = self.ffmpeg()
        import tempfile
        tmp = Path(tempfile.gettempdir()) / f"h3s_probe_{uuid.uuid4().hex[:8]}.{ext}"
        try:
            tmp.write_bytes(content)
            pr = await asyncio.to_thread(vmix.probe, ff, str(tmp)) if ff else None
            if pr:
                dims = (int(pr[0]), int(pr[1]))
        except Exception:
            pass
        finally:
            tmp.unlink(missing_ok=True)

        seconds = min(10.0, max(3.0, float(form.get("duration") or 3)))
        keep, slow = 0, 1.0
        if motion:   # the length of the result is the length of the motion video (or the shorter one typed on the page), up to 10 s
            if not dims[0]:
                raise web.HTTPBadRequest(text="Не удалось прочитать картинку. Сохраните её в PNG или JPG и загрузите снова.")
            slow = form.get("slow") if form.get("slow") in ("1.5", "2", "3") else "1"
            slow = float(slow)
            if slow > 1:   # a short fast movement is given to the model slower; the finished animation gets its tempo back
                if not ff:
                    raise web.HTTPBadRequest(text="Замедлить видео нечем: в программе нет ffmpeg.")
                import tempfile
                try:
                    with tempfile.TemporaryDirectory(prefix="h3s_slow_") as box:
                        ref = await asyncio.to_thread(iconpost.slow_video, ff, ref, Path(rname).suffix.lower() or ".mp4", slow, box)
                    rname = "ref.mp4"
                except Exception:
                    raise web.HTTPBadRequest(text="Не получилось замедлить видео с движениями. Выберите «без замедления» или другое видео.")
            length = await asyncio.to_thread(self.video_seconds, ff, ref, Path(rname).suffix or ".mp4")
            try:
                typed = float((form.get("mlen") or "0").replace(",", "."))
            except ValueError:
                raise web.HTTPBadRequest(text="Длину напишите числом, например 1,3")
            if typed > 0:
                length = min(typed * slow, length) if length else typed * slow
            if length:
                length = min(10.0, max(0.2, length))
                seconds = max(3.0, length)   # the model makes at least 3 s; what is longer than the motion is cut off after it
                keep = max(5, round(length * wf.FPS))
                if keep >= wf.frames(seconds):
                    keep = 0
            if form.get("room", "1") == "1":
                content = await asyncio.to_thread(self.add_room, ff, content, ext, dims)
                ext = "png"

        if mode == "image" and not motion and form.get("room") == "1":   # «по изображению»: the same free space around the hero, only when ticked
            if not dims[0]:
                raise web.HTTPBadRequest(text="Не удалось прочитать картинку. Сохраните её в PNG или JPG и загрузите снова.")
            content = await asyncio.to_thread(self.add_room, ff, content, ext, dims)
            ext = "png"

        def even32(k):   # MiniMax H3 needs both sides divisible by 32, otherwise the sampler fails («shape ... is invalid»)
            return tuple(max(64, round(d * k / 32) * 32) for d in dims)

        def scaled(side):
            if not side or not dims[0]:
                return None
            k = side / max(dims)
            return (max(16, round(dims[0] * k / 2) * 2), max(16, round(dims[1] * k / 2) * 2))
        vs = None
        if mode == "image" and form.get("vsize") and form["vsize"] != "pic":
            lim = num("vsize", 768, 128, 2048)
            if dims[0]:
                vs = even32(min(1.0, lim / max(dims)))
        elif mode == "image" and dims[0]:
            vs = even32(min(1.0, 768 / max(dims)))   # «as the picture», but not bigger than 768: H3 is slow above that
        side = num("size", 0, 0, 2048)
        sz = scaled(side)
        name = re.sub(r"[^\w\-]+", "_", form.get("name") or Path(fname).stem or (item or {}).get("prompt", "")[:30] or "icon", flags=re.UNICODE).strip("_")[:40] or "icon"
        run = uuid.uuid4().hex[:8]
        folder = f"{name}_{run}"
        steps = form.get("steps", "6") if mode == "image" and not motion and not want["telegram"] else "6"
        if steps not in ("2", "3", "4", "6"):
            raise web.HTTPBadRequest(text="Выберите 2, 3, 4 или 6 шагов генерации.")
        o = {"mode": mode, "prompt": prompt, "seconds": seconds, "seed": seed, "with_background": with_background,
             "steps": int(steps), "silent": form.get("silent") == "1" and not want["telegram"],
             "vsize": vs, "bg": form.get("bg", "") if form.get("bg") in ("green", "pink", "blue", "white", "gray", "black") else "", "cutbg": form.get("cutbg") == "1",
             "method": method, "edge": num("edge", -2, -8, 4), "threshold": num("threshold", 2, 1, 20) / 100, "r_erode": num("r_erode", 0, 0, 20),
             "r_dilate": num("r_dilate", 0, 0, 20), "despill": form.get("despill", "1") == "1", "loop": form.get("loop", "1") == "1", "key": form.get("key", "green"),
             "size": sz, "folder": folder, "png": want["png"] or want["sprite"], "webp": want["webp"], "telegram": want["telegram"]}
        fd = aiohttp.FormData()
        fd.add_field("image", content, filename=f"h3s_i_{run}.{ext}", content_type="application/octet-stream")
        fd.add_field("type", "input")
        status, res = await self.comfy_json("POST", "/upload/image", data=fd)
        if status != 200:
            raise web.HTTPBadGateway(text="Не удалось передать файл в ComfyUI")
        o["image" if mode == "image" else "video"] = res["name"]
        if motion:
            fd = aiohttp.FormData()
            fd.add_field("image", ref, filename=f"h3s_m_{run}{Path(rname).suffix.lower()[:6] or '.mp4'}", content_type="application/octet-stream")
            fd.add_field("type", "input")
            status, res = await self.comfy_json("POST", "/upload/image", data=fd)
            if status != 200:
                raise web.HTTPBadGateway(text="Не удалось передать видео с движениями в ComfyUI")
            o["motion"] = {"models": {**self.model_names, **motion_picks}, "video": res["name"],
                           "prompt": wf.icons_motion_prompt(prompt), "width": vs[0], "height": vs[1], "keep": keep}
            if not o["bg"] and not with_background:
                o["bg"] = "green"   # a transparent picture needs a flat background for the video
        count = num("count", 0, 0, 200)
        fast = 0.0   # the whole movement plays in this many seconds, faster or slower than made (0: the speed stays as made)
        if mode == "image" or motion:
            try:
                fast = float((form.get("fast") or "0").replace(",", "."))
            except ValueError:
                raise web.HTTPBadRequest(text="Время ускорения напишите числом, например 1 или 1,5")
            fast = min(30.0, max(0.5, fast)) if fast > 0 else 0.0
        pick_mode = form.get("pick_mode") if form.get("pick_mode") in ("uniform", "smart", "manual") else "uniform"
        stay = (mode == "image" or motion) and form.get("stay") == "1"   # end where the movement began
        export_fps = num("export_fps", 0, 0, 30) if mode == "image" and not (motion or with_background or want["telegram"]) else 0
        if (export_fps or count or fast or slow > 1 or stay or pick_mode in ("smart", "manual")) and (want["webp"] or want["sprite"]):
            o["png"] = True
        graph, stages, need = wf.icons_api_graph(base, o)
        for n in graph.values():   # the saved graph pins video-encoder options ('none' is not accepted by every ComfyUI): leave them out, the node uses its own defaults
            if n.get("class_type") == "CreateVideo":
                for k in ("bit_depth", "color_space", "chroma_subsampling", "codec"):
                    n["inputs"].pop(k, None)
        # every node and every model file of the graph must exist in ComfyUI: say which one is missing instead of a long ComfyUI error
        classes = sorted({graph[i]["class_type"] for i in need})
        missing = []
        for cls in classes:
            try:
                st, data = await self.comfy_json("GET", f"/object_info/{cls}", timeout=aiohttp.ClientTimeout(total=15))
            except Exception:
                raise web.HTTPBadGateway(text="ComfyUI не отвечает. Проверьте, что он запущен.")
            if st != 200 or not data or cls not in data:
                missing.append(cls)
        if missing:
            hints = {"RMBG": "ComfyUI-RMBG", "MatAnyone2": "ComfyUI-MatAnyone (FuouM)", "LoopCleanup": "кнопка «Скачать и установить всё» на странице",
                     "TelegramStickerWebM": "кнопка «Скачать и установить всё» на странице", "GLSLShader": "обновите ComfyUI", "VHS_LoadVideo": "ComfyUI-VideoHelperSuite, ставится через ComfyUI Manager", "ComfySwitchNode": "обновите ComfyUI"}
            raise web.HTTPBadRequest(text="В вашем ComfyUI нет нод: " + "; ".join(f"{c}" + (f" ({hints[c]})" if c in hints else "") for c in missing))
        if mode == "image" and not motion:
            picks = self.icon_model_picks("telegram" if want["telegram"] else "image")
            choices = {}
            for _, cls, field, model in self.icon_files():
                role = model["role"]
                key = self.ICON_IMAGE_NODES[role]
                if key not in need:
                    continue
                if (cls, field) not in choices:
                    choices[cls, field] = await self.comfy_choices(cls, field)
                have = choices[cls, field]
                inputs = graph[key]["inputs"]
                if picked := picks.get(role):
                    if picked not in have:
                        raise web.HTTPBadRequest(text=f"ComfyUI не видит {picked}. Проверьте выбор в разделе «Модели и компоненты».")
                    inputs[field] = picked
                elif have and (role == "audio_vae" or inputs[field] not in have):
                    defaults = [inputs[field].replace(chr(92), "/").rsplit("/", 1)[-1].lower()]
                    if role == "audio_vae":
                        defaults.insert(0, "minimax_h3_audio_vae_fp32.safetensors")
                    by_file = {n.replace(chr(92), "/").rsplit("/", 1)[-1].lower(): n for n in reversed(have)}
                    found = next((by_file[n] for n in defaults if n in by_file), "")
                    if not found:
                        raise web.HTTPBadRequest(text=f"ComfyUI не видит {inputs[field]}. Выберите файл или скачайте модель в разделе «Модели и компоненты».")
                    inputs[field] = found
        icons = {"export_fps": export_fps, "run": run, "name": name, "folder": folder, "step": num("step", 1, 1, 12), "cols": num("cols", 0, 0, 40), "fps": 24.0,
                 "w": sz[0] if sz else 0, "h": sz[1] if sz else 0, "src": "motion" if motion else mode, "count": count, "loop": o["loop"], "fast": fast, "slow": slow, "stay": stay, "pick_mode": pick_mode, **want}
        sub = {"green": "по зелёному", "rmbg": "RMBG", "matanyone": "MatAnyone"}[method]
        meta = {"mode": "icons", "sub": "2D Game Animation · MP4 с фоном" if with_background else "Анимированные иконки · " + sub,
                "prompt": prompt, "result_name": name, "aspect": "", "q": "",
                                                "len": keep / wf.FPS if keep else float(o["seconds"]) if mode == "image" else float((item or {}).get("len") or 0),
                                                "res": f"{vs[0]}×{vs[1]}" if vs else "", "seed": o["seed"]}
        if not with_background:
            meta["icons"] = icons
        return await self.queue(graph, stages, meta)

    async def comfy_choices(self, cls, field, strict=False):
        """The file names ComfyUI offers in a loader node (the list of its models). strict=True: None when ComfyUI did not tell the list
        (an empty list then means that the folder really has no files)."""
        try:
            status, data = await self.comfy_json("GET", f"/object_info/{cls}", timeout=aiohttp.ClientTimeout(total=15))
            entry = data[cls]["input"]["required"][field]
            spec = entry[0]
            if spec == "COMBO" and len(entry) > 1 and isinstance(entry[1], dict):   # the newer ComfyUI writes a list of choices this way
                spec = entry[1].get("options")
            return list(spec) if isinstance(spec, list) else (None if strict else [])
        except Exception:
            return None if strict else []

    async def h_icons_video(self, req):
        """Picture -> video exactly as in the user's Telegram workflow: fl2va + Turbo 4-step v1.2 (0.8), 6 steps, the picture is the first AND the last frame."""
        await self.need_models("video")
        form, files, prompt, aspect, quality, seed = await self.read_form(req, ("first",))
        if not files.get("first"):
            raise web.HTTPBadRequest(text="Нет картинки")
        if self.rh():
            raise web.HTTPBadRequest(text="Анимированные иконки работают только с локальным ComfyUI.")

        def pick(names, tail):
            return next((n for n in names if n.replace("\\", "/").split("/")[-1].lower() == tail.lower()), None)
        unet = pick(await self.comfy_choices("UNETLoader", "unet_name"), wf.ICON_UNET)
        lora = pick(await self.comfy_choices("LoraLoaderModelOnly", "lora_name"), wf.ICON_LORA)
        if not unet or not lora:
            miss = [n for n, v in ((wf.ICON_UNET, unet), (wf.ICON_LORA, lora)) if not v]
            raise web.HTTPBadRequest(text="В ComfyUI не найден файл модели: " + ", ".join(miss) + ". Он нужен для видео из картинки на этой странице. "
                                          "Положите его в папку models (diffusion_models или loras, подпапка MinimaxH3) и перезапустите ComfyUI.")
        seconds = min(wf.MAX_SECONDS if hasattr(wf, "MAX_SECONDS") else 10, max(3.0, float(form.get("duration", 3))))
        width, height = wf.resolution(aspect, quality, form)
        graph, stages = wf.icons_video_graph(self.model_names, unet, lora, prompt, width, height, seconds, seed, files["first"])
        return await self.queue(graph, stages, {"mode": "video", "sub": "Анимированная иконка · картинка = первый и последний кадр", "prompt": prompt,
                                                "aspect": aspect, "q": quality, "len": seconds, "res": f"{width}×{height}", "seed": seed})

    async def picture_has_alpha(self, content, ext):
        """True when the picture really has transparent pixels (a cut-out sticker), not only an unused alpha channel."""
        ff = self.ffmpeg()
        if not ff or ext not in ("png", "webp"):
            return False
        import tempfile
        tmp = Path(tempfile.gettempdir()) / f"h3s_alpha_{uuid.uuid4().hex[:8]}.{ext}"
        try:
            tmp.write_bytes(content)
            proc = await asyncio.create_subprocess_exec(ff, "-v", "info", "-i", str(tmp), "-vf", "format=rgba,alphaextract,signalstats", "-f", "null", "-",
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await proc.communicate()
            m = re.search(rb"YMIN:\s*([0-9.]+)", out)   # the darkest pixel of the alpha channel
            return bool(m) and float(m.group(1)) < 250
        except Exception:
            return False
        finally:
            tmp.unlink(missing_ok=True)

    async def h_icons_prep(self, req):
        """Step 0 of the icons from a picture (the group «ХРОМАКЕЙ ФОН до H3» of the user's workflow): the hero goes onto a flat green background,
        so H3 animates exactly this picture and the cut-out by green is clean afterwards. The mask is the file's transparency or RMBG."""
        content, fname = None, ""
        async for part in await req.multipart():
            if part.name == "file":
                fname = part.filename or ""
                content = bytes(await part.read())
        if not content:
            raise web.HTTPBadRequest(text="Картинка не передана")
        if self.rh():
            raise web.HTTPBadRequest(text="Анимированные иконки работают только с локальным ComfyUI.")
        ext = Path(fname).suffix.lstrip(".").lower()[:5] or "png"
        alpha = await self.picture_has_alpha(content, ext)
        nodes = await self.icons_nodes()
        if any(v is None for v in nodes.values()):
            raise web.HTTPBadGateway(text="ComfyUI не отвечает. Проверьте, что он запущен.")
        if not alpha and not nodes.get("RMBG"):
            raise web.HTTPBadRequest(text="Фон картинки не прозрачный, а в ComfyUI нет ноды ComfyUI-RMBG (удаление фона). Установите её через ComfyUI Manager "
                                          "или загрузите картинку с прозрачным фоном (PNG).")
        run = uuid.uuid4().hex[:8]
        fd = aiohttp.FormData()
        fd.add_field("image", content, filename=f"h3s_p_{run}.{ext}", content_type="image/png")
        fd.add_field("type", "input")
        status, res = await self.comfy_json("POST", "/upload/image", data=fd)
        if status != 200:
            raise web.HTTPBadGateway(text="Не удалось передать картинку в ComfyUI")
        g = {"I": {"class_type": "LoadImage", "inputs": {"image": res["name"]}}}
        if alpha:   # LoadImage gives 1 - alpha as the mask
            g["M"] = {"class_type": "InvertMask", "inputs": {"mask": ["I", 1]}}
            mask = ["M", 0]
        else:
            g["M"] = {"class_type": "RMBG", "inputs": {"image": ["I", 0], "model": "RMBG-2.0", "sensitivity": 1.0, "process_res": 1024, "mask_blur": 0,
                                                       "mask_offset": 0, "invert_output": False, "refine_foreground": False, "background": "Alpha",
                                                       "background_color": "#222222"}}
            mask = ["M", 1]
        g["Z"] = {"class_type": "GetImageSize", "inputs": {"image": ["I", 0]}}
        g["E"] = {"class_type": "EmptyImage", "inputs": {"width": ["Z", 0], "height": ["Z", 1], "batch_size": 1, "color": 65280}}
        g["C"] = {"class_type": "ImageCompositeMasked", "inputs": {"destination": ["E", 0], "source": ["I", 0], "x": 0, "y": 0, "resize_source": False,
                                                                    "mask": mask}}
        g["S"] = {"class_type": "SaveImage", "inputs": {"images": ["C", 0], "filename_prefix": f"H3Workspace/icons/{run}/green_bg"}}
        stages = {"I": "load", "M": "encode", "C": "decode", "S": "save"}
        return await self.queue(g, stages, {"mode": "icons", "sub": "Картинка на зелёном фоне (для анимации)" + (" · по прозрачности" if alpha else " · RMBG"),
                                            "prompt": Path(fname).stem[:40], "aspect": "", "q": "", "len": 0, "res": "", "seed": 0})

    async def h_icons_picture(self, req):
        """The background of ONE picture is removed (RMBG): a transparent PNG of the same size goes to the Library."""
        content, fname, edge = None, "", 0
        async for part in await req.multipart():
            if part.name == "file":
                fname = part.filename or ""
                content = bytes(await part.read())
            elif part.name == "edge":
                try:
                    edge = max(-8, min(4, int(float(await part.text()))))
                except ValueError:
                    edge = 0
        if not content:
            raise web.HTTPBadRequest(text="Картинка не передана")
        if self.rh():
            raise web.HTTPBadRequest(text="Вырезка фона работает только с локальным ComfyUI.")
        nodes = await self.icons_nodes()
        if any(v is None for v in nodes.values()):
            raise web.HTTPBadGateway(text="ComfyUI не отвечает. Проверьте, что он запущен.")
        if not nodes.get("RMBG"):
            raise web.HTTPBadRequest(text="В вашем ComfyUI нет ноды ComfyUI-RMBG (удаление фона). Установите её по подсказке вверху страницы.")
        ext = Path(fname).suffix.lstrip(".").lower()[:5] or "png"
        run = uuid.uuid4().hex[:8]
        fd = aiohttp.FormData()
        fd.add_field("image", content, filename=f"h3s_c_{run}.{ext}", content_type="application/octet-stream")
        fd.add_field("type", "input")
        status, res = await self.comfy_json("POST", "/upload/image", data=fd)
        if status != 200:
            raise web.HTTPBadGateway(text="Не удалось передать картинку в ComfyUI")
        g = {"I": {"class_type": "LoadImage", "inputs": {"image": res["name"]}},
             "M": {"class_type": "RMBG", "inputs": {"image": ["I", 0], "model": "RMBG-2.0", "sensitivity": 1.0, "process_res": 1024, "mask_blur": 0,
                                                    "mask_offset": edge, "invert_output": False, "refine_foreground": True, "background": "Alpha",
                                                    "background_color": "#222222"}},
             "S": {"class_type": "SaveImage", "inputs": {"images": ["M", 0], "filename_prefix": f"H3Workspace/icons/{run}/no_bg"}}}
        return await self.queue(g, {"I": "load", "M": "encode", "S": "save"},
                                {"mode": "icons", "sub": "Картинка без фона", "prompt": Path(fname).stem[:40], "aspect": "", "q": "", "len": 0, "res": "", "seed": 0})

    @staticmethod
    def png_size(path):
        with open(path, "rb") as f:
            head = f.read(24)
        return struct.unpack(">II", head[16:24]) if head[:8] == b"\x89PNG\r\n\x1a\n" else (0, 0)

    async def finish_icons(self, job, ic, files):
        pid = job["prompt_id"]
        notes = []
        try:
            out_root = getattr(self, "output_dir", None)
            if out_root:   # the one place of the files: the output folder of ComfyUI (no second copy anywhere else)
                dest = Path(out_root) / ic["folder"]
            else:
                dest = self.results_dir() / self.ICONS_DIR / f"{ic['name']}_{datetime.now().strftime('%Y-%m-%d_%H-%M')}_{ic['run']}"
            frames_dir = dest / "кадры"
            frames_dir.mkdir(parents=True, exist_ok=True)

            async def fetch(f, target):
                async with self.session.get(self.comfy + "/view", params={"filename": f["filename"], "subfolder": f.get("subfolder", ""),
                                                                         "type": f.get("type", "output")}) as r:
                    body = await r.read()
                if r.status != 200 or not body:
                    raise RuntimeError(f"ComfyUI не отдал файл {f['filename']}")
                target.write_bytes(body)
            mine = [f for f in files if str(f.get("subfolder", "")).replace("\\", "/").startswith(ic["folder"])]
            frames = sorted((f for f in mine if f["filename"].startswith("frame_") and f["filename"].lower().endswith(".png")), key=lambda f: f["filename"])
            webp = next((f for f in mine if f["filename"].startswith("animation_") and f["filename"].lower().endswith(".webp")), None)
            name, made = ic["name"], []
            for i, f in enumerate(frames, 1):
                await fetch(f, frames_dir / f"{name}_{i:04d}.png")
            fps, count, picked = float(ic.get("fps") or 24), int(ic.get("count") or 0), False
            total, fast, slow = len(frames), float(ic.get("fast") or 0), float(ic.get("slow") or 1)
            if total and ic.get("stay"):
                ff = self.ffmpeg()
                made_png = [frames_dir / f"{name}_{i:04d}.png" for i in range(1, total + 1)]
                try:
                    if ff and await asyncio.to_thread(iconpost.same_place, ff, made_png, self.png_size(made_png[0])):
                        picked = True
                except Exception as e:
                    notes.append(f"Не получилось вернуть персонажа на то же место: {e}")
            export_fps = ic.get("export_fps", 0)
            pick_mode = ic.get("pick_mode") if ic.get("pick_mode") in ("uniform", "smart", "manual") else "uniform"
            step = max(1, int(ic.get("step") or 1))
            if total and pick_mode == "smart":
                length = total / fps
                dur = fast or length / slow
                faster = dur < length - 0.01
                if count or export_fps or faster:
                    keep = min(total, count or (max(2, round(dur * fps)) if faster else total))
                    if export_fps:
                        keep = min(keep, max(1, math.floor(dur * export_fps + 1e-8)))
                elif step > 1:
                    keep = min(total, max(2, math.ceil(total / step)))
                else:
                    keep = 0   # auto-drop near-duplicate frames
                made_png = [frames_dir / f"{name}_{i:04d}.png" for i in range(1, total + 1)]
                chosen = await asyncio.to_thread(iconpost.smart_select_indices, made_png, keep, bool(ic.get("loop")) or faster)
                if len(chosen) < total or abs(dur - length) > 0.01:
                    apply_chosen_frames(frames_dir, name, total, chosen)
                    frames = [frames[i] for i in chosen]
                    fps, picked = max(1.0, len(chosen) / dur), True
                step = 1
            elif total and pick_mode == "uniform" and (export_fps or count or fast or slow > 1):
                # `count`: only this many frames, evenly over the whole movement; `fast`: the whole movement plays in this many seconds
                # (`slow`: the motion video was slowed down that many times, without `fast` the animation gets the video's tempo back)
                length = total / fps
                dur = fast or length / slow
                faster = dur < length - 0.01
                keep = min(total, count or (max(2, round(dur * fps)) if faster else total))
                if export_fps:
                    keep = min(keep, max(1, math.floor(dur * export_fps + 1e-8)))
                if keep < total or abs(dur - length) > 0.01:
                    chosen = thin_frames(frames_dir, name, total, keep, bool(ic.get("loop")) or faster)
                    frames = [frames[i] for i in chosen]
                    fps, picked = keep / dur, True
            if frames and export_fps > wf.FPS:
                # Repeat the selected frames rather than speeding up the original animation.
                count_at_rate = round(len(frames) * export_fps / fps)
                if count_at_rate > len(frames):
                    indices = [i * len(frames) // count_at_rate for i in range(count_at_rate)]
                    for new, old in reversed(list(enumerate(indices, 1))):
                        # Copy backwards so each source frame is still in its original slot.
                        if new != old + 1:
                            shutil.copyfile(frames_dir / f"{name}_{old + 1:04d}.png", frames_dir / f"{name}_{new:04d}.png")
                    frames = [frames[i] for i in indices]
                    fps, picked = float(export_fps), True
            if ic.get("sprite") and frames:
                ff = self.ffmpeg()
                if pick_mode == "manual":
                    step = 1
                elif pick_mode == "uniform" and int(ic.get("count") or 0):
                    step = 1
                sel = len(range(0, len(frames), step))
                cols = int(ic.get("cols") or 0) or math.ceil(math.sqrt(sel))
                cols = max(1, min(cols, sel))
                rows = math.ceil(sel / cols)
                sheet = dest / f"{name}_спрайт-лист.png"
                if not ff:
                    notes.append("Спрайт-лист не собран: в программе нет ffmpeg.")
                else:
                    sw, sh = int(ic.get("w") or 0), int(ic.get("h") or 0)   # the sprite's frame size = the size chosen on the page (the PNG frames keep the video's size)
                    vf = f"select='not(mod(n\\,{step}))'," + (f"scale={sw}:{sh}:flags=lanczos," if sw and sh else "") + f"tile={cols}x{rows}:margin=0:padding=0:color=0x00000000,format=rgba"
                    proc = await asyncio.create_subprocess_exec(ff, "-hide_banner", "-v", "error", "-y", "-framerate", "24", "-i", str(frames_dir / f"{name}_%04d.png"),
                                                                "-vf", vf, "-frames:v", "1", "-fps_mode", "passthrough", str(sheet),
                                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, creationflags=engine.CREATE_NO_WINDOW)
                    _, err = await proc.communicate()
                    if proc.returncode != 0 or not sheet.exists():
                        notes.append("Спрайт-лист не собран: " + err.decode("utf-8", "ignore")[-200:].strip())
                    else:
                        fw, fh = (sw, sh) if sw and sh else self.png_size(frames_dir / f"{name}_0001.png")
                        info = {"frames": sel, "columns": cols, "rows": rows, "frame_width": fw, "frame_height": fh,
                                "fps": round(fps / step, 2), "sheet_width": fw * cols, "sheet_height": fh * rows}
                        (dest / f"{name}_спрайт-лист.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
                        made.append((sheet, "image", f"Спрайт-лист {cols}×{rows}, кадр {fw}×{fh}"))
            if ic.get("webp") and picked:
                p = dest / f"{name}.webp"
                ff = self.ffmpeg()
                sw, sh = int(ic.get("w") or 0), int(ic.get("h") or 0)
                err = b"no ffmpeg"
                if ff:
                    proc = await asyncio.create_subprocess_exec(
                        ff, "-hide_banner", "-v", "error", "-y", "-framerate", f"{fps:.4f}", "-i", str(frames_dir / f"{name}_%04d.png"),
                        "-vf", (f"scale={sw}:{sh}:flags=lanczos," if sw and sh else "") + "format=bgra", "-c:v", "libwebp_anim", "-lossless", "1", "-loop", "0", str(p),
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, creationflags=engine.CREATE_NO_WINDOW)
                    _, err = await proc.communicate()
                if p.exists() and p.stat().st_size:
                    made.append((p, "image", "Анимированный WEBP"))
                else:
                    notes.append("WEBP не собран: " + err.decode("utf-8", "ignore")[-200:].strip())
            elif ic.get("webp") and webp:
                p = dest / f"{name}.webp"
                await fetch(webp, p)
                made.append((p, "image", "Анимированный WEBP"))
            if ic.get("telegram"):
                out = getattr(self, "output_dir", None)
                got = sorted((out / ic["folder"]).rglob("sticker_*.webm"), key=lambda q: q.stat().st_mtime) if out and (out / ic["folder"]).is_dir() else []
                if got:
                    p = dest / f"{name}_telegram.webm"
                    shutil.copyfile(got[-1], p)
                    made.append((p, "video", "Стикер Telegram WebM"))
                else:
                    notes.append("Стикер Telegram: файл не найден в папке результатов ComfyUI.")
            vid = next((f for f in mine if f["filename"].lower().endswith((".mp4", ".webm")) and not f["filename"].startswith("sticker_")), None) if ic.get("src") in ("image", "motion") else None
            if vid:   # the video H3 made from the picture: it goes to the Library too
                p = dest / f"{name}_видео{Path(vid['filename']).suffix}"
                await fetch(vid, p)
                made.append((p, "video", "Видео с повторёнными движениями (исходник)" if ic.get("src") == "motion" else "Видео из картинки (исходник)"))
            if ic.get("png") and frames:
                made.append((frames_dir / f"{name}_0001.png", "image", f"Кадры PNG: {len(frames)} шт. (папка «кадры»)"))
            elif frames_dir.exists() and pick_mode != "manual":
                shutil.rmtree(frames_dir, ignore_errors=True)   # only the sprite sheet was wanted
            if not made:
                raise RuntimeError("ничего не сохранилось" + (": " + " ".join(notes) if notes else ""))
            if out_root:   # ComfyUI's raw sub-folders are duplicates of what is now laid out above
                for sub in ("alpha_frames", "webp", "telegram", "video"):
                    shutil.rmtree(dest / sub, ignore_errors=True)
        except Exception as e:
            self.note_error(f"Анимированные иконки: {e}")
            await self.broadcast({"type": "error", "prompt_id": pid, "message": f"Анимированные иконки: {e}"})
            return
        items = []
        for path, kind, sub in made:
            item = dict(job["meta"], id=uuid.uuid4().hex[:12], prompt_id=pid, date=datetime.now().isoformat(timespec="seconds"), fav=False,
                        file={"type": "local", "path": str(path), "filename": path.name}, ext=path.suffix.lstrip(".").lower(), kind=kind, sub=sub)
            item.pop("icons", None)
            self.library.add(item)
            items.append(self.public(item))
        await self.broadcast({"type": "done", "prompt_id": pid, "item": items[0], "items": items,
                              "icons": {"folder": str(dest), "frames": len(frames), "notes": notes,
                                        "has_frames": frames_dir.exists() and bool(frames), "pick_mode": pick_mode,
                                        "name": name, "w": int(ic.get("w") or 0), "h": int(ic.get("h") or 0),
                                        "cols": int(ic.get("cols") or 0), "fps": round(fps, 2),
                                        "has_webp": bool(ic.get("webp")), "loop": bool(ic.get("loop"))}})

    async def h_generate_actor(self, req):
        await self.need_models("actor")
        form, prompt, aspect, quality, seed, images, videos, audios, seconds = await self.read_ref_form(req, 3)
        realism = None
        v = lora_strength(form, "realism", 0.7)  # on by default, as in the original workflow
        missing = {m["role"] for m in self.missing}
        if v is not None and "realism_lora" not in missing and "realism_lora" in self.model_names:
            realism = (self.model_names["realism_lora"], v)
        width, height = wf.resolution(aspect, quality, form)
        graph, stages = wf.actor_graph(self.model_names, wf.lipsync_prompt(prompt, len(images), int(form.get("_nown") or 0)), width, height, seconds, seed,
                                       images, audios, realism, self.custom_loras("actor"), videos)
        sub = f"{len(images)} карт." + (f", голос ({len(audios)})" if audios else ", без голоса") + " · 10 шагов"
        return await self.queue(graph, stages, {
            "mode": "actor", "sub": sub, "prompt": prompt, "aspect": aspect, "q": quality, "len": seconds,
            "res": f"{width}×{height}", "seed": seed})

    async def h_generate_swap(self, req):
        """Preset «Замена персонажа»: one video + up to two character pictures, the app writes the prompt."""
        await self.need_models("swap")
        form, prompt, aspect, quality, seed, images, videos, audios, seconds = await self.read_ref_form(req, 2)
        if not videos:
            raise web.HTTPBadRequest(text="Добавьте видео, в котором нужно заменить человека")
        if not images:
            raise web.HTTPBadRequest(text="Добавьте изображение персонажа, на которого заменяем")
        shots = []
        if form.get("shots"):   # several plans (shots): every one is swapped on its own, then they are joined
            try:
                for x in json.loads(form["shots"])[:12]:
                    s0, e0 = float(x["s"]), float(x["e"])
                    if e0 - s0 < 0.5:
                        continue
                    shots.append({"s": s0, "e": e0, "pic": int(x.get("pic", 0)), "who": str(x.get("who") or "").strip(),
                                  "a_end": float(x["a_end"]) if x.get("a_end") not in (None, "") else None})
            except (ValueError, KeyError, TypeError):
                raise web.HTTPBadRequest(text="Не удалось разобрать список планов")
            if any(0 <= x["pic"] and x["e"] - x["s"] < 2 for x in shots):
                raise web.HTTPBadRequest(text="Каждый план для замены должен быть не короче 2 секунд: объедините короткие планы с соседними")
        whos = [(form.get(f"who{i}") or (form.get("who") if i == 0 else "") or "").strip() for i in range(len(images))]
        try:
            cuts = [float(x) for x in (form.get("cuts") or "").replace(";", ",").split(",") if x.strip()]
        except ValueError:
            cuts = []
        text = wf.swap_prompt(whos, (form.get("extra") or "").strip(), cuts, form.get("prompt_style") != "plain")
        if form.get("raw_prompt", "").strip():   # a prompt written by hand in the MiniMax format (tests, experts): used as it is
            text = form["raw_prompt"].strip()
        pika = None
        if form.get("accel") == "pika":
            if not self.video_model_override("pika_lora") and "pika_lora" in {m["role"] for m in self.missing}:
                raise web.HTTPBadRequest(text="Файл Pika (pika_h3_flex_turbo_8step_hd_ref2va) не найден в ComfyUI. "
                                              "Скачайте его в разделе «Настройки» или выберите обычное ускорение.")
            pika = self.model_names["pika_lora"]
        if scope := VIDEO_SCOPE.get():
            scope["pika"] = bool(pika)
        names = self.model_names
        if form.get("unet"):   # another base model for this job (tests): only a file this ComfyUI really has
            try:
                _, have = await self.comfy_json("GET", "/models/diffusion_models")
            except Exception:
                have = []
            pick = next((f for f in (have or []) if f.replace("/", "\\") == form["unet"].replace("/", "\\")), None)
            if not pick:
                raise web.HTTPBadRequest(text="Такой модели нет в ComfyUI: " + form["unet"])
            names = {**self.model_names, "lipsync_unet": pick}
        width, height = wf.resolution(aspect, quality, form)
        seconds = min(15.0, max(3.0, seconds))
        loras = self.optional_loras(form, (("realism", "realism_lora"), ("motion", "motion_repair_lora"))) + self.custom_loras("swap")
        if shots:
            snd = form.get("sound") if form.get("sound") in ("original", "lock") else "original"
            graph, stages = wf.swap_shots_graph(names, shots, width, height, seed, images, videos[0],
                                                (form.get("extra") or "").strip(), pika, loras, snd,
                                                form.get("small_ref") == "1")
            seconds = max(x["e"] for x in shots) - min(x["s"] for x in shots)
        else:
            snd = form.get("sound") if form.get("sound") in ("original", "lock", "model") else "original"
            graph, stages = wf.swap_graph(names, text, width, height, seconds, seed, images, videos[0], loras, pika, snd,
                                             small_ref=form.get("small_ref") == "1")
        return await self.queue(graph, stages, {
            "mode": "swap", "sub": "Замена персонажа" + (f", планов: {len(shots)}" if shots else (f" ({len(images)})" if len(images) > 1 else "")) + (" · Pika" if pika else ""),
            "prompt": prompt or whos[0], "aspect": aspect, "q": quality, "len": seconds,
            "res": f"{width}×{height}", "seed": seed})

    async def action_setup(self):
        """What the original action workflow needs and what this ComfyUI has."""
        if not self.model_names:
            await self.resolve_models()
        _, oi = await self.comfy_json("GET", "/object_info/SelfLiftH3Sampler")
        _, oi2 = await self.comfy_json("GET", "/object_info/H3SigmaRefiner")
        _, loras = await self.comfy_json("GET", "/models/loras")
        dmad = next((n for n in loras or [] if catalog.is_action_dmad(n)), None)
        missing = {m["role"] for m in self.missing}
        have_up = "action_upscaler" not in missing
        nodes = bool(oi) and bool(oi2)
        return {
            "faithful": nodes and have_up,
            "selflift": bool(oi), "refiner": bool(oi2), "refiner_def": (oi2 or {}).get("H3SigmaRefiner"),
            "upscaler": have_up, "dmad": dmad,
            "speed": None if "speed_slider_lora" in missing else self.model_names.get("speed_slider_lora"),
        }

    async def h_action_info(self, _req):
        try:
            s = await self.action_setup()
        except aiohttp.ClientError:
            return web.json_response({"error": "ComfyUI не отвечает"}, status=503)
        s.pop("refiner_def", None)
        return web.json_response(s)

    async def h_generate_action(self, req):
        await self.need_models("action")
        form, prompt, aspect, quality, seed, images, videos, audios, seconds = await self.read_ref_form(req, 6)
        if self.rh():
            # on RunningHub only built-in nodes are assumed; LoRAs are used if the user's RH workflow has them
            rh_files = {n.replace("\\", "/").split("/")[-1].lower(): n for n in (getattr(self, "rh_models", None) or [])}
            speed = rh_files.get(catalog.VARIANTS["speed_slider_lora"]["v1.1"]["file"].lower())
            dmad = next((n for b, n in rh_files.items() if catalog.is_action_dmad(b)), None)
            s = {"faithful": False, "dmad": dmad, "speed": speed}
        else:
            s = await self.action_setup()
        if scope := VIDEO_SCOPE.get():
            scope["action_dmad"] = s["dmad"] or self.video_model_override("action_dmad")
            s["dmad"] = scope["action_dmad"]
        loras = []
        for key, name, default in (("dmad", s["dmad"], 0.8), ("speed", s["speed"], 4.0)):
            v = lora_strength(form, key, default)  # the user can switch them off or change the strength
            if name and v is not None:
                loras.append((name, v))
        loras += self.custom_loras("action")
        names = dict(self.model_names)
        width, height = wf.resolution(aspect, quality, form)
        preview = await self.preview_opts("action") if form.get("preview") != "0" and not self.rh() else None
        graph, stages = wf.action_graph(names, wf.lipsync_prompt(prompt, len(images), int(form.get("_nown") or 0)), width, height, seconds, seed, images, audios,
                                        s["faithful"], loras, preview, videos)
        if s["faithful"]:
            # the refiner's input names come from the installed node; values as in the original workflow
            req_inputs = [k for k in (s["refiner_def"]["input"].get("required") or {}) if k != "sigmas"]
            graph["13"]["inputs"] = {"sigmas": ["10", 0], **dict(zip(req_inputs, [1, 0.7, 0.0, "cosine"]))}
        sub = ("точная копия workflow" if s["faithful"] else "упрощённая схема") + f" · {len(images)} карт."
        return await self.queue(graph, stages, {
            "mode": "action", "sub": sub, "prompt": prompt, "aspect": aspect, "q": quality, "len": seconds,
            "res": f"{width}×{height}", "seed": seed, "faithful": s["faithful"]})

    # ---------- audio: voice / music separation (MelBand RoFormer through ComfyUI) ----------

    async def separation_ready(self):
        """(ok, reason) - is the node pack there and is the model visible to ComfyUI."""
        if self.rh():
            return False, "Отделение голоса работает на этом компьютере, а сейчас включено облако."
        try:
            _, node = await self.comfy_json("GET", "/object_info/MelBandRoFormerSampler")
        except aiohttp.ClientError:
            return False, "ComfyUI не запущен."
        if not node:
            return False, "В ComfyUI нет ноды MelBandRoFormer (ComfyUI-MelBandRoFormer)."
        if not self.model_names:
            await self.resolve_models()
        if "vocal_model" in {m["role"] for m in self.missing}:
            return False, "Не найдена модель MelBandRoformer_fp16.safetensors (папка diffusion_models)."
        return True, ""

    async def h_audio_info(self, _req):
        ok, reason = await self.separation_ready()
        return web.json_response({"available": ok, "reason": reason})

    async def h_audio_separate(self, req):
        """WAV in -> the voice only (FLAC) out. Blocks until ComfyUI is done (usually well under a minute)."""
        ok, reason = await self.separation_ready()
        if not ok:
            return web.json_response({"error": reason}, status=400)
        name = None
        async for field in await req.multipart():
            if field.name == "file" and field.filename:
                name = await self.upload_input(field)
        if not name:
            return web.json_response({"error": "Нет аудио"}, status=400)
        await self.stop_llm()  # the agent's model would compete for video memory
        graph = {
            "1": {"class_type": "LoadAudio", "inputs": {"audio": name}},
            "2": {"class_type": "MelBandRoFormerModelLoader", "inputs": {"model_name": self.model_names["vocal_model"]}},
            "3": {"class_type": "MelBandRoFormerSampler", "inputs": {"model": ["2", 0], "audio": ["1", 0]}},
            "4": {"class_type": "SaveAudio", "inputs": {"audio": ["3", 0], "filename_prefix": "H3Workspace/audio/vocals"}},
        }
        status, res = await self.comfy_json("POST", "/prompt", json={"prompt": graph, "client_id": CLIENT_ID})
        if status != 200:
            return web.json_response({"error": comfy_error_text(res)}, status=400)
        pid = res["prompt_id"]
        loop = asyncio.get_running_loop()
        end = loop.time() + 600
        while loop.time() < end:
            await asyncio.sleep(1.5)
            _, hist = await self.comfy_json("GET", f"/history/{pid}")
            entry = (hist or {}).get(pid)
            if not entry:
                continue
            st = entry.get("status", {})
            if st.get("status_str") == "error":
                msgs = [m[1].get("exception_message", "") for m in st.get("messages", []) if m[0] == "execution_error"]
                return web.json_response({"error": "Не удалось отделить голос: " + (msgs[0].strip() if msgs else "ошибка ComfyUI")}, status=500)
            audio = next((f for out in entry.get("outputs", {}).values() for f in out.get("audio", [])), None)
            if audio:
                async with self.session.get(self.comfy + "/view", params={
                        "filename": audio["filename"], "subfolder": audio.get("subfolder", ""), "type": audio.get("type", "output")}) as r:
                    data = await r.read()
                return web.Response(body=data, content_type="audio/flac")
        return web.json_response({"error": "Отделение голоса заняло слишком много времени"}, status=504)

    async def sheet_ready(self):
        """(ok, reason, code) - is the SheetSage2 node (built into ComfyUI 0.37+) there and is its model visible to ComfyUI."""
        if self.rh():
            return False, "Точный план песни считается на этом компьютере, а сейчас включено облако.", "cloud"
        try:
            _, node = await self.comfy_json("GET", "/object_info/SheetSage2AudioToABC", timeout=aiohttp.ClientTimeout(total=15))
            _, enc = await self.comfy_json("GET", "/object_info/AudioEncoderLoader", timeout=aiohttp.ClientTimeout(total=15))
        except aiohttp.ClientError:
            return False, "ComfyUI не запущен.", "off"
        if not node or "SheetSage2AudioToABC" not in node:
            return False, "В вашем ComfyUI нет ноды SheetSage2 (она встроена в ComfyUI версии 0.37 и новее). Обновите ComfyUI.", "node"
        try:
            spec = enc["AudioEncoderLoader"]["input"]["required"]["audio_encoder_name"]
            names = spec[1].get("options", []) if spec and spec[0] == "COMBO" else spec[0]   # new ComfyUI: ["COMBO", {options}], old: [[names]]
        except (KeyError, TypeError, IndexError, AttributeError):
            names = []
        self._sheet_name = next((n for n in names if str(n).replace("\\", "/").split("/")[-1] == sheetsage.MODEL_FILE), None)
        if not self._sheet_name:
            return False, f"Нет модели {sheetsage.MODEL_FILE} (1,3 ГБ). Скачайте её и положите в папку {sheetsage.MODEL_DIR} вашего ComfyUI, затем перезапустите ComfyUI.", "model"
        return True, "", ""

    async def h_clip_abc_info(self, _req):
        ok, reason, code = await self.sheet_ready()
        return web.json_response({"available": ok, "reason": reason, "code": code, "url": sheetsage.MODEL_URL, "file": sheetsage.MODEL_FILE})

    async def h_clip_abc(self, req):
        """WAV (a piece of the song) in -> the plan from the notes: {abc, plan, runs}. The slow part is ComfyUI; usually under a minute."""
        ok, reason, code = await self.sheet_ready()
        if not ok:
            return web.json_response({"error": reason, "code": code, "url": sheetsage.MODEL_URL}, status=400)
        name, mode, total = None, "melody", 0.0
        async for field in await req.multipart():
            if field.name == "file" and field.filename:
                name = await self.upload_input(field)
            elif field.name == "mode":
                mode = "full" if (await field.text()) == "full" else "melody"
            elif field.name == "total":
                try:
                    total = float(await field.text())
                except ValueError:
                    total = 0.0
        if not name:
            return web.json_response({"error": "Нет аудио"}, status=400)
        await self.stop_llm()  # the agent's model would compete for video memory
        graph = {
            "1": {"class_type": "LoadAudio", "inputs": {"audio": name}},
            "2": {"class_type": "AudioEncoderLoader", "inputs": {"audio_encoder_name": self._sheet_name}},
            "3": {"class_type": "SheetSage2AudioToABC", "inputs": {"audio_encoder": ["2", 0], "audio": ["1", 0], "mode": mode}},
            "4": {"class_type": "PreviewAny", "inputs": {"source": ["3", 0]}},
        }
        status, res = await self.comfy_json("POST", "/prompt", json={"prompt": graph, "client_id": CLIENT_ID})
        if status != 200:
            return web.json_response({"error": comfy_error_text(res)}, status=400)
        pid = res["prompt_id"]
        loop = asyncio.get_running_loop()
        end = loop.time() + 900
        while loop.time() < end:
            await asyncio.sleep(1.5)
            _, hist = await self.comfy_json("GET", f"/history/{pid}")
            entry = (hist or {}).get(pid)
            if not entry:
                continue
            st = entry.get("status", {})
            if st.get("status_str") == "error":
                msgs = [m[1].get("exception_message", "") for m in st.get("messages", []) if m[0] == "execution_error"]
                return web.json_response({"error": "Не удалось получить ноты: " + (msgs[0].strip() if msgs else "ошибка ComfyUI")}, status=500)
            texts = [t for out in entry.get("outputs", {}).values() for t in (out.get("text") or [])]
            if texts:
                abc = "\n".join(str(t) for t in texts)
                if abc.lstrip().startswith(("[", '"')):   # a list of strings shown as JSON
                    try:
                        j = json.loads(abc)
                        abc = "\n".join(j) if isinstance(j, list) else str(j)
                    except ValueError:
                        pass
                try:
                    plan = sheetsage.parse(abc, total)
                except Exception as e:
                    return web.json_response({"error": f"Не удалось разобрать ноты: {e}", "abc": abc}, status=500)
                if not plan["runs"]:
                    return web.json_response({"error": "В нотах не нашлось ни одного такта. Попробуйте другой кусок трека.", "abc": abc}, status=500)
                return web.json_response({"abc": abc, "plan": plan, "text": sheetsage.plan_text(plan)})
        return web.json_response({"error": "Расчёт нот занял слишком много времени"}, status=504)

    # ---------- Voice Lab (OmniVoice through ComfyUI, see voicelab.py) ----------

    async def voice_model_options(self):
        """(node known, the model names the node offers). The node list changes when the user downloads a model."""
        try:
            _, oi = await self.comfy_json("GET", "/object_info/OmniVoiceVoiceDesignTTS", timeout=aiohttp.ClientTimeout(total=15))
        except aiohttp.ClientError:
            return None, []
        info = (oi or {}).get("OmniVoiceVoiceDesignTTS")
        if not info:
            return False, []
        try:
            return True, list(info["input"]["required"]["model"][0])
        except (KeyError, IndexError, TypeError):
            return True, []

    async def running_comfy_python(self):
        """The python.exe of the ComfyUI that answers on our port (the user's own portable build): its folder tells where custom_nodes is."""
        try:
            port = int(str(self.comfy).rsplit(":", 1)[-1].strip("/"))
        except ValueError:
            return None
        cmd = f"(Get-Process -Id (Get-NetTCPConnection -LocalPort {port} -State Listen | Select-Object -First 1).OwningProcess).Path"
        try:
            proc = await asyncio.create_subprocess_exec("powershell", "-NoProfile", "-NonInteractive", "-Command", cmd, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.DEVNULL, creationflags=engine.CREATE_NO_WINDOW)
            out, _ = await asyncio.wait_for(proc.communicate(), 20)
        except (OSError, asyncio.TimeoutError):
            return None
        path = Path(out.decode("utf-8", "ignore").strip().splitlines()[-1].strip()) if out.strip() else None
        return path if path and path.name.lower() == "python.exe" and path.is_file() else None

    async def h_voice_progress(self, _req):
        """How far the download of the voice conversion model is: it lands in <ComfyUI>/models/tts/chatterbox, unfinished files end with .incomplete."""
        dl = getattr(self, "voice_dl", None)
        if dl:   # the program itself is completing the OmniVoice model
            return web.json_response({"downloading": True, "bytes": dl.get("done", 0), "total": dl.get("total", 0), "label": dl.get("label", "")})
        dirs = []
        if self.config.get("engine") == "managed" and self.comfy_root():
            dirs.append(self.comfy_root() / "ComfyUI" / "models" / "tts" / "chatterbox")
        py = getattr(self, "_vc_py", None) or await self.running_comfy_python()
        if py:
            self._vc_py = py
            dirs.append(py.parent.parent / "ComfyUI" / "models" / "tts" / "chatterbox")
        size, busy = 0, False
        for d in dirs:
            if not d.is_dir():
                continue
            for f in d.rglob("*"):
                if f.is_file():
                    try:
                        size += f.stat().st_size
                    except OSError:
                        continue
                    busy = busy or f.name.endswith(".incomplete")
        return web.json_response({"downloading": busy, "bytes": size, "total": 3_200_000_000})

    async def voice_vc_info(self):
        """The object_info of the voice conversion node (Chatterbox VC) or None when it is not installed."""
        try:
            _, oi = await self.comfy_json("GET", "/object_info/ChatterboxVC", timeout=aiohttp.ClientTimeout(total=15))
        except aiohttp.ClientError:
            return None
        return (oi or {}).get("ChatterboxVC") or None

    async def voice_vc_pack_dir(self, info):
        """Resolve the classic pack used by the VC node; don't guess a remote machine's disk."""
        if not info or voicelab.vc_pack_name(info) not in voicelab.VC_CLASSIC_NAMES:
            return None
        if self.rh() or urllib.parse.urlparse(self.comfy).hostname not in ("127.0.0.1", "localhost", "::1"):
            return None
        try:
            code, data = await self.comfy_json("GET", "/chatterbox/models", timeout=aiohttp.ClientTimeout(total=10))
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            code, data = 0, {}
        if code == 200 and isinstance(data, dict):
            for item in data.get("models") or []:
                path = Path(str(item.get("path") or ""))
                if item.get("name") in voicelab.VC_CLASSIC_NAMES and path.is_absolute() and path.is_dir() and path.name in voicelab.VC_CLASSIC_NAMES:
                    return path
            base = Path(str(data.get("models_root") or ""))
            if base.is_absolute() and base.name == "chatterbox" and base.parent.is_dir():
                for name in voicelab.VC_CLASSIC_NAMES:
                    if (base / name).is_dir():
                        return base / name
                return base / "chatterbox"
        nd = self.dlss_nodes_dir()
        if not nd:
            py = getattr(self, "_vc_py", None) or await self.running_comfy_python()
            if py:
                self._vc_py = py
                nd = py.parent.parent / "ComfyUI" / "custom_nodes"
        if nd and nd.is_dir() and (nd.parent / "models").is_dir():
            base = nd.parent / "models" / "tts" / "chatterbox"
            for name in voicelab.VC_CLASSIC_NAMES:
                if (base / name).is_dir():
                    return base / name
            return base / "chatterbox"
        return None

    async def voice_vc_files(self, info):
        directory = await self.voice_vc_pack_dir(info)
        if directory is None:
            return {"known": False, "missing": [], "ready": None}
        result = voicelab.vc_pack_status(directory)
        result["ready"] = not result["missing"]
        return result

    async def h_voice_vc_repair_status(self, _req):
        dl = getattr(self, "vc_repair_dl", None)
        return web.json_response({"downloading": bool(dl), **(dl or {})})

    async def h_voice_vc_repair(self, _req):
        """Explicit repair of the classic pack only. Reuse verified shared weights; never replace good files."""
        if getattr(self, "vc_repair_dl", None):
            return web.json_response({"error": "Докачка Chatterbox уже выполняется."}, status=409)
        if getattr(self, "voice_pid", None):
            return web.json_response({"error": "Дождитесь завершения текущей озвучки."}, status=409)
        # Claim the operation before awaiting path resolution to avoid double clicks.
        self.vc_repair_dl = {"done": 0, "total": 0, "label": "Проверяю комплект Chatterbox"}
        try:
            info = await self.voice_vc_info()
            directory = await self.voice_vc_pack_dir(info)
            if directory is None:
                return web.json_response({"error": "Не удалось найти локальную папку Chatterbox. Проверьте подключение ComfyUI и папку моделей."}, status=400)
            try: body=await _req.json()
            except Exception: body={}
            if body.get("path") and Path(body["path"]).resolve()!=directory.resolve():
                return web.json_response({"error":"Папка Chatterbox изменилась. Проверьте её ещё раз."},status=409)
            self.vc_repair_dl["path"]=str(directory)
            check = voicelab.vc_pack_status(directory)
            if not check["missing"]:
                return web.json_response({"ok": True, "missing": [], "downloaded": []})
            directory.mkdir(parents=True, exist_ok=True)
            restored = []
            for name in check["missing"]:
                if name not in voicelab.VC_SHARED_FILES:
                    continue
                source = directory.parent / "_shared" / name
                target = directory / name
                if not voicelab.vc_file_valid(source) or voicelab.vc_file_valid(target):
                    continue
                # Hardlink avoids duplicating a GB. Copy only if links are unsupported.
                tmp = directory / (name + ".h3repair.part")
                if tmp.exists():
                    tmp.unlink()   # only our own unfinished repair file
                try:
                    os.link(source, tmp)
                except OSError:
                    await asyncio.to_thread(shutil.copyfile, source, tmp)
                if not voicelab.vc_file_valid(target):
                    os.replace(tmp, target)
                else:
                    tmp.unlink(missing_ok=True)
                restored.append(name)
            missing = voicelab.vc_pack_status(directory)["missing"]
            if not missing:
                return web.json_response({"ok": True, "missing": [], "restored": restored, "downloaded": []})
            # Exact sizes from the official repository; fetch only the missing named files.
            api = engine.mirrored(f"https://huggingface.co/api/models/{voicelab.VC_REPO}/tree/main")
            async with self.session.get(api, proxy=engine.system_proxy(), timeout=aiohttp.ClientTimeout(total=40)) as response:
                if response.status != 200:
                    raise RuntimeError(f"Не удалось проверить список файлов Hugging Face (HTTP {response.status}).")
                tree = await response.json(content_type=None)
            sizes = {item["path"]: int((item.get("lfs") or {}).get("size") or item.get("size") or 0) for item in tree if item.get("type") == "file" and item.get("path") in voicelab.VC_REQUIRED_FILES}
            if any(sizes.get(name, 0) <= 0 for name in missing):
                raise RuntimeError("Официальный список неполный. Попробуйте позже.")
            self.vc_repair_dl.update(total=sum(sizes[name] for name in missing))
            completed, downloaded = 0, []
            for name in missing:
                target = directory / name
                size = sizes[name]
                if voicelab.vc_file_valid(target):
                    completed += size
                    continue
                part = target.with_name(target.name + ".h3repair.part")
                url = engine.mirrored(f"https://huggingface.co/{voicelab.VC_REPO}/resolve/main/{name}")
                self.vc_repair_dl["label"] = name
                for attempt in range(5):
                    have = part.stat().st_size if part.is_file() else 0
                    if have == size and voicelab.vc_file_valid(part):
                        break
                    if have >= size:
                        part.unlink(missing_ok=True)
                        have = 0
                    self.vc_repair_dl["done"] = completed + have
                    try:
                        async with self.session.get(url, headers={"Range": f"bytes={have}-"} if have else {}, proxy=engine.system_proxy(), timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=90)) as response:
                            if response.status not in (200, 206):
                                raise RuntimeError(f"HTTP {response.status}")
                            if response.status == 206:
                                if not response.headers.get("Content-Range", "").startswith(f"bytes {have}-"):
                                    raise RuntimeError("Сервер прислал неверный диапазон")
                            else:
                                have = 0
                            with part.open("ab" if have else "wb") as stream:
                                async for chunk in response.content.iter_chunked(1 << 20):
                                    stream.write(chunk)
                                    have += len(chunk)
                                    self.vc_repair_dl["done"] = completed + have
                        if have == size and voicelab.vc_file_valid(part):
                            break
                        raise RuntimeError("Файл получен не полностью")
                    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, RuntimeError) as exc:
                        if attempt == 4:
                            raise RuntimeError(f"Не удалось докачать {name}: {exc}. Уже скачанные данные сохранены.") from exc
                        await asyncio.sleep(min(10, 2 + attempt * 2))
                if not part.is_file() or part.stat().st_size != size or not voicelab.vc_file_valid(part):
                    raise RuntimeError(f"Файл {name} не прошёл проверку.")
                if not voicelab.vc_file_valid(target):
                    os.replace(part, target)
                    downloaded.append(name)
                else:
                    part.unlink(missing_ok=True)
                completed += size
                self.vc_repair_dl["done"] = completed
            remaining = voicelab.vc_pack_status(directory)["missing"]
            if remaining:
                raise RuntimeError("В комплекте ещё не хватает: " + ", ".join(remaining))
            return web.json_response({"ok": True, "missing": [], "restored": restored, "downloaded": downloaded})
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            return web.json_response({"error": str(exc)}, status=502)
        finally:
            self.vc_repair_dl = None

    async def h_voice_status(self, _req):
        if self.rh():
            return web.json_response({"ready": False, "state": "cloud", "reason": "Voice Lab работает на этом компьютере, а сейчас включено облако RunningHub."})
        have, models = await self.voice_model_options()
        if have is None:
            return web.json_response({"ready": False, "state": "offline", "reason": "ComfyUI не запущен.",
                                      "drama3": {"ready": False, "files": voicelab.DRAMA3_FILES}})
        drama = await self.drama3_status()
        if not have:
            nd = self.dlss_nodes_dir()
            if nd and (nd / voicelab.VOICE_PACK["name"]).is_dir():   # the files are there, but the node did not load: say why (the engine log tells)
                tail = self.process.log_tail(400) if self.process else ""
                why = next((ln.strip() for ln in reversed(tail.splitlines()) if "[OmniVoice]" in ln and ("fail" in ln.lower() or "missing" in ln.lower() or "broken" in ln.lower())), "")
                return web.json_response({"ready": False, "state": "nonode", "installed": True, "drama3": drama,
                                          "reason": "Модуль OmniVoice установлен, но не запускается" + (f": {why}" if why else "") + ". Нажмите кнопку «Установить модуль голоса»: я сама доустановлю всё недостающее. Потом нажмите «Перезапустить программу», и всё заработает."})
            return web.json_response({"ready": False, "state": "nonode", "reason": "Модуль OmniVoice пока не установлен.", "models": [], "downloaded": False, "vc": False, "drama3": drama})
        local = [m for m in models if "auto download" not in m]
        vc_info = await self.voice_vc_info()
        vc_files = await self.voice_vc_files(vc_info) if vc_info else {"known": False, "missing": [], "ready": None}
        voice_folder=await self.voice_models_dir() if urllib.parse.urlparse(self.comfy).hostname in ("127.0.0.1","localhost","::1") else None
        return web.json_response({"ready": True, "model": voicelab.pick_model(models), "models": models, "downloaded": bool(local), "vc": bool(vc_info), "vc_files": vc_files, "voice_folder":str(voice_folder) if voice_folder else "", "drama3": drama})

    async def h_drama3_status(self, _req):
        if self.rh():
            result = {"ready": False, "connection": "cloud", "reason": "Подключите локальный ComfyUI для Fish Audio.",
                      "files": voicelab.DRAMA3_FILES}
        else:
            try:
                result = await self.drama3_status()
            except Exception as exc:
                result = {"ready": False, "connection": "error", "files": voicelab.DRAMA3_FILES,
                          "reason": f"Не удалось проверить ноды Fish Audio. {exc}"}
            if result["connection"] == "connected":
                try:
                    result.update(await self.drama3_locations(result))
                except Exception as exc:
                    result["path_warning"] = f"Не удалось определить папки ComfyUI. {exc}"
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def h_drama3_local(self, req):
        if req.content_type != "application/json" or req.headers.get("X-Workspace") != "voice":
            raise web.HTTPForbidden()
        body = await req.json()
        try:
            raw = str(body.get("path") or "").strip().strip('"')
            path = Path(raw)
            if not path.is_absolute() or raw.startswith(("//", "\\\\")):
                raise ValueError("Укажите полный путь на локальном диске.")
            if body.get("action") == "scan":
                if not path.is_dir():
                    raise ValueError("Папка не найдена.")
                found, limited = await asyncio.to_thread(voicelab.drama_scan, path)
                return web.json_response({"found": found, "limited": limited})
            if self.rh() or urllib.parse.urlparse(self.comfy).hostname not in ("127.0.0.1", "localhost", "::1"):
                raise ValueError("Для подключения файла нужен локальный ComfyUI.")
            key = voicelab.drama_component(path.name)
            if not key or not path.is_file() or not path.stat().st_size or body.get("action") != "link":
                raise ValueError("Выберите существующий файл Drama 3 или Qwen3-ASR в формате safetensors.")
            inventory = await self.drama3_status()
            if not inventory.get("nodes"):
                raise ValueError(inventory.get("reason") or "Проверьте подключение ComfyUI.")
            locations = await self.drama3_locations(inventory)
            for name, full in locations["file_paths"][key].items():
                if Path(full).is_file() and path.samefile(full):
                    return web.json_response({"key": key, "name": name})
            category = {"models": "diffusion_models", "codecs": "vae", "asr": "asr"}[key]
            folder = locations["download_folders"][category]
            if not folder or folder != body.get("folder"):
                raise ValueError("Проверьте папки локального ComfyUI и обновите список файлов.")
            name = await asyncio.to_thread(voicelab.drama_link, path, Path(folder))
            return web.json_response({"key": key, "name": name})
        except (ValueError, OSError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def drama3_locations(self, inventory):
        """Use ComfyUI's folder order and path index, including extra_model_paths.yaml."""
        categories = {"models": "diffusion_models", "codecs": "vae", "asr": "asr"}
        local = urllib.parse.urlparse(self.comfy).hostname in ("127.0.0.1", "localhost", "::1")
        async def model_info(suffix=""):
            try:
                status, data = await self.comfy_json("GET", "/experiment/models" + suffix,
                                                     timeout=aiohttp.ClientTimeout(total=4))
                if status == 200 and isinstance(data, list):
                    return data
            except Exception:
                pass
            return []

        kinds = await model_info()
        folders = {kind["name"]: [p for p in (kind.get("folders") or []) if isinstance(p, str) and p]
                   for kind in kinds if isinstance(kind, dict) and "name" in kind}
        base = None
        if local and not all(folders.get(category) for category in categories.values()):
            base, _ = await self.comfy_dirs()
        paths, targets = {}, {}
        async def file_locations(key, category):
            candidates = folders.get(category) or ([str(base / category)] if base else [])
            targets[category] = next((folder for folder in candidates if local and Path(folder).is_dir()), "")
            if local and not targets[category] and base and not folders.get(category):
                targets[category] = str(base / category)
            names = set(inventory.get(key) or [])
            entries = await model_info("/" + category) if names and candidates else []
            file_paths = {}
            for item in entries:
                if not isinstance(item, dict):
                    continue
                index = item.get("pathIndex")
                name = item.get("name")
                if name in names and isinstance(index, int) and 0 <= index < len(candidates):
                    folder = candidates[index]
                    path_type = PureWindowsPath if PureWindowsPath(folder).drive else PurePosixPath
                    file_paths.setdefault(name, str(path_type(folder).joinpath(*re.split(r"[/\\]", name))))
            if local:
                for name in names - file_paths.keys():
                    relative = Path(*re.split(r"[/\\]", name))
                    for folder in candidates:
                        candidate = Path(folder) / relative
                        if candidate.is_file():
                            file_paths[name] = str(candidate)
                            break
            paths[key] = file_paths

        await asyncio.gather(*(file_locations(key, category) for key, category in categories.items()))
        return {"file_paths": paths, "download_folders": targets}

    async def drama3_status(self):
        """The Drama 3 node/model choices exposed by the user's external ComfyUI."""
        result = {"ready": False, "models": [], "codecs": [], "asr": [], "reason": "", "files": voicelab.DRAMA3_FILES}
        nodes = voicelab.DRAMA3_NODES + voicelab.DRAMA3_CLONE_NODES + voicelab.DRAMA3_ASR_NODES

        async def node_info(name):
            _, data = await self.comfy_json("GET", f"/object_info/{name}", timeout=aiohttp.ClientTimeout(total=10))
            return (data or {}).get(name)

        responses = await asyncio.gather(*(node_info(name) for name in nodes), return_exceptions=True)
        info = {name: data for name, data in zip(nodes, responses) if isinstance(data, dict)}
        missing = [name for name in voicelab.DRAMA3_NODES if name not in info]
        result["connection"] = "offline" if all(isinstance(response, Exception) for response in responses) else "connected"
        result["nodes"] = not missing
        if missing:
            result["reason"] = ("ComfyUI не ответил на проверку. Проверьте подключение и попробуйте снова."
                                if result["connection"] == "offline"
                                else "В ComfyUI не найдены ноды: " + ", ".join(missing))
        try:
            workflow = voicelab.load_drama3_workflow()
        except ValueError as e:
            result["reason"] = str(e)
            return result

        generation = workflow["6"]["inputs"]
        reference = workflow["4"]["inputs"]
        result["settings"] = {key: generation[key] for key in (
            "seed", "temperature", "top_p", "top_k", "max_frames", "split_long_text", "speakers"
        )}
        result["settings"].update(
            shorten_long_pauses=workflow["7"]["inputs"]["shorten_long_pauses"],
            expert_cache_gb=workflow["2"]["inputs"]["expert_cache_gb"],
            reference_trim=reference["trim"], reference_length=reference["length"],
        )
        result["defaults"] = {}
        for key, node, field, pattern in (("models", "2", "model_name", r"drama[-_ ]?3"),
                                          ("codecs", "3", "codec_name", r"drama[-_ ]?3"),
                                          ("asr", "9", "model_name", r"qwen3[-_ ]?asr")):
            spec = info.get(workflow[node]["class_type"], {}).get("input", {}).get("required", {}).get(field, [])
            options = spec[0] if spec and isinstance(spec[0], list) else spec[1].get("options") if spec and len(spec) > 1 and isinstance(spec[1], dict) else []
            options = options or []
            choices = [name for name in options if isinstance(name, str) and name.lower().endswith(".safetensors")
                       and re.search(pattern, re.split(r"[/\\]", name)[-1], re.I)]
            result[key] = choices
            expected = workflow[node]["inputs"][field].replace("\\", "/")
            result["defaults"][key] = next((name for name in choices if name.replace("\\", "/") == expected),
                next((name for name in choices if name.replace("\\", "/").rsplit("/", 1)[-1] == expected.rsplit("/", 1)[-1]), ""))
        result["clone"] = all(name in info for name in voicelab.DRAMA3_CLONE_NODES)
        result["ready"] = bool(result["nodes"] and result["models"] and result["codecs"])
        if result["nodes"] and not result["ready"]:
            absent = [label for key, label in (("models", "модель Drama 3"), ("codecs", "кодек Drama 3")) if not result[key]]
            result["reason"] = "В ComfyUI не найдены файлы: " + ", ".join(absent)
        if not all(name in info for name in voicelab.DRAMA3_ASR_NODES):
            result["asr"] = []
        return result

    async def h_drama3_download_status(self, _req):
        return web.json_response(getattr(self, "drama3_download", {}))

    async def h_drama3_download(self, req):
        body = await req.json()
        name = body.get("file")
        entry = voicelab.DRAMA3_FILES.get(name) if isinstance(name, str) else None
        if not entry:
            return web.json_response({"error": "Неизвестный файл Fish Audio."}, status=400)
        if self.rh():
            return web.json_response({"error": "Для загрузки подключите локальный ComfyUI."}, status=400)
        locations = await self.drama3_locations({})
        folder = locations["download_folders"][entry["folder"]]
        if not folder:
            return web.json_response({"error": "Не удалось определить папку загрузки. Проверьте подключение к локальному ComfyUI."}, status=400)
        if body.get("folder") != folder:
            return web.json_response({"error": "Папка загрузки изменилась. Нажмите «Проверить наличие файлов» и повторите загрузку."}, status=409)
        if getattr(self, "drama3_task", None) and not self.drama3_task.done():
            return web.json_response({"error": "Дождитесь окончания текущей загрузки Fish Audio."}, status=409)
        state = self.drama3_download = {"state": "running", "file": name, "done": 0}
        dest = Path(folder) / name

        async def emit(event):
            if event.get("total") and event.get("done") is not None:
                state.update(done=event["done"], total=event["total"])

        self.drama3_installer = inst = engine.Installer(ROOT, self.session, emit)

        async def run():
            try:
                await inst.download(entry["url"], dest, "drama3", name, int(entry["size"] * 10**9))
                state.update(state="done", message=f"Файл в папке {dest.parent}.")
            except engine.Cancelled:
                state.update(state="stopped", message="Загрузка остановлена. При повторном запуске она продолжится.")
            except Exception as exc:
                state.update(state="error", message=str(exc)[:300])

        self.drama3_task = asyncio.create_task(run())
        return web.json_response(state)

    async def h_drama3_download_cancel(self, _req):
        if getattr(self, "drama3_installer", None):
            self.drama3_installer.cancelled = True
        return web.json_response({"ok": True})

    async def h_voice_install(self, req):
        """Puts the OmniVoice node pack into custom_nodes and installs its python packages (the node's own install.py).
        ComfyUI has to be restarted afterwards: it reads custom_nodes only at start."""
        import zipfile
        try:
            body = await req.json()
        except Exception:
            body = {}
        nodes_dir = self.dlss_nodes_dir()
        auto_py = None
        if not nodes_dir and not body.get("dir"):   # the user's own ComfyUI: find it by the running process (python_embeded\\python.exe next to ComfyUI\\custom_nodes)
            auto_py = await self.running_comfy_python()
            cand = auto_py.parent.parent / "ComfyUI" / "custom_nodes" if auto_py else None
            if cand and cand.is_dir():
                nodes_dir = cand
                self.config.update(own_comfy_dir=str(auto_py.parent.parent))
        if not nodes_dir:
            raw = str(body.get("dir") or self.config.get("own_comfy_dir") or "").strip().strip('"')
            base = Path(raw) if raw else None
            nodes_dir = next((c for c in (base / "custom_nodes", base / "ComfyUI" / "custom_nodes") if c.is_dir()), None) if base else None
            if not nodes_dir:
                return web.json_response({"error": "Не нашла папку custom_nodes вашего ComfyUI. Укажите папку ComfyUI (где лежит custom_nodes)."}, status=400)
            self.config.update(own_comfy_dir=raw)
        pack_name = body.get("pack")
        pack = voicelab.DRAMA3_PACK if pack_name == "drama3" else (voicelab.VC_PACK if pack_name == "vc" else voicelab.VOICE_PACK)
        target = nodes_dir / pack["name"]
        managed = self.config.get("engine") == "managed"
        root = self.comfy_root() if managed else None
        cands = [nodes_dir.parent.parent / "python_embeded" / "python.exe", nodes_dir.parent / "python_embeded" / "python.exe"]
        if root:
            cands.insert(0, root / "python_embeded" / "python.exe")
        py = auto_py or next((c for c in cands if c.exists()), None)
        if not target.exists():
            zpath = nodes_dir.parent / f'_h3_{pack["name"]}.zip'
            ok = False
            for url in (f'https://github.com/{pack["repo"]}/archive/{pack["commit"]}.zip', f'https://codeload.github.com/{pack["repo"]}/zip/{pack["commit"]}'):
                try:
                    async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=300)) as r:
                        if r.status != 200:
                            continue
                        zpath.write_bytes(await r.read())
                    with zipfile.ZipFile(zpath) as z:
                        top = z.namelist()[0].split("/")[0]
                        z.extractall(nodes_dir)
                    (nodes_dir / top).rename(target)
                    ok = True
                    break
                except Exception as e:
                    print(f"Voice Lab: {type(e).__name__}: {e}", file=sys.stderr)
            zpath.unlink(missing_ok=True)
            if not ok:
                return web.json_response({"error": "Не удалось скачать модуль голоса. Проверьте интернет и попробуйте ещё раз."}, status=502)
        pip_ok = None
        script = ["-s", str(target / "install.py")] if (target / "install.py").is_file() else \
            (["-s", "-m", "pip", "install", "-r", str(target / "requirements.txt")] if (target / "requirements.txt").is_file() else None)   # Chatterbox has only a requirements file
        if py and script:
            extra = {"env": engine.local_env(root)} if root else {}
            proc = await asyncio.create_subprocess_exec(str(py), *script, cwd=str(target),
                                                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                                                        creationflags=engine.CREATE_NO_WINDOW, **extra)
            try:
                await asyncio.wait_for(proc.wait(), 1500)
                pip_ok = proc.returncode == 0
            except asyncio.TimeoutError:
                proc.kill()
                pip_ok = False
        if py and pack is voicelab.VOICE_PACK:
            if not await self.voice_pip_fix(py, root):
                pip_ok = False
        if py and pack is voicelab.VC_PACK:
            if not await self.vc_pip_fix(py, root):
                pip_ok = False
        restarted = False
        if managed and self.process and body.get("restart"):
            try:
                await asyncio.to_thread(self.process.stop)
                await asyncio.to_thread(self.process.start)
                restarted = True
            except Exception:
                restarted = False
        return web.json_response({"ok": True, "pip": pip_ok, "python_found": bool(py), "managed": managed, "restarted": restarted})

    async def vc_pip_fix(self, py, root):
        """«Своя интонация» (Chatterbox VC): its watermark library `perth` needs `pkg_resources`, which new setuptools no longer has; then
        `perth.PerthImplicitWatermarker` is silently missing («module 'perth' has no attribute 'PerthImplicitWatermarker'»). An older setuptools
        brings pkg_resources back. True when perth works afterwards."""
        extra = {"env": engine.local_env(root)} if root else {}

        async def run_py(*args, timeout=600):
            p = await asyncio.create_subprocess_exec(str(py), "-s", *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                                                     creationflags=engine.CREATE_NO_WINDOW, **extra)
            _, err = await asyncio.wait_for(p.communicate(), timeout)
            return p.returncode, err.decode("utf-8", "ignore")
        check = "import perth; assert getattr(perth, 'PerthImplicitWatermarker', None) is not None"
        try:
            if (await run_py("-c", check, timeout=180))[0] == 0:
                return True
            if (await run_py("-m", "pip", "install", "setuptools<81"))[0] != 0:
                return False
            return (await run_py("-c", check, timeout=180))[0] == 0
        except (OSError, asyncio.TimeoutError) as e:
            print(f"Voice Lab (VC) packages: {type(e).__name__}: {e}", file=sys.stderr)
            return False

    async def voice_pip_fix(self, py, root):
        """The node installs «omnivoice» with --no-deps, so some of its libraries are missing: Python 3.13 has no built-in «audioop» (pydub fails with
        «No module named pyaudioop»: audioop-lts brings it back), and transformers needs «accelerate» to load the model (device_map).
        Then anything else the import still lacks is installed one by one («No module named X»). True when everything is in place."""
        extra = {"env": engine.local_env(root)} if root else {}
        ok = True

        async def run_py(*args, timeout=600):
            p = await asyncio.create_subprocess_exec(str(py), "-s", *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                                                     creationflags=engine.CREATE_NO_WINDOW, **extra)
            _, err = await asyncio.wait_for(p.communicate(), timeout)
            return p.returncode, err.decode("utf-8", "ignore")
        try:
            for pkg, mod in (("audioop-lts", "audioop"), ("accelerate", "accelerate")):
                if (await run_py("-c", f"import {mod}", timeout=120))[0] != 0:
                    if (await run_py("-m", "pip", "install", pkg))[0] != 0:
                        ok = False
            tried = set()
            for _ in range(6):
                rc, err = await run_py("-c", "import omnivoice", timeout=300)
                m = re.search(r"No module named '([A-Za-z0-9_\-]+)", err)
                if rc == 0 or not m or m.group(1) in tried:
                    if rc != 0:
                        ok = False
                    break
                if m.group(1) in ("omnivoice", "torch", "torchaudio", "torchvision"):   # never pulled in here: omnivoice pins its own torch and would replace the GPU build
                    ok = False
                    break
                name = {"pyaudioop": "audioop-lts", "yaml": "pyyaml", "cv2": "opencv-python-headless"}.get(m.group(1), m.group(1))
                tried.add(m.group(1))
                if (await run_py("-m", "pip", "install", name))[0] != 0:
                    ok = False
                    break
        except (OSError, asyncio.TimeoutError) as e:
            print(f"Voice Lab packages: {type(e).__name__}: {e}", file=sys.stderr)
            ok = False
        return ok

    # ---------- Reference Lab (see reflab.py) ----------

    async def h_reflab_folder(self, _req):
        d = self.reflab.root
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))
        return web.json_response({"ok": True})

    async def h_reflab_describe(self, req):
        """«Описать»: the agent's model looks at the pictures and writes a short 'who' phrase and the features to keep."""
        local_only = req.path == "/api/refmodes/describe"
        if local_only and self.remote():
            raise web.HTTPBadRequest(text="Для описания карточки по фото переключите Агент на локальную модель в разделе «LLM».")
        try:
            body = await req.json()
        except ValueError:
            raise web.HTTPBadRequest(text="Не удалось прочитать данные")
        imgs = [u for u in (body.get("images") or [])[:4] if isinstance(u, str) and u.startswith("data:image")]
        typ = body.get("type")
        if typ not in reflab.TYPES and not (local_only and typ == "vehicle"):
            typ = "character"
        if not imgs:
            raise web.HTTPBadRequest(text="Сначала добавьте картинку: по ней программа составит описание")
        remote = not local_only and bool(self.remote())
        if self.jobs and not remote:
            raise web.HTTPBadRequest(text="Идёт генерация: описание можно будет сделать, когда она закончится.")
        variant = await self.llm_variant()
        if not remote and not self.llm.installed(variant):
            raise web.HTTPBadRequest(text="Модель агента ещё не скачана: её можно скачать на странице «LLM». Пока впишите описание вручную.")
        if not remote and not self.llm.vision(variant):
            raise web.HTTPBadRequest(text="У выбранной модели агента нет файла «зрения» (mmproj): она не видит картинки. Впишите описание вручную.")
        if not remote and not self.llm.alive():
            try:
                await self.comfy_json("POST", "/free", json={"unload_models": True, "free_memory": True})
            except Exception:
                pass
            self.llm.start(variant)
            await ag.wait_ready(self.session, self.llm)
        what = {"character": "the person or creature", "object": "the object", "location": "the place", "vehicle": "the vehicle"}[typ]
        ask = (f"Look at the picture(s): {what} is shown. Reply with ONLY a JSON object with two string fields. "
               '"who": one short English noun phrase starting with "the" (like "the man in a dark denim jacket"). '
               '"features": one English sentence listing what must stay the same in every view (colours, materials, clothes, marks, shapes, style). '
               "No other text.")
        if local_only:
            ask += (" Describe only visible traits. Do not guess a person's identity, eye colour, or details not visible in the pictures."
                    " If the photos show different outfits, mention only consistent traits.")
        payload = {"messages": [{"role": "user", "content": [{"type": "text", "text": ask}] + [{"type": "image_url", "image_url": {"url": u}} for u in imgs]}],
                   "stream": False, "temperature": 0.3, "chat_template_kwargs": {"enable_thinking": False}, "thinking_budget_tokens": 0}
        try:
            timeout = aiohttp.ClientTimeout(total=240)
            # Card photos are sent directly to the local model, even if API settings change mid-request.
            response = (self.session.post(self.llm.url + "/v1/chat/completions", json=payload, timeout=timeout)
                        if local_only else self.llm_post(payload, timeout=timeout))
            async with response as r:
                if r.status != 200:
                    raise RuntimeError(f"ошибка {r.status}")
                text = (await r.json())["choices"][0]["message"].get("content") or ""
        except Exception as e:
            raise web.HTTPBadGateway(text=f"Не удалось описать картинку ({e}). Впишите описание вручную.")
        m = re.search(r"\{.*\}", text, re.S)
        try:
            d = json.loads(m.group(0)) if m else {}
        except ValueError:
            d = {}
        who, feats = reflab.clean(d.get("who"), 300), reflab.clean(d.get("features"), 1200)
        if not local_only and not who and not feats:
            who = reflab.clean(text, 300)
        return web.json_response({"who": who, "features": feats})

    @staticmethod
    def drama3_event(render, event, data):
        node = str(data.get("node"))
        stage = render["nodes"].get(node)
        if event == "execution_start":
            render["stage"] = "load"
        elif event == "executing" and stage:
            render["stage"] = stage
        elif event == "progress" and (stage == "synthesize" or (node == "None" and render["stage"] == "synthesize")):
            value, total = data.get("value"), data.get("max")
            if isinstance(value, (int, float)) and isinstance(total, (int, float)) and 0 <= value <= total and total > 0:
                now = time.monotonic()
                previous = render.get("sample")
                if not previous or previous[1] != total or value < previous[0]:
                    render["sample"] = (value, total, now)
                    render.pop("eta", None)
                elif value > previous[0] and value - previous[0] >= max(3, total * 0.03) and now - previous[2] >= 2:
                    render["eta"] = round((now - previous[2]) / (value - previous[0]) * (total - value))
                render.update(stage="synthesize", value=value, total=total)
        elif event == "execution_success":
            render["stage"] = "save"

    async def h_drama3_render_progress(self, req):
        render = getattr(self, "drama3_render", None)
        if not render or render["id"] != req.match_info["id"]:
            return web.json_response({}, headers={"Cache-Control": "no-store"})
        data = {key: render[key] for key in ("stage", "value", "total") if key in render}
        if render["stage"] == "synthesize" and "eta" in render:
            data["eta"] = render["eta"]
        if render.get("cancel"):
            data["stage"] = "stopping"
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def cancel_drama3_prompt(self, render):
        pid = render.get("pid")
        if not pid:
            return
        await self.comfy_json("POST", "/queue", json={"delete": [pid]})
        _, queue = await self.comfy_json("GET", "/queue")
        if any(item[1] == pid for item in (queue or {}).get("queue_running", [])):
            await self.comfy_json("POST", "/interrupt", json={"prompt_id": pid})

    async def h_drama3_render_cancel(self, req):
        render = getattr(self, "drama3_render", None)
        active = bool(render and render["id"] == req.match_info["id"])
        if active:
            render["cancel"] = True
        return web.json_response({"ok": True, "active": active})

    async def h_voice_cancel(self, _req):
        self.voice_stop = True
        pid = getattr(self, "voice_pid", None)
        if pid:
            await self.comfy_json("POST", "/queue", json={"delete": [pid]})   # still waiting in line
            await self.comfy_json("POST", "/interrupt", json={"prompt_id": pid})   # already running
        else:
            await self.comfy_json("POST", "/interrupt", json={})
        return web.json_response({"ok": True})

    async def voice_upload(self, raw, suffix):
        data = aiohttp.FormData()
        name = f"h3v_{uuid.uuid4().hex[:8]}{suffix or '.wav'}"
        data.add_field("image", raw, filename=name, content_type="application/octet-stream")
        data.add_field("subfolder", "h3studio")
        data.add_field("type", "input")
        status, res = await self.comfy_json("POST", "/upload/image", data=data)
        if status != 200:
            raise web.HTTPBadGateway(text="Не удалось передать звук в ComfyUI")
        return f'{res["subfolder"]}/{res["name"]}' if res.get("subfolder") else res["name"]

    VOICE_REPOS = {"OmniVoice-bf16": "drbaph/OmniVoice-bf16", "OmniVoice": "k2-fsa/OmniVoice"}

    async def voice_models_dir(self):
        """<ComfyUI>/models/omnivoice of the ComfyUI we work with (own or the user's), or None when we cannot tell where it is."""
        cands = []
        if self.config.get("engine") == "managed" and self.comfy_root():
            cands.append(self.comfy_root() / "ComfyUI" / "models")
        py = getattr(self, "_vc_py", None) or await self.running_comfy_python()
        if py:
            self._vc_py = py
            cands.append(py.parent.parent / "ComfyUI" / "models")
        for c in cands:
            if c.is_dir():
                return c / "omnivoice"
        return None

    async def voice_model_fix(self, name):
        """The node counts a model folder as downloaded as soon as it holds config.json, so an interrupted download (no model.safetensors,
        no audio_tokenizer) is never repeated and every speech fails. Here the folder is checked against the file list of the repository and
        the missing or short files are downloaded again (resumable, through the mirror when the user chose one)."""
        name = str(name or "").replace(" (auto download)", "")
        repo = self.VOICE_REPOS.get(name)
        base = await self.voice_models_dir() if repo else None
        if not base:
            return
        dest = base / name
        api = engine.mirrored(f"https://huggingface.co/api/models/{repo}/tree/main?recursive=1")
        try:
            async with self.session.get(api, proxy=engine.system_proxy(), timeout=aiohttp.ClientTimeout(total=40)) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
                tree = await r.json(content_type=None)
        except Exception as e:
            if dest.is_dir() and (dest / "model.safetensors").is_file() and (dest / "audio_tokenizer" / "model.safetensors").is_file():
                return   # cannot check, but the main files are there
            raise RuntimeError(f"Не удалось узнать список файлов модели голоса ({str(e)[:80]}). Проверьте интернет или включите зеркало Hugging Face в настройках.")
        files = [(t["path"], int((t.get("lfs") or {}).get("size") or t.get("size") or 0)) for t in tree if t.get("type") == "file" and not t["path"].endswith((".gitattributes", "README.md"))]
        todo = []
        for rel, size in files:
            f = dest / rel
            if not f.is_file() or (size and f.stat().st_size != size):
                todo.append((rel, size))
        if not todo:
            return
        total = sum(s for _, s in todo)
        self.voice_dl = {"label": "Докачиваем модель голоса", "done": 0, "total": total, "path": str(dest)}
        try:
            for rel, size in todo:
                f = dest / rel
                url = engine.mirrored(f"https://huggingface.co/{repo}/resolve/main/{rel}")
                f.parent.mkdir(parents=True, exist_ok=True)
                part = f.with_name(f.name + ".part")
                if f.exists():
                    f.unlink()
                for attempt in range(30):   # a break of the connection: wait and go on from the saved .part
                    have = part.stat().st_size if part.exists() else 0
                    try:
                        async with self.session.get(url, headers={"Range": f"bytes={have}-"} if have else {}, proxy=engine.system_proxy(), timeout=aiohttp.ClientTimeout(sock_read=120)) as r:
                            if r.status == 416:
                                break
                            if r.status not in (200, 206):
                                raise RuntimeError(f"HTTP {r.status}")
                            if r.status == 200:
                                have = 0
                            with open(part, "ab" if have else "wb") as out:
                                async for chunk in r.content.iter_chunked(1 << 20):
                                    out.write(chunk)
                                    self.voice_dl["done"] = self.voice_dl.get("done", 0) + len(chunk)
                            break
                    except Exception as e:
                        if attempt == 29:
                            raise RuntimeError(f"Не удалось скачать {rel}: {str(e)[:80]}")
                        await asyncio.sleep(min(20, 3 + attempt * 2))
                if size and part.stat().st_size != size:
                    part.unlink(missing_ok=True)
                    raise RuntimeError(f"Файл {rel} скачался не полностью. Нажмите «Озвучить» ещё раз.")
                part.replace(f)
        finally:
            self.voice_dl = None

    async def generate_drama3(self, render, text, p, files, sample):
        drama = await self.drama3_status()
        if not drama["ready"]:
            return web.json_response({"error": drama.get("reason") or "Fish Audio Drama 3 не готова в ComfyUI."}, status=400)
        for field, key in (("drama_model", "models"), ("drama_codec", "codecs"), ("drama_asr", "asr")):
            if p.get(field) and p[field] not in drama[key]:
                return web.json_response({"error": f"ComfyUI больше не видит {p[field]}. Проверьте наличие файлов и выберите модель снова."}, status=400)
        def selected(field, key):
            value = p.get(field)
            options = drama[key]
            return value if value in options else drama["defaults"][key] or next(iter(options), "")

        model_name = selected("drama_model", "models")
        codec_name = selected("drama_codec", "codecs")
        asr_name = selected("drama_asr", "asr")
        transcript = str(p.get("ref_text") or "").strip()
        cast = None
        ref = ""
        try:
            if p.get("drama_mode") == "dialog":
                roles = p.get("drama_cast")
                if not isinstance(roles, list) or not all(isinstance(role, dict) for role in roles):
                    raise ValueError("Укажите персонажей для диалога.")
                used_slots = {slot for slot, _ in voicelab.drama3_dialog_lines(text, len(roles))}
                cast = [{} for _ in roles]
                for slot in sorted(used_slots):
                    role = roles[slot]
                    description = " ".join(str(role.get("description") or "").split())
                    if len(description.encode("utf-8")) > 220:
                        raise ValueError(f"Персонаж {slot + 1}: сократите описание голоса до одной короткой фразы о тембре и манере речи.")
                    key = f"drama_role_{slot}"
                    words = str(role.get("transcript") or "").strip()
                    if role.get("ref_saved") or key in files:
                        if not drama["clone"]:
                            raise ValueError(f"Персонаж {slot + 1}: установите ноды клонирования Drama 3.")
                        if not words and not asr_name:
                            raise ValueError(f"Персонаж {slot + 1}: впишите расшифровку образца или подключите Qwen3-ASR.")
                    cast[slot] = {"audio": "", "transcript": words, "description": description}
                for slot in sorted(used_slots):
                    cast[slot]["audio"] = await sample(f"drama_role_{slot}", roles[slot].get("ref_saved"))
            else:
                if p.get("ref_saved") or "ref" in files:
                    if not drama["clone"]:
                        raise ValueError("В ComfyUI не загружены ноды клонирования Drama 3.")
                    if not transcript and not asr_name:
                        raise ValueError("Для клонирования впишите точную расшифровку или подключите Qwen3-ASR.")
                ref = await sample("ref", p.get("ref_saved"))
                if p.get("drama_mode") == "clone" and not ref:
                    raise ValueError("Загрузите образец для клонирования.")
            graph = voicelab.drama3_graph(text, p, model_name, codec_name, ref, transcript, asr_name, cast=cast)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        if render.get("cancel"):
            return web.json_response({"error": "Остановлено"}, status=499)
        stages = {
            "Drama3Loader": "load", "Drama3CodecLoader": "load", "Drama3LoadReferenceAudio": "reference",
            "Drama3EncodeVoice": "reference", "Qwen3ASRLoader": "asr", "Qwen3ASRTranscribe": "asr",
            "Drama3Generate": "synthesize", "Drama3Decode": "decode", "SaveAudio": "save",
        }
        render["nodes"] = {node: stages.get(spec["class_type"], "load") for node, spec in graph.items()}
        await self.stop_llm()
        if render.get("cancel"):
            return web.json_response({"error": "Остановлено"}, status=499)
        render["stage"] = "queued"
        status, res = await self.comfy_json("POST", "/prompt", json={"prompt": graph, "client_id": CLIENT_ID})
        if status != 200:
            return web.json_response({"error": comfy_error_text(res)}, status=400)
        pid = render["pid"] = self.voice_pid = res["prompt_id"]
        loop = asyncio.get_running_loop()
        end = loop.time() + 2400
        cancel_sent = False
        queue_check = loop.time() + 3
        while loop.time() < end:
            if render.get("cancel") and not cancel_sent:
                await self.cancel_drama3_prompt(render)
                cancel_sent = True
            if cancel_sent:
                _, queue = await self.comfy_json("GET", "/queue")
                if all(item[1] != pid for key in ("queue_running", "queue_pending") for item in (queue or {}).get(key, [])):
                    return web.json_response({"error": "Остановлено"}, status=499)
                await asyncio.sleep(1)
                continue
            await asyncio.sleep(1.5)
            if render.get("cancel"):
                continue
            _, hist = await self.comfy_json("GET", f"/history/{pid}")
            entry = (hist or {}).get(pid)
            if not entry:
                if render["stage"] == "queued" and loop.time() >= queue_check:
                    queue_check = loop.time() + 4
                    _, queue = await self.comfy_json("GET", "/queue")
                    if render["stage"] == "queued" and any(item[1] == pid for item in (queue or {}).get("queue_running", [])):
                        render["stage"] = "load"
                continue
            st = entry.get("status", {})
            if st.get("status_str") == "error":
                msgs = [m[1].get("exception_message", "") for m in st.get("messages", []) if m[0] == "execution_error"]
                return web.json_response({"error": "Не удалось сделать Fish Audio Drama 3: " + ((msgs[0] if msgs else "ошибка ComfyUI")[:600])}, status=500)
            audio = next((f for out in entry.get("outputs", {}).values() for f in out.get("audio", [])), None)
            if audio:
                render["stage"] = "save"
                async with self.session.get(self.comfy + "/view", params={"filename": audio["filename"], "subfolder": audio.get("subfolder", ""), "type": audio.get("type", "output")}) as r:
                    r.raise_for_status()
                    data = await r.read()
                meta = {"mode": "drama3", "text": text[:400], "seed": graph["6"]["inputs"]["seed"], "steps": None,
                        "params": {k: v for k, v in p.items() if k not in ("text", "render_id")}}
                if p.get("drama_mode") == "dialog" and p.get("drama_preview") is True:
                    meta["name"] = "Проба двух голосов"
                    meta["params"]["effective_max_frames"] = graph["6"]["inputs"]["max_frames"]
                take = self.voices.add_take(data, Path(audio["filename"]).suffix or ".flac", meta)
                return web.json_response(take)
        await self.cancel_drama3_prompt(render)
        return web.json_response({"error": "Озвучка Fish Audio Drama 3 заняла слишком много времени"}, status=504)

    async def h_voice_generate(self, req):
        """One speech: mode design / clone / dialog. Blocks until ComfyUI is done (the first run also downloads the model: minutes)."""
        if self.rh():
            return web.json_response({"error": "Voice Lab работает на этом компьютере, а сейчас включено облако."}, status=400)
        p, files = {}, {}
        try:
            async for field in await req.multipart():
                if field.name == "params":
                    p = json.loads((await field.read()).decode("utf-8"))
                elif field.name and field.filename:
                    raw = bytes(await field.read())
                    if len(raw) > voicelab.MAX_UPLOAD:
                        return web.json_response({"error": "Файл слишком большой (до 60 МБ)"}, status=400)
                    files[field.name] = (Path(field.filename).suffix.lower(), raw)
        except (ValueError, UnicodeDecodeError):
            return web.json_response({"error": "Не удалось прочитать данные"}, status=400)
        mode = p.get("mode")
        text = str(p.get("text") or "").strip()
        if not text and mode != "vc":
            return web.json_response({"error": "Напишите, что должен сказать голос"}, status=400)
        if len(text) > 20000:
            return web.json_response({"error": "Текст слишком длинный (до 20 000 знаков)"}, status=400)
        raws = {}
        async def sample(key, saved_id):
            if saved_id and str(saved_id).startswith("take:"):
                f = self.voices.out_path(str(saved_id)[5:])
                if not f: raise web.HTTPBadRequest(text="Этого варианта больше нет: он удалён")
                raws[key] = f.read_bytes(); return await self.voice_upload(raws[key], f.suffix)
            if saved_id:
                f = self.voices.path(str(saved_id))
                if not f: raise web.HTTPBadRequest(text="Этого сохранённого голоса больше нет")
                raws[key] = f.read_bytes(); return await self.voice_upload(raws[key], f.suffix)
            if key in files:
                if files[key][0] not in voicelab.AUD_EXT: raise web.HTTPBadRequest(text="Нужен звуковой файл (mp3, wav, flac, m4a, ogg)")
                raws[key] = files[key][1]; return await self.voice_upload(raws[key], files[key][0])
            return ""
        async def words_of(key, typed):
            typed = str(typed or "").strip()[:1000]
            if typed or key not in raws: return typed
            await self.llm_variant()
            if not self.speech_status()["ready"]:
                raise web.HTTPBadRequest(text="Впишите точную расшифровку образца вручную.")
            try: result, _, _ = await speech.transcribe(self.llm.root, raws[key], "auto", self.config.get("whisper_dir"))
            except Exception as e: raise web.HTTPBadRequest(text="Не удалось распознать слова в образце: " + str(e)[:200])
            if not result: raise web.HTTPBadRequest(text="В образце не слышно слов.")
            return result[:1000]
        if mode == "drama3":
            if getattr(self, "drama3_render", None):
                return web.json_response({"error": "Fish Audio уже озвучивает другую задачу."}, status=409)
            render = {"id": str(p.get("render_id") or uuid.uuid4().hex)[:64], "stage": "prepare", "nodes": {}}
            self.drama3_render = render
            try:
                return await self.generate_drama3(render, text, p, files, sample)
            finally:
                if getattr(self, "voice_pid", None) == render.get("pid"):
                    self.voice_pid = None
                self.drama3_render = None
        if mode == "vc":
            vc_info = await self.voice_vc_info()
            if not vc_info:
                return web.json_response({"error": "В ComfyUI нет модуля преобразования голоса (Chatterbox) или ComfyUI не запущен. Установите его на вкладке «Своя интонация»."}, status=400)
            if getattr(self, "vc_repair_dl", None):
                return web.json_response({"error": "Дождитесь окончания докачки модели Chatterbox."}, status=409)
            vc_files = await self.voice_vc_files(vc_info)
            if vc_files["known"] and vc_files["missing"]:
                return web.json_response({"error": "Комплект Chatterbox неполный: " + ", ".join(vc_files["missing"]) + ". Нажмите «Докачать недостающие файлы» на вкладке «Своя интонация».", "vc_files": vc_files}, status=400)
            models = []
        else:
            have, models = await self.voice_model_options()
            if not have:
                return web.json_response({"error": "В ComfyUI нет модуля OmniVoice или ComfyUI не запущен."}, status=400)
        model = p.get("model") if p.get("model") in models else voicelab.pick_model(models)

        raws = {}

        async def sample(key, saved_id):
            """A sample for cloning: an uploaded file or a saved voice -> the name inside ComfyUI."""
            if saved_id and str(saved_id).startswith("take:"):
                f = self.voices.out_path(str(saved_id)[5:])
                if not f:
                    raise web.HTTPBadRequest(text="Этого варианта больше нет: он удалён")
                raws[key] = f.read_bytes()
                return await self.voice_upload(raws[key], f.suffix)
            if saved_id:
                f = self.voices.path(str(saved_id))
                if not f:
                    raise web.HTTPBadRequest(text="Этого сохранённого голоса больше нет")
                raws[key] = f.read_bytes()
                return await self.voice_upload(raws[key], f.suffix)
            if key in files:
                if files[key][0] not in voicelab.AUD_EXT:
                    raise web.HTTPBadRequest(text="Нужен звуковой файл (mp3, wav, flac, m4a, ogg)")
                raws[key] = files[key][1]
                return await self.voice_upload(raws[key], files[key][0])
            return ""

        async def words_of(key, typed):
            """What is said in the sample: the typed words, or the app's own speech recognition (the node would download its own Whisper: minutes)."""
            typed = str(typed or "").strip()[:1000]
            if typed or key not in raws:
                return typed
            await self.llm_variant()
            if not self.speech_status()["ready"]:
                raise web.HTTPBadRequest(text="Программа не может сама понять слова в образце: модель распознавания речи не скачана (карточка «Модель» на странице «LLM»). Впишите, что сказано в образце, вручную.")
            try:
                text, _, _ = await speech.transcribe(self.llm.root, raws[key], "auto", self.config.get("whisper_dir"))
            except Exception as e:
                raise web.HTTPBadRequest(text="Не удалось распознать слова в образце (" + str(e)[:200] + "). Впишите их вручную.")
            if not text:
                raise web.HTTPBadRequest(text="В образце не слышно слов. Возьмите запись с чистой речью или впишите слова вручную.")
            return text[:1000]

        try:
            if mode == "design":
                graph = voicelab.design_graph(model, text, p)
            elif mode == "clone":
                ref = await sample("ref", p.get("ref_saved"))
                if not ref:
                    return web.json_response({"error": "Выберите образец голоса: загрузите файл или возьмите сохранённый голос"}, status=400)
                graph = voicelab.clone_graph(model, text, p, ref, await words_of("ref", p.get("ref_text")))
            elif mode == "vc":
                src = await sample("src", p.get("src_saved"))
                if not src:
                    return web.json_response({"error": "Загрузите свою запись: то, что вы наговорили с нужной интонацией"}, status=400)
                ref = await sample("ref", p.get("ref_saved"))
                if not ref:
                    return web.json_response({"error": "Выберите, чьим голосом сказать: загрузите образец или возьмите сохранённый голос"}, status=400)
                graph = voicelab.convert_graph(vc_info, src, ref, p)
            elif mode == "dialog":
                speakers = []
                for i, sp in enumerate((p.get("speakers") or [])[:voicelab.MAX_SPEAKERS], 1):
                    nm = await sample(f"sp{i}", sp.get("saved"))
                    if not nm:
                        return web.json_response({"error": f"Для голоса {i} выберите образец: файл или сохранённый голос"}, status=400)
                    speakers.append((nm, await words_of(f"sp{i}", sp.get("ref_text"))))
                if len(speakers) < 2:
                    return web.json_response({"error": "В диалоге нужно минимум два голоса"}, status=400)
                graph = voicelab.dialog_graph(model, voicelab.dialog_text(text, len(speakers)), p, speakers)
            else:
                return web.json_response({"error": "Неизвестный режим"}, status=400)
        except web.HTTPException as e:
            return web.json_response({"error": e.text or "Ошибка"}, status=e.status)
        if mode != "vc":
            try:
                await self.voice_model_fix(model)   # an unfinished download of the model is completed here, not left to the node
            except RuntimeError as e:
                return web.json_response({"error": str(e)}, status=502)
        await self.stop_llm()   # the agent's model would compete for video memory
        status, res = await self.comfy_json("POST", "/prompt", json={"prompt": graph, "client_id": CLIENT_ID})
        if status != 200:
            return web.json_response({"error": comfy_error_text(res)}, status=400)
        pid = res["prompt_id"]
        self.voice_pid, self.voice_stop = pid, False
        loop = asyncio.get_running_loop()
        end = loop.time() + 2400
        while loop.time() < end:
            await asyncio.sleep(1.5)
            if self.voice_stop:
                self.voice_pid = None
                return web.json_response({"error": "Остановлено"}, status=499)
            _, hist = await self.comfy_json("GET", f"/history/{pid}")
            entry = (hist or {}).get(pid)
            if not entry:
                continue
            st = entry.get("status", {})
            if st.get("status_str") == "error":
                msgs = [m[1].get("exception_message", "") for m in st.get("messages", []) if m[0] == "execution_error"]
                m0 = (msgs[0].strip() if msgs else "ошибка ComfyUI")
                if "nterrupt" in m0:
                    return web.json_response({"error": "Остановлено"}, status=499)
                if re.search(r"PerthImplicitWatermarker|module 'perth'", m0):   # «Своя интонация»: perth lacks pkg_resources, an older setuptools brings it back
                    py = await self.running_comfy_python()
                    managed = self.config.get("engine") == "managed" and self.comfy_root()
                    py = py or (self.comfy_root() / "python_embeded" / "python.exe" if managed else None)
                    if py and Path(py).is_file() and await self.vc_pip_fix(py, self.comfy_root() if managed else None):
                        return web.json_response({"error": "Для «Своей интонации» не хватало служебной библиотеки (pkg_resources), я её доустановила. Теперь перезапустите ComfyUI (или программу) и повторите озвучку.", "fixed": True}, status=500)
                    return web.json_response({"error": "Не удалось подготовить «Свою интонацию»: в Python вашего ComfyUI нужно выполнить команду  python -m pip install \"setuptools<81\"  и перезапустить ComfyUI. Исходная ошибка: " + m0[:300]}, status=500)
                if re.search(r"requires .accelerate|No module named|pyaudioop", m0):   # a library of the voice module is missing: put it in, the restart makes ComfyUI see it
                    py = await self.running_comfy_python()
                    managed = self.config.get("engine") == "managed" and self.comfy_root()
                    py = py or (self.comfy_root() / "python_embeded" / "python.exe" if managed else None)
                    if py and Path(py).is_file() and await self.voice_pip_fix(py, self.comfy_root() if managed else None):
                        return web.json_response({"error": "Для голоса не хватало служебной библиотеки, я её доустановила. Теперь нажмите «Перезапустить программу» и повторите озвучку.", "fixed": True}, status=500)
                if re.search(r"no file named (model\.safetensors|pytorch_model)", m0, re.I):   # files of the model are missing: the repeat completes the download
                    return web.json_response({"error": "Файлы модели голоса скачались не до конца. Нажмите «Озвучить» ещё раз: программа сама докачает недостающее. Если снова не получится, проверьте интернет или включите зеркало Hugging Face в настройках."}, status=500)
                return web.json_response({"error": "Не удалось сделать голос: " + m0[:600]}, status=500)
            audio = next((f for out in entry.get("outputs", {}).values() for f in out.get("audio", [])), None)
            if audio:
                async with self.session.get(self.comfy + "/view", params={
                        "filename": audio["filename"], "subfolder": audio.get("subfolder", ""), "type": audio.get("type", "output")}) as r:
                    data = await r.read()
                inp = next((n["inputs"] for n in graph.values() if str(n.get("class_type", "")).startswith("OmniVoice")), {})
                if mode == "vc":
                    inp = {"steps": graph["1"]["inputs"].get("n_timesteps")}
                    text = "Своя интонация, другой голос"
                meta = {"mode": mode, "text": text[:400], "seed": inp.get("seed"), "steps": inp.get("steps"), "params": {k: v for k, v in p.items() if k not in ("text",)}}
                take = self.voices.add_take(data, Path(audio["filename"]).suffix or ".mp3", meta)
                return web.json_response(take)
        return web.json_response({"error": "Озвучка заняла слишком много времени"}, status=504)

    # ---- Agent / LLM through an online service (the user's own key)
    def remote(self):
        return llmapi.settings(self.config.get("llm_api"))

    def llm_post(self, payload, **kw):
        """The same request goes to the local model or, when the online connection is on, to the service."""
        conn = self.remote()
        if not conn:
            return self.session.post(self.llm.url + "/v1/chat/completions", json=payload, **kw)
        url, headers, body = llmapi.prepare(payload, conn)
        return self.session.post(url, json=body, headers=headers, **kw)

    async def h_llmapi_get(self, _req):
        c = self.config.get("llm_api") or {}
        got = llmapi.profiles(self.config.data)
        connection = self.remote()
        return web.json_response({"on": bool(c.get("on")), "current": llmapi.active_id(self.config.data, got), "ready": bool(connection),
                                  "connection": {"model": connection["model"], "name": llmapi.SERVICES.get(c.get("svc"), llmapi.SERVICES["other"])[0]} if connection else None,
                                  "profiles": [{"id": p["id"], "name": p.get("name") or llmapi.title_of(p), "svc": p.get("svc") or "openrouter",
                                                "model": p.get("model") or "", "url": p.get("url") or "", "has_key": bool(p.get("key"))} for p in got],
                                  "services": {k: {"title": v[0], "url": v[1], "model": v[2], "keyurl": v[3]} for k, v in llmapi.SERVICES.items()}})

    async def h_llmapi_set(self, req):
        b = await req.json()
        try:
            c, got = llmapi.change(self.config.data, b, uuid.uuid4().hex[:8])
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e))
        self.config.update(llm_api=c, llm_profiles=got)
        return await self.h_llmapi_get(req)

    async def h_llmapi_models(self, req):
        b = await req.json()
        old = next((p for p in llmapi.profiles(self.config.data) if p["id"] == b.get("id")), None)
        try:
            url, headers = llmapi.catalog_request(old, b)
        except ValueError as e:
            return web.json_response({"ok": False, "error": str(e)})
        try:
            async with self.session.get(url, headers=headers, allow_redirects=False,
                                        timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status != 200:
                    message = ("Сервис не поддерживает список моделей. Введите API ID вручную."
                               if r.status in (404, 405) else
                               "Адрес API перенаправляет запрос. Проверьте Base URL."
                               if 300 <= r.status < 400 else llmapi.friendly_error(r.status, ""))
                    return web.json_response({"ok": False, "error": message})
                data = await r.json(content_type=None)
                models = llmapi.catalog_models(data)
        except ValueError as e:
            return web.json_response({"ok": False, "error": str(e) if str(e).startswith("Сервис не вернул") else "Не удалось прочитать список моделей. Введите API ID вручную."})
        except Exception:
            return web.json_response({"ok": False, "error": "Не удалось получить модели. Проверьте адрес, ключ и интернет или введите API ID вручную."})
        return web.json_response({"ok": True, "models": models})

    async def h_llmapi_test(self, req):
        b = await req.json()
        old = next((p for p in llmapi.profiles(self.config.data) if p["id"] == b.get("id")), None)
        c = llmapi.draft(old, b)
        c["on"] = True
        conn = llmapi.settings(c)
        if not conn:
            return web.json_response({"ok": False, "error": "Заполните ключ" + (" и адрес сервиса с названием модели." if c.get("svc") == "other" else ".")})
        url, headers, body = llmapi.prepare({"messages": [{"role": "user", "content": "Reply with one word: ok"}], "max_tokens": 16, "stream": False}, conn)
        try:
            async with self.session.post(url, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=40)) as r:
                if r.status != 200:
                    return web.json_response({"ok": False, "error": llmapi.friendly_error(r.status, await r.text())})
                await r.json()
        except Exception as e:
            return web.json_response({"ok": False, "error": "Нет связи с сервисом: " + (str(e) or "проверьте интернет и адрес")[:160]})
        return web.json_response({"ok": True})

    async def h_free_mem(self, req):
        """Sidebar buttons: unload models from the video card / also clear the caches (ComfyUI applies it between jobs)."""
        full = bool((await req.json()).get("full"))
        try:
            await self.comfy_json("POST", "/free", json={"unload_models": True, "free_memory": full})
        except Exception as e:
            return web.json_response({"ok": False, "error": str(e)[:200]}, status=502)
        return web.json_response({"ok": True})

    async def h_interrupt(self, req):
        body = await req.json()
        pid = body.get("prompt_id")
        if body.get("only_job"):
            return await self.interrupt_three_job(pid)
        if pid in self.ff_procs:   # a montage written by ffmpeg
            box = self.ff_procs[pid]
            box["stopped"] = True
            if box.get("proc"):
                try:
                    box["proc"].kill()
                except ProcessLookupError:
                    pass
            return web.json_response({"ok": True})
        job = self.jobs.get(pid)
        if job and job.get("task"):  # cloud task
            self.jobs.pop(pid, None)
            rh = self.rh() or self.rh_client()
            if rh:
                try:
                    await rh.cancel(job["task"])
                except cloud.CloudError:
                    pass
            await self.broadcast({"type": "interrupted", "prompt_id": pid})
        elif job and job["state"] == "queued":
            await self.comfy_json("POST", "/queue", json={"delete": [pid]})
            self.jobs.pop(pid, None)
            await self.broadcast({"type": "interrupted", "prompt_id": pid})
        else:
            await self.comfy_json("POST", "/interrupt", json={"prompt_id": pid})
            # If ComfyUI already finished/dropped this prompt, don't hang in "Останавливаем..." forever
            st, qdata = await self.comfy_json("GET", "/queue")
            if st == 200 and isinstance(qdata, dict):
                active = {x[1] for x in (qdata.get("queue_running") or []) + (qdata.get("queue_pending") or []) if len(x) > 1}
                if pid not in active:
                    self.jobs.pop(pid, None)
                    await self.broadcast({"type": "interrupted", "prompt_id": pid})
                    return web.json_response({"ok": True})
            task = asyncio.create_task(self.interrupt_watch(pid))
            self._bg.add(task)
            task.add_done_callback(self._bg.discard)
        return web.json_response({"ok": True})

    async def interrupt_three_job(self, pid):
        job = self.jobs.get(pid)
        if not job or job.get("meta", {}).get("mode") != "td":
            raise web.HTTPConflict(text="Это 3D-задание уже завершилось или недоступно.")

        async def queue_ids():
            status, data = await self.comfy_json("GET", "/queue")
            if status != 200 or not isinstance(data, dict):
                raise web.HTTPBadGateway(text="Не удалось получить очередь ComfyUI.")
            return tuple({entry[1] for entry in data.get(key, []) if len(entry) > 1}
                         for key in ("queue_running", "queue_pending"))

        running, pending = await queue_ids()
        if pid in pending:
            status, _ = await self.comfy_json("POST", "/queue", json={"delete": [pid]})
            if status != 200:
                raise web.HTTPBadGateway(text="ComfyUI не удалил задание из очереди.")
            running, pending = await queue_ids()
            if pid in pending:
                raise web.HTTPConflict(text="Задание осталось в очереди ComfyUI.")
            if pid not in running:
                if self.jobs.pop(pid, None):
                    await self.broadcast({"type": "interrupted", "prompt_id": pid})
                return web.json_response({"ok": True})
        if pid not in running:
            raise web.HTTPConflict(text="Задание уже вышло из очереди. Дождитесь результата.")
        status, _ = await self.comfy_json("POST", "/interrupt", json={"prompt_id": pid})
        if status != 200:
            raise web.HTTPBadGateway(text="ComfyUI не принял команду остановки.")
        task = asyncio.create_task(self.interrupt_watch(pid, restart_engine=False))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)
        return web.json_response({"ok": True})

    async def interrupt_watch(self, pid, wait=15, *, restart_engine=True):
        """ComfyUI sometimes ignores «Cancel» (stuck on a heavy step). If the job is still there after `wait` seconds:
        managed engine - restart it; the user's own ComfyUI - only tell the user."""
        await asyncio.sleep(wait)
        if pid not in self.jobs:
            return
        if not restart_engine:
            text = "ComfyUI ещё не остановил 3D-задание. Возможно, он заканчивает текущий шаг."
            self.note_error(text)
            await self.broadcast({"type": "notice", "text": text})
            return
        if not self.process:
            text = ("ComfyUI не отвечает на «Отмена» уже больше 15 секунд. Это ваш собственный ComfyUI: "
                    "закройте его окно и запустите заново.")
            self.note_error(text)
            await self.broadcast({"type": "notice", "text": text})
            return
        text = "ComfyUI не отвечает на «Отмена». Перезапускаем движок, это займёт около минуты."
        self.note_error(text)
        await self.broadcast({"type": "notice", "text": text})
        try:
            await asyncio.to_thread(self.process.stop)
            await asyncio.to_thread(self.process.start)
            await self.wait_comfy()
        except Exception as e:
            self.note_error(f"Не удалось перезапустить движок после отмены: {e}")
        # the restarted engine has an empty queue: nothing of what was running or waiting is there any more
        for jid in [j for j, job in self.jobs.items() if not job.get("task")]:
            self.jobs.pop(jid, None)
            await self.broadcast({"type": "interrupted", "prompt_id": jid})

    async def jobs_watchdog(self):
        while True:
            await asyncio.sleep(60)
            if self.rh() or not self.jobs:
                continue
            await self.check_missing_jobs(asyncio.get_running_loop().time())

    async def check_missing_jobs(self, now):
        # A long step may emit no progress for minutes. An ID still in ComfyUI's queue is not lost.
        timeout = aiohttp.ClientTimeout(total=10)
        try:
            status, queue = await self.comfy_json("GET", "/queue", timeout=timeout)
            if status != 200 or not isinstance(queue, dict):
                return
            running, pending = queue.get("queue_running"), queue.get("queue_pending")
            if not isinstance(running, list) or not isinstance(pending, list):
                return
            queued_ids = {str(item[1]) for item in running + pending}
        except Exception:
            return
        for pid, job in list(self.jobs.items()):
            if job.get("task") or pid in queued_ids:
                continue
            started = job.get("t0", now)
            state = job.get("state")
            queued_missing = state == "queued" and now - started > 240
            running_missing = state == "running" and now - job.get("last_ev", started) > 900
            if not (queued_missing or running_missing):
                continue
            try:
                status, history = await self.comfy_json("GET", f"/history/{pid}", timeout=timeout)
                if status != 200 or not isinstance(history, dict) or self.jobs.get(pid) is not job:
                    continue
                if pid in history:
                    continue   # jobs_poller collects finished results and reports ComfyUI errors
                # A fresh event after the queue snapshot means the job is still live.
                if job.get("state") != state or job.get("last_ev", started) >= now:
                    continue
                message = ("ComfyUI это задание не получил (скорее всего, он перезапускался)."
                           if queued_missing else "Задание пропало из очереди и истории ComfyUI.")
                await self._stale_job(job, message + " Отправьте генерацию ещё раз.")
            except Exception:
                continue

    async def jobs_poller(self):
        """Safety net: if the events of ComfyUI never reach the app (a stale connection), a finished job would hang in
        the window on «В очереди» for minutes. Every few seconds ask the history about jobs that have been quiet."""
        while True:
            await asyncio.sleep(4)
            try:
                if self.rh() or not self.jobs:
                    continue
                now = asyncio.get_event_loop().time()
                for pid, job in list(self.jobs.items()):
                    if job.get("task") or pid not in self.jobs:
                        continue
                    if now - job.get("last_ev", job.get("t0", now)) < 12:
                        continue
                    _, hist = await self.comfy_json("GET", f"/history/{pid}", timeout=aiohttp.ClientTimeout(total=10))
                    entry = (hist or {}).get(pid)
                    if not entry or pid not in self.jobs:
                        continue
                    st = (entry.get("status") or {})
                    if st.get("status_str") == "success" or st.get("completed"):
                        self.note_error(f"Результат забран из истории ComfyUI: события о конце задания не пришли (задание {pid[:8]})")
                        await self.finish_job(job)
                    elif st.get("status_str") == "error":
                        msgs = [m[1].get("exception_message", "") for m in st.get("messages", []) if m[0] == "execution_error"]
                        await self._stale_job(job, "Ошибка генерации в ComfyUI: " + (msgs[0].strip() if msgs else "неизвестная ошибка"))
            except Exception:
                continue

    async def _stale_job(self, job, message):
        pid = job["prompt_id"]
        job["state"] = "error"
        self.note_error("Задание зависло и снято: " + message)
        await self.broadcast({"type": "error", "prompt_id": pid, "message": message})
        self.jobs.pop(pid, None)

    async def restore_icon_prompts(self):
        """Older 2D jobs put the output name in the prompt field. Recover text from their own ComfyUI job."""
        now = time.monotonic()
        if now < getattr(self, "_icon_prompt_retry_at", 0):
            return
        legacy = {}
        for item in self.library.items:
            name = item.get("prompt") or ""
            if (item.get("mode") == "icons" and item.get("prompt_id") and not item.get("result_name")
                    and item.get("file", {}).get("filename") == f"{name}_видео.{item.get('ext')}"
                    and re.fullmatch(r"[\w-]{1,40}", name)):
                legacy[item["prompt_id"]] = name
        if not legacy:
            return
        self._icon_prompt_retry_at = now + 30
        try:
            status, history = await self.comfy_json("GET", "/history", params={"max_items": 100},
                                                   timeout=aiohttp.ClientTimeout(total=3))
        except (aiohttp.ClientError, asyncio.TimeoutError, AuthNeeded, ValueError):
            return
        if status != 200 or not isinstance(history, dict):
            return
        recovered = {}
        for pid in legacy:
            job = history.get(pid, {}).get("prompt") or []
            graph = job[2] if len(job) > 2 and isinstance(job[2], dict) else {}
            node = graph.get("105:104") or {}
            prompt = node.get("inputs", {}).get("prompt")
            if node.get("class_type") == "MiniMaxH3ImageToVideo" and isinstance(prompt, str) and prompt.strip():
                recovered[pid] = prompt
        if recovered:
            for item in self.library.items:
                pid = item.get("prompt_id")
                if item.get("mode") == "icons" and pid in recovered and item.get("prompt") == legacy[pid]:
                    item.update(prompt=recovered[pid], result_name=legacy[pid])
            self.library.save()

    async def h_library(self, _req):
        await self.restore_icon_prompts()
        return web.json_response([self.public(x) for x in self.library.items])

    async def h_library_import_video(self, req):
        """Store a separate, local copy of an uploaded video in the Library."""
        form = await req.multipart()
        duration_field = await form.next()
        try:
            duration = float(await duration_field.text()) if duration_field and duration_field.name == "duration" else 0
        except ValueError:
            duration = 0
        if not math.isfinite(duration) or duration <= 0:
            return web.json_response({"error": "Не удалось определить длительность видео."}, status=400)
        video = await form.next()
        if not video or video.name != "video" or not video.filename:
            return web.json_response({"error": "Выберите видео с компьютера."}, status=400)
        original_name = PureWindowsPath(urllib.parse.unquote(video.filename)).name
        suffix = Path(original_name).suffix.lower()
        if suffix not in {".mp4", ".mov", ".m4v", ".webm", ".mkv"}:
            return web.json_response({"error": "Поддерживаются MP4, MOV, M4V, WebM и MKV."}, status=400)

        item_id = uuid.uuid4().hex
        folder = DATA_DIR / "imported_videos"
        temporary = folder / f"{item_id}.part"
        dest = folder / f"{item_id}{suffix}"
        saved = False
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with temporary.open("xb") as output:
                while chunk := await video.read_chunk(1024 * 1024):
                    await asyncio.to_thread(output.write, chunk)
            ffmpeg = self.ffmpeg()
            size = await asyncio.to_thread(vmix.probe, ffmpeg, str(temporary)) if ffmpeg else None
            if not size:
                return web.json_response({"error": "Не удалось прочитать видео. Попробуйте другой файл или MP4."}, status=400)
            temporary.replace(dest)
            item = {
                "id": item_id, "kind": "video", "mode": "imported", "sub": "С компьютера",
                "label": original_name[:160], "prompt": "", "ext": suffix[1:],
                "date": datetime.now().isoformat(timespec="seconds"), "fav": False,
                "res": f"{size[0]}×{size[1]}", "len": duration,
                "file": {"type": "local", "path": str(dest), "filename": dest.name},
            }
            try:
                self.library.add(item)
            except OSError:
                self.library.items.remove(item)
                raise
            saved = True
            return web.json_response(self.public(item), status=201)
        except OSError:
            return web.json_response({"error": "Не удалось сохранить видео. Проверьте свободное место на диске."}, status=500)
        finally:
            temporary.unlink(missing_ok=True)
            if not saved:
                dest.unlink(missing_ok=True)

    async def h_library_patch(self, req):
        item = self.library.get(req.match_info["id"])
        if not item:
            raise web.HTTPNotFound()
        body = await req.json()
        changed = False
        if "fav" in body:
            item["fav"] = bool(body["fav"])
            changed = True
        if "trashed" in body:
            if body["trashed"]:
                item["trashed"] = True
                item["trashed_at"] = datetime.now().isoformat(timespec="seconds")
            else:
                item.pop("trashed", None)
                item.pop("trashed_at", None)
            changed = True
        if changed:
            self.library.save()
        return web.json_response(self.public(item))

    async def h_library_trash(self, req):
        body = await req.json()
        ids = [i for i in body.get("ids", []) if isinstance(i, str)][:2000]
        trashed = bool(body.get("trashed", True))
        now = datetime.now().isoformat(timespec="seconds")
        updated = []
        for i in ids:
            item = self.library.get(i)
            if not item:
                continue
            if trashed:
                item["trashed"] = True
                item["trashed_at"] = now
            else:
                item.pop("trashed", None)
                item.pop("trashed_at", None)
            updated.append(i)
        if updated:
            self.library.save()
        return web.json_response({"ok": True, "ids": updated, "trashed": trashed})

    async def h_library_delete(self, req):
        item = self.library.get(req.match_info["id"])
        if not item:
            raise web.HTTPNotFound()
        res = await self.delete_items([item])
        if res["failed"]:
            return web.json_response({"error": "Не удалось переместить файл в корзину"}, status=500)
        return web.json_response({"ok": True, "recycled": res["recycled"]})

    async def delete_items(self, items):
        """Library items to the Recycle Bin (the original and the program's own copy), all files in one go."""
        todo, files = [], {}
        for item in items:
            paths = {p for p in (self.file_path(item), Path(item["local"]) if item.get("local") else None) if p and p.exists()}
            files[item["id"]] = paths
            todo += paths
        gone = set(await asyncio.to_thread(send_to_recycle_bin, todo)) if todo else set()
        done, failed = [], []
        for item in items:
            if files[item["id"]] <= gone:
                self.library.remove(item["id"])
                done.append(item["id"])
            else:
                failed.append(item["id"])
        return {"done": done, "failed": failed, "recycled": bool(gone)}

    async def h_library_delete_many(self, req):
        ids = [i for i in (await req.json()).get("ids", []) if isinstance(i, str)][:2000]
        items = [x for x in (self.library.get(i) for i in ids) if x]
        return web.json_response(await self.delete_items(items))

    async def h_results_get(self, _req):
        items = self.library.items
        lost = sum(1 for x in items if (p := self.file_path(x)) and not p.exists())
        nocopy = sum(1 for x in items if not (x.get("local") and Path(x["local"]).exists()) and (p := self.file_path(x)) and p.exists())
        return web.json_response({"dir": str(self.results_dir()), "keep": self.keep_copies(), "lost": lost, "nocopy": nocopy,
                                  "default": str(self.default_results_dir()),
                                  "managed_output": str(self.managed_output_dir()) if self.config.get("engine") == "managed" else None,
                                  "output": str(self.output_dir) if self.output_dir else None})

    async def h_output_folder_set(self, req):
        if self.config.get("engine") != "managed":
            raise web.HTTPBadRequest(text="Папку своего ComfyUI можно изменить при его запуске.")
        directory = (await req.json()).get("path")
        if not isinstance(directory, str) or not Path(directory).is_absolute():
            raise web.HTTPBadRequest(text="Укажите полный путь к папке результатов.")
        try:
            path = Path(directory).resolve()
            path.mkdir(parents=True, exist_ok=True)
            probe = path / f".h3-write-check-{uuid.uuid4().hex}"
            with probe.open("xb"):
                pass
            probe.unlink()
        except (OSError, ValueError, RuntimeError) as e:
            raise web.HTTPBadRequest(text="Не удалось записать файл в эту папку. Проверьте диск и разрешения.") from e
        self.config.update(comfy_output_dir=str(path))
        return await self.h_results_get(req)

    async def h_results_open(self, req):
        """Open the folder where ComfyUI puts the results (the one place of the files; with a copy switched on, the copy folder is next to it)."""
        project_id = req.query.get("project")
        if project_id:
            if not re.fullmatch(r"[a-zA-Z0-9]{1,32}", project_id):
                raise web.HTTPBadRequest(text="Некорректный идентификатор проекта.")
            body = await req.json() if req.can_read_body else {}
            d = self.project_results_path(project_id)
            if d is None:
                name = body.get("name")
                project = {"id": project_id, "folder_title": safe_project_folder(name if isinstance(name, str) else project_id)}
                folder = self.studio_project_folder(project)
                items = [item for item in self.library.items
                         if (item.get("studio_project") or {}).get("id") == project_id]
                d = next((path.parent for item in items if (path := self.file_path(item)) and path.is_file()), None)
                if d is None:
                    engine_folder = Path(self.output_dir) / "H3Workspace" / "Проекты" / folder if self.output_dir else None
                    if engine_folder and engine_folder.is_dir():
                        d = engine_folder
                    else:
                        d = self.results_dir() / "Проекты" / folder
                        try:
                            d.mkdir(parents=True, exist_ok=True)
                        except OSError as e:
                            raise web.HTTPBadRequest(text="Папка результатов недоступна. Выберите другую папку проекта.") from e
                        self.config.update(studio_project_paths={**(self.config.get("studio_project_paths") or {}), project_id: str(d)})
                        for item in items:
                            await self.archive_item(item)
            try:
                d.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise web.HTTPBadRequest(text="Папка результатов недоступна. Выберите другую папку проекта.") from e
        else:
            d = Path(self.output_dir) if self.output_dir else self.results_dir()
        if not d.is_dir():
            raise web.HTTPBadRequest(text="Папка с результатами программе не известна: откройте output вашего ComfyUI сами.")
        try:
            subprocess.Popen(["explorer", str(d)])
        except OSError as e:
            raise web.HTTPServiceUnavailable(text="Не удалось открыть папку в Проводнике.") from e
        return web.json_response({"ok": True, "path": str(d)})

    async def h_workspace_projects(self, _req):
        projects = {}
        folders = self.config.get("studio_project_folders") or {}
        for project_id, path in (self.config.get("studio_project_paths") or {}).items():
            projects[project_id] = {"id": project_id, "name": folders.get(project_id) or Path(path).name}
        for project_id, project in (self.config.get("workspace_projects") or {}).items():
            projects[project_id] = {**projects.get(project_id, {}), **project, "id": project_id}
        for item in self.library.items:
            project = item.get("studio_project") or {}
            if project.get("id"):
                projects[project["id"]] = {key: project[key] for key in ("id", "name", "workspace") if key in project}
        if LONG_DIR.is_dir():
            for file in LONG_DIR.glob("*/project.json"):
                try:
                    project = json.loads(file.read_text(encoding="utf-8")).get("studioProject") or {}
                    if project.get("id"):
                        projects[project["id"]] = {key: project[key] for key in ("id", "name") if key in project}
                except (OSError, ValueError, AttributeError, TypeError):
                    continue
        return web.json_response(list(projects.values()))

    async def h_project_results_set(self, req):
        body = await req.json()
        project_id = body.get("id", "")
        directory = body.get("path", "")
        if not isinstance(project_id, str) or not re.fullmatch(r"[a-zA-Z0-9]{1,32}", project_id):
            raise web.HTTPBadRequest(text="Некорректный идентификатор проекта.")
        if not isinstance(directory, str) or (directory and not Path(directory).is_absolute()):
            raise web.HTTPBadRequest(text="Укажите полный путь к папке результатов проекта.")
        if not directory:
            name = body.get("name")
            folder = self.studio_project_folder({"id": project_id, "folder_title": safe_project_folder(name if isinstance(name, str) else project_id)})
            directory = str(self.results_dir() / "Проекты" / folder)
        try:
            path = Path(directory).resolve()
            path.mkdir(parents=True, exist_ok=True)
        except (OSError, ValueError) as e:
            raise web.HTTPBadRequest(text="Не удалось создать или открыть папку результатов проекта.") from e
        paths = {**(self.config.get("studio_project_paths") or {}), project_id: str(path)}
        projects = dict(self.config.get("workspace_projects") or {})
        name = body.get("name")
        if isinstance(name, str) and name.strip():
            projects[project_id] = {"id": project_id, "name": name.strip()[:100]}
        self.config.update(studio_project_paths=paths, workspace_projects=projects)
        return web.json_response({"path": str(path)})

    def locked(self):
        """«Я новичок» with the simple view: the model set is fixed. «Для новичков с опытом» (full_mode) opens own models and LoRAs on the same ComfyUI."""
        return self.config.get("engine") == "managed" and not self.config.get("full_mode")

    async def h_full_mode_set(self, req):
        self.config.update(full_mode=bool((await req.json()).get("full")))
        return web.json_response({"full": bool(self.config.get("full_mode"))})

    async def h_window_gpu_get(self, _req):
        return web.json_response({"software": bool(self.config.get("software_ui"))})

    async def h_window_gpu_set(self, req):
        body = await req.json()
        self.config.update(software_ui=bool(body.get("software")))   # read by main.py at the next start
        return await self.h_window_gpu_get(req)

    async def h_results_set(self, req):
        body = await req.json()
        if "keep" in body:
            self.config.update(keep_copies=bool(body["keep"]))
        d = (body.get("dir") or "").strip().strip('"')
        if d:
            try:
                Path(d).mkdir(parents=True, exist_ok=True)
            except OSError:
                return web.json_response({"error": "Не получается создать папку. Проверьте путь и диск"}, status=400)
            self.config.update(results_dir=d)
        elif body.get("reset"):
            self.config.update(results_dir=None)
        return await self.h_results_get(req)

    async def h_results_backfill(self, req):
        """Make copies of the files that are still in ComfyUI's output folder but have no copy of their own yet."""
        n = 0
        for x in list(self.library.items):
            p = self.file_path(x)
            if p and p.exists() and not (x.get("local") and Path(x["local"]).exists()):
                n += 1 if await self.archive_item(x) else 0
        return web.json_response({"copied": n, **json.loads((await self.h_results_get(req)).text)})

    async def h_results_clean(self, req):
        """Remove the Library records whose files are gone from the disk (nothing on the disk is touched)."""
        gone = [x["id"] for x in self.library.items if (p := self.file_path(x)) and not p.exists()]
        for i in gone:
            self.library.remove(i)
        return web.json_response({"removed": len(gone), **json.loads((await self.h_results_get(req)).text)})

    async def h_file(self, req):
        item = self.library.get(req.match_info["id"])
        if not item:
            raise web.HTTPNotFound()
        f = item["file"]
        headers = {}
        if req.query.get("download"):
            headers["Content-Disposition"] = f'attachment; filename="{f["filename"]}"'
        path = self.file_path(item)
        if path and path.exists():
            return web.FileResponse(path, headers=headers)
        # output folder unknown: stream through ComfyUI
        params = {"filename": f["filename"], "subfolder": f.get("subfolder", ""), "type": f.get("type", "output")}
        async with self.session.get(self.comfy + "/view", params=params) as r:
            if r.status != 200:
                raise web.HTTPNotFound(text="Файл не найден")
            resp = web.StreamResponse(headers={"Content-Type": r.headers.get("Content-Type", "video/mp4"), **headers})
            await resp.prepare(req)
            async for chunk in r.content.iter_chunked(1 << 16):
                await resp.write(chunk)
            return resp

    async def h_frame_save(self, req):
        """A picture taken from a video by the browser (one frame, PNG): into the Library and the program's results folder."""
        png, form = None, {}
        async for field in await req.multipart():
            if field.name == "frame":
                png = await field.read(decode=False)
            else:
                form[field.name] = (await field.text())[:200]
        if not png or png[:8] != b"\x89PNG\r\n\x1a\n":
            return web.json_response({"error": "Кадр не получен. Остановите видео и попробуйте ещё раз"}, status=400)
        iid = uuid.uuid4().hex[:12]
        now = datetime.now()
        src = self.library.get(form.get("src", "")) or {}
        part = {"first": "первый", "last": "последний"}.get(form.get("which", ""), "кадр")
        try:
            d = self.results_dir()
            d.mkdir(parents=True, exist_ok=True)
            dest = d / f"{now.strftime('%Y%m%d')}_{iid}_frame.png"
            await asyncio.to_thread(dest.write_bytes, png)
        except OSError as e:
            return web.json_response({"error": f"Не удалось сохранить кадр: {e}"}, status=500)
        sub = form.get("sub", "").strip()[:80] or f"Кадр из видео ({part})"   # Reference Lab names its own frames and sheets
        item = {"id": iid, "kind": "image", "mode": "frame", "sub": sub, "prompt": src.get("prompt", ""),
                "date": now.isoformat(timespec="seconds"), "fav": False, "ext": "png",
                "res": form.get("res", ""), "file": {"type": "local", "path": str(dest), "filename": dest.name}}
        self.library.add(item)
        return web.json_response(self.public(item))

    async def h_srcfile(self, req):
        """The file an enlarged result was made from (the 'before' of the before/after slider)."""
        item = self.library.get(req.match_info["id"])
        if not item:
            raise web.HTTPNotFound()
        src = self.library.get(item.get("src") or "")
        if src and (p := self.file_path(src)) and p.exists():
            return web.FileResponse(p)
        f = item.get("src_file")
        if not f:
            raise web.HTTPNotFound()
        # The «before» video must be seekable (the before/after slider keeps it on the same moment as the result): a plain body from
        # ComfyUI has no Range support, so the player could only play the first piece. Keep a copy on disk and serve it as a file.
        cache = DATA_DIR / "srccache"
        key = hashlib.md5(json.dumps(f, sort_keys=True).encode()).hexdigest() + Path(str(f.get("filename", ""))).suffix
        p = cache / key
        if not p.exists():
            async with self.session.get(self.comfy + "/view", params=f) as r:
                if r.status != 200:
                    raise web.HTTPNotFound(text="Исходный файл не найден")
                body = await r.read()
            try:
                cache.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(p.suffix + ".part")
                await asyncio.to_thread(tmp.write_bytes, body)
                tmp.replace(p)
                now = datetime.now().timestamp()
                for old in cache.iterdir():   # a week is enough for looking at a comparison
                    if old != p and now - old.stat().st_mtime > 7 * 86400:
                        old.unlink(missing_ok=True)
            except OSError:
                return web.Response(body=body, content_type="application/octet-stream")
        return web.FileResponse(p)

    async def h_events(self, req):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(req)
        self.browsers.add(ws)
        await ws.send_str(json.dumps({"type": "engine", "online": self.comfy_online}))
        try:
            async for _ in ws:
                pass
        finally:
            self.browsers.discard(ws)
        return ws

    # ---------- agent ----------

    def skill_public(self, s):
        return {k: s[k] for k in ("id", "name", "description", "builtin", "mode", "keywords")} | \
               {"refs": [r.name for r in s["refs"]]}

    async def h_agent_status(self, _req):
        variant = await self.llm_variant()
        v = ag.LLM_VARIANTS[variant]
        custom = self.config.get("llm_custom")
        vram = (self.hw or {}).get("vram_gb") or 0
        candidates = []
        if custom and custom.get("dir") and Path(custom["dir"]).is_dir():
            _, _, found = await asyncio.to_thread(ag.find_gguf, custom["dir"])
            candidates = [{"path": str(p), "name": p.name, "gb": round(p.stat().st_size / 1e9, 1),
                           "fits": ag.fits(p, vram), "current": str(p) == custom["model"]} for p in found]
        options = []
        for k, ov in ag.LLM_VARIANTS.items():
            mp, pp = ag.variant_files(self.llm.root, ov)
            options.append({"key": k, "title": ov["title"], "uncensored": bool(ov.get("uncensored")),
                            "size": ov["model_size"] + ov["mmproj_size"], "have": mp.exists() and pp.exists(),
                            "current": k == variant and not custom, "fits": vram >= ov.get("min_vram", 0),
                            "min_vram": ov.get("min_vram", 0)})
        return web.json_response({
            "variants": options,
            "my_model": ({"title": Path((custom or self.config.get("llm_custom_saved") or {}).get("model", "")).stem,
                          "current": bool(custom)} if (custom or (self.config.get("llm_custom_saved") or {}).get("model")) else None),
            "variant": variant, "title": Path(custom["model"]).stem if custom else v["title"],
            "size": 37e6 if custom else v["model_size"] + v["mmproj_size"], "candidates": candidates, "vram": vram,
            "custom": custom, "vision": self.llm.vision(variant), "has_model": self.llm.has_model(variant),
            "speech_ready": self.speech_status()["ready"], "speech_size": speech.MODEL_SIZE + speech.WHISPER_ZIP_SIZE,
            "speech": self.speech_status(),
            "installed": self.llm.installed(variant), "running": self.llm.alive(),
            "installing": bool(self.agent_installer), "installing_kind": getattr(self, "_agent_install_kind", None), "dir": str(self.llm.root), "managed": self.config.get("engine") == "managed",
            "dir_chosen": bool(self.config.get("llm_dir")) or self.config.get("engine") == "managed",
            "skills": [self.skill_public(s) for s in self.skills.list()],
        })

    async def h_agent_install(self, req):
        if self.agent_installer:
            return web.json_response({"error": "Уже скачивается"}, status=409)
        variant = await self.llm_variant()
        try:
            body = await req.json()
            wanted = (body.get("dir") or "").strip()
            speech_only = body.get("speech_only") is True
        except ValueError:
            wanted, speech_only = "", False
        if self.config.get("engine") != "managed" and (
            (speech_only and not self.config.get("llm_dir")) or
            (not speech_only and not self.llm.installed(variant))
        ):
            # with the user's own ComfyUI nothing goes anywhere the user did not name
            if not wanted and not self.config.get("llm_dir"):
                return web.json_response({"error": "Сначала укажите папку, куда скачать помощника"}, status=400)
            if wanted:
                target = Path(wanted) if Path(wanted).name == "MinimaxH3_assistant" else Path(wanted) / "MinimaxH3_assistant"
                try:
                    target.mkdir(parents=True, exist_ok=True)
                except OSError:
                    return web.json_response({"error": "Не получается создать папку. Проверьте путь и диск"}, status=400)
                self.config.update(llm_dir=str(target))
                await self.llm_variant()

        async def emit(ev):
            await self.broadcast(dict(ev, type="agent_setup"))

        self.agent_installer = engine.Installer(ROOT, self.session, emit)
        self._agent_install_kind = "speech" if speech_only else "model"

        async def run():
            try:
                if speech_only:
                    await speech.install(self.agent_installer, self.llm.root, self.config.get("whisper_dir"))
                else:
                    await ag.install(self.agent_installer, self.llm.root, variant,
                                     runtime_only=bool(self.config.get("llm_custom")),
                                     whisper_dir=self.config.get("whisper_dir"))
                await emit({"step": "agent", "state": "done", "label": "Распознавание речи установлено" if speech_only else "Модель агента установлена"})
            except engine.Cancelled:
                await emit({"step": "agent", "state": "cancelled", "label": "Скачивание остановлено"})
            except Exception as e:
                await emit({"step": "agent", "state": "error", "label": str(e)})
            finally:
                self.agent_installer = None
                self._agent_install_kind = None

        asyncio.create_task(run())
        return web.json_response({"ok": True})

    def speech_status(self):
        s = speech.locate(self.llm.root, self.config.get("whisper_dir"))
        return {"ready": s["ready"], "missing": s["missing"], "custom": s["custom"],
                "exe": str(s["exe"]) if s["exe"] else None, "model": s["model"].name if s["model"] else None}

    async def h_speech_folder(self, req):
        """Use whisper files the user already has (or go back to the app's own copy)."""
        body = await req.json()
        await self.llm_variant()
        if body.get("reset"):
            self.config.update(whisper_dir=None)
        else:
            folder = (body.get("dir") or "").strip().strip('"')
            if not Path(folder).is_dir():
                return web.json_response({"error": f"Папка не найдена: {folder}"}, status=400)
            found = await asyncio.to_thread(speech.locate, self.llm.root, folder)
            if not (speech._find_exe(folder) or speech._find_model(folder)):
                return web.json_response({"error": "В папке нет ни whisper-cli.exe, ни модели ggml-*.bin "
                                                   "(нужна многоязычная модель, не «.en»)."}, status=400)
            self.config.update(whisper_dir=folder)
        return await self.h_agent_status(req)

    async def h_transcribe(self, req):
        """Words from an audio clip (WAV from the browser) - lyrics for lipsync prompts and voice input."""
        await self.llm_variant()  # keeps llm.root in sync with the install folder
        if not self.speech_status()["ready"]:
            return web.json_response({"error": "Распознавание речи ещё не скачано (карточка «Модель» на странице «LLM»)."},
                                     status=400)
        wav, lang = None, "auto"
        async for field in await req.multipart():
            if field.name == "file":
                wav = await field.read()
            elif field.name == "lang":
                lang = (await field.text()).strip() or "auto"
        if not wav:
            return web.json_response({"error": "Нет аудио"}, status=400)
        try:
            text, code, name = await speech.transcribe(self.llm.root, wav, lang, self.config.get("whisper_dir"))
        except Exception as e:
            return web.json_response({"error": str(e)}, status=500)
        return web.json_response({"text": text, "lang": code, "lang_name": name})

    async def h_agent_variant(self, req):
        """Choose which of the app's own models the agent uses (Gemma / Qwen, with or without refusals)."""
        key = (await req.json()).get("variant")
        if key not in ag.LLM_VARIANTS:
            return web.json_response({"error": "Неизвестная модель"}, status=400)
        cur = self.config.get("llm_custom")
        # the user's own model is not lost: it stays as «Моя модель» and can be switched back on
        self.config.update(llm_variant=key, llm_custom=None, **({"llm_custom_saved": cur} if cur else {}))
        await self.stop_llm()
        return await self.h_agent_status(req)

    async def h_agent_model(self, req):
        """Use a GGUF model the user already has (or go back to the app's own Gemma)."""
        body = await req.json()
        if body.get("reset"):
            cur = self.config.get("llm_custom")
            self.config.update(llm_custom=None, **({"llm_custom_saved": cur} if cur else {}))
        elif body.get("restore"):
            saved = self.config.get("llm_custom_saved")
            if not saved or not Path(saved.get("model", "")).exists():
                return web.json_response({"error": "Файл вашей модели не найден"}, status=400)
            self.config.update(llm_custom=saved)
        else:
            folder = (body.get("dir") or "").strip().strip('"')
            if not Path(folder).is_dir():
                return web.json_response({"error": f"Папка не найдена: {folder}"}, status=400)
            if self.hw is None:
                self.hw = await asyncio.to_thread(engine.detect_hardware)
            model, proj, models = await asyncio.to_thread(ag.find_gguf, folder, body.get("model"), self.hw.get("vram_gb"))
            if not model:
                return web.json_response({"error": "В папке нет моделей .gguf. Нужна обычная Gemma в формате GGUF "
                                                   "(версия для LTX в text_encoders не подойдёт)."}, status=400)
            self.config.update(llm_custom={"model": str(model), "mmproj": str(proj) if proj else None, "dir": folder})
        await self.stop_llm()
        return await self.h_agent_status(req)

    async def h_agent_install_cancel(self, _req):
        if self.agent_installer:
            self.agent_installer.cancelled = True
        return web.json_response({"ok": True})

    async def h_agent_chat(self, req):
        body = await req.json()
        messages = body.get("messages") or []
        target = body.get("target") if body.get("target") in ag.AGENT_TARGETS else "video"
        ctx = body.get("ctx") or {}
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
        await resp.prepare(req)

        async def send(obj):
            await resp.write(f"data: {ag.dumps(obj)}\n\n".encode())

        try:
            def generation_running():
                return self.jobs or (target == "fish_audio" and getattr(self, "voice_pid", None))

            if generation_running() and not self.remote():   # the agent's model would compete with the video for video memory: wait for the end of the generation, then start by itself
                waited = 0
                while generation_running():
                    if req.transport is None or req.transport.is_closing():   # the user stopped the request or left
                        return resp
                    await send({"type": "status", "text": f"Идёт генерация — агент запустится сам, когда она закончится… (ждём {waited // 60}:{waited % 60:02d})"})
                    await asyncio.sleep(3)
                    waited += 3
            variant = await self.llm_variant()
            if not self.remote() and not self.llm.installed(variant):
                raise RuntimeError("Модель агента ещё не скачана.")
            if not self.remote() and not self.llm.alive():
                need = ag.LLM_VARIANTS[variant]["model_size"] + ag.LLM_VARIANTS[variant].get("mmproj_size", 0) + ag.LLM_VARIANTS[variant]["ctx"] * 150e3 + 1e9
                free_vram = 0
                try:   # the models of ComfyUI are unloaded only when the video memory really is too small for the agent's model
                    _s, sysd = await self.comfy_json("GET", "/system_stats", timeout=aiohttp.ClientTimeout(total=8))
                    free_vram = float(((sysd or {}).get("devices") or [{}])[0].get("vram_free") or 0)
                except Exception:
                    free_vram = 0
                if free_vram < need:
                    await send({"type": "status", "text": "Освобождаем видеопамять…"})
                    try:
                        await self.comfy_json("POST", "/free", json={"unload_models": True, "free_memory": True})
                    except Exception:
                        pass
                await send({"type": "status", "text": f'Загружаем {ag.LLM_VARIANTS[variant]["title"]}… (до минуты)'})
                self.llm.start(variant)
                await ag.wait_ready(self.session, self.llm)

            if not self.remote() and not self.llm.vision(variant) and any(m.get("images") for m in messages):
                if target=="ideograme":
                    raise RuntimeError("Выбранная локальная LLM не поддерживает изображения (нет mmproj). Выберите модель со зрением или Magic Prompt.")
                # without a vision projector the model cannot take pictures
                messages = [dict(m, images=None) for m in messages]
                await send({"type": "status", "text": "У этой модели нет файла «зрения» (mmproj) — изображения она не увидит"})
            # frames cut out of a video are the last pictures of a message and are not hero pictures (Picture N)
            ctx["images"] = sum(max(0, len(m.get("images") or []) - int(m.get("frames") or 0)) for m in messages if m["role"] == "user")
            active = [] if target == "fish_audio" else self.skills.active(ag.chat_text(messages), target, ctx.get("model"))
            if target == "actor" and not any(s["id"] == "akterskaya-igra" for s in active):
                # this mode is acting-first: its skill is always on here
                active += [s for s in self.skills.list() if s["id"] == "akterskaya-igra" and s["mode"] != "off"]
            if target == "chat" and body.get("skills"):   # the skills picked by hand for this chat (chips), whatever their Auto/Off mode
                want = [str(x) for x in body["skills"]]
                active = [s for s in self.skills.list() if s["id"] in want]
            # the Agent works by the SHORT versions of the skills (the main rules only: SHORT.md); the full texts stay for the screenwriter chat and the chat with hand-picked skills
            short_skills = {s["id"] for s in active if (s["path"] / "SHORT.md").exists()} if target not in ("chat", "script") else set()
            if target == "fish_audio":
                try:
                    rules = voicelab.DRAMA3_PROMPT.read_text(encoding="utf-8-sig")
                except OSError as exc:
                    raise RuntimeError("Не найден файл с правилами чата Fish Audio.") from exc
                await send({"type": "skills", "names": ["Правила Fish Audio Drama 3"]})
            else:
                rules = "\n\n".join(self.skills.text(s, short=s["id"] in short_skills) for s in active)
                await send({"type": "skills", "names": [s["name"] for s in active]})
            system = ag.system_prompt(rules, target, ctx)
            if self.remote():   # the real model answers, so it must say who it is (otherwise it repeats «an assistant of the program»)
                system += (f"\n\nТы работаешь на модели «{self.remote()['model']}», она подключена через интернет-сервис. Если пользователь спрашивает, какая ты модель, "
                           "назови именно её (и разработчика, если знаешь). Не говори, что ты локальная модель программы.")
            if target == "chat" and body.get("project"):   # a project is open: its skills, summary and documents go to the model
                q = next((m.get("content") or "" for m in reversed(messages) if m["role"] == "user"), "")
                pctx = await asyncio.to_thread(self.projects.context, str(body["project"]), q)
                if pctx:
                    system += "\n\n" + pctx
            if target == "chat" and body.get("web"):   # «search the internet» ticked: the last question goes to the search, the answers are given to the model
                q = next((m.get("content") or "" for m in reversed(messages) if m["role"] == "user"), "")
                await send({"type": "status", "text": "Ищу в интернете…"})
                found, search_error = [], ""
                try:
                    found = await websearch.search(self.session, await self.web_query(q))
                except websearch.SearchUnavailable as e:
                    search_error = str(e)
                except Exception as e:
                    self.note_error(f"Поиск в интернете: {type(e).__name__}")
                    search_error = "Поиск в интернете сейчас недоступен."
                if found:
                    system += ("\n\nРезультаты поиска в интернете по последнему вопросу пользователя (найдены только что). Отвечай по ним: "
                               "бери факты оттуда, не выдумывай то, чего в них нет. Если в результатах нет ответа, они противоречат друг другу или заметно устарели "
                               "(смотри даты), так и скажи. Называй сайт, откуда взят факт. Если пользователь не спрашивал про свежие данные, поиск можно не использовать.\n"
                               + websearch.as_text(found))
                else:
                    system += (f"\n\n{search_error or 'Поиск в интернете не дал результатов.'} "
                               "Скажи об этом пользователю и не выдумывай свежие данные.")
            if not self.remote():   # a local model has a fixed memory (tokens): old messages go first, so a long text of the user always fits
                limit = ag.LLM_VARIANTS[variant]["ctx"]
                est = lambda s: int(len(s or "") / 2.6) + 4   # measured on a real request: about 2.8 characters per token for Russian + the skill texts (the estimate is slightly on the careful side)
                imgs = 800 * int(ctx.get("images") or 0)
                budget = limit - 4500   # room for the answer

                def used():
                    return est(system) + sum(est(m.get("content")) for m in messages) + imgs
                dropped = 0
                while used() > budget and len(messages) > 1:
                    messages = messages[1:]   # the oldest message goes first
                    dropped += 1
                if used() > budget:
                    raise RuntimeError(f"Текст слишком большой для памяти модели Агента ({used()} из {limit}). Что делать: сократите описание (оставьте общую идею, а подробности сцен подавайте по частям: выделите кусок песни и вставьте только его сцены) "
                                       "или подключите Агента через интернет-сервис (страница LLM): там память в десятки раз больше.")
                if dropped:
                    await send({"type": "status", "text": f"Память модели почти заполнена: старые сообщения чата ({dropped}) не учитываются."})
            await send({"type": "status", "text": ("Скиллы: " + ", ".join(s["name"] for s in active) + ". Думаю…") if active else "Думаю…"})   # which skills the Agent works by is visible in every status line

            thinking = False
            payload = {"messages": [{"role": "system", "content": system}] + ag.to_openai(messages),
                       "stream": True, "temperature": 0.6, "cache_prompt": True}
            if body.get("think") != "deep":
                # "fast" (default): no hidden reasoning before the answer. On the user's machine a light request took 17 s with it
                # (about 2000 characters of thoughts) and 1.5 s without; the long-video rules took minutes with it
                payload["chat_template_kwargs"] = {"enable_thinking": False}
                payload["thinking_budget_tokens"] = 0
            async with self.llm_post(payload,
                                         timeout=aiohttp.ClientTimeout(total=None, sock_read=600)) as r:
                if r.status != 200:
                    body_text = await r.text()
                    if not self.remote() and "exceed_context_size" in body_text:
                        raise RuntimeError("Запрос не поместился в память модели Агента. Что делать: начните новый чат, отключите лишние документы и навыки проекта или сократите текст "
                                           "(для клипа вставляйте сцены по частям). Или подключите Агента через интернет-сервис (страница LLM).")
                    raise RuntimeError(llmapi.friendly_error(r.status, body_text) if self.remote() else f"Модель ответила ошибкой {r.status}: {body_text[:300]}")
                async for raw in r.content:
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    if line[5:].strip() == "[DONE]":
                        break
                    choice = (json.loads(line[5:]).get("choices") or [{}])[0]
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        await send({"type": "delta", "text": delta["content"]})
                    elif delta.get("reasoning_content") and not thinking:
                        thinking = True
                        await send({"type": "status", "text": "Думаю над сценой…"})
                    if choice.get("finish_reason"):
                        break
            await send({"type": "done"})
        except (ConnectionResetError, asyncio.CancelledError):
            raise
        except aiohttp.ClientPayloadError:
            await send({"type": "error", "message": "Связь с моделью прервалась во время ответа. Попробуйте отправить сообщение ещё раз."})
        except Exception as e:
            await send({"type": "error", "message": str(e)})
        return resp

    async def web_query(self, text):
        """A short search query from the user's message (the model drops greetings and filler); on any failure the message itself."""
        text = " ".join((text or "").split())[:600]
        try:
            payload = {"messages": [
                {"role": "system", "content": "Ты превращаешь вопрос пользователя в короткий запрос для поисковой системы. Ответь только запросом: 2-7 слов, "
                 "без кавычек и пояснений, на языке вопроса. Убери приветствия и слова-паразиты, оставь суть (место, тема, имена). "
                 "Не пиши дату и время, если пользователь про них не спрашивал."},
                {"role": "user", "content": text}],
                "stream": False, "temperature": 0, "max_tokens": 40, "chat_template_kwargs": {"enable_thinking": False}, "thinking_budget_tokens": 0}
            async with self.llm_post(payload, timeout=aiohttp.ClientTimeout(total=40)) as r:
                data = await r.json()
            q = (data["choices"][0]["message"].get("content") or "").strip().strip('"«»').splitlines()[0].strip()
            return q if 2 <= len(q) <= 200 else text
        except Exception:
            return text

    async def h_agent_translate(self, req):
        """Russian reading copy of a finished (English) prompt. Only for reading: the English text is what goes to the model."""
        body = await req.json()
        text = (body.get("text") or "").strip()[:8000]
        if not text:
            return web.json_response({"error": "Нечего переводить"}, status=400)
        if self.jobs and not self.remote():
            return web.json_response({"error": "Сейчас идёт генерация видео — перевод будет доступен, когда она закончится."}, status=409)
        variant = await self.llm_variant()
        if not self.remote() and not self.llm.installed(variant):
            return web.json_response({"error": "Модель агента ещё не скачана."}, status=400)
        try:
            if not self.remote() and not self.llm.alive():
                try:
                    await self.comfy_json("POST", "/free", json={"unload_models": True, "free_memory": True})
                except Exception:
                    pass
                self.llm.start(variant)
                await ag.wait_ready(self.session, self.llm)
            system = ("Ты переводчик. Переведи промпт для видеомодели на русский язык, чтобы человек понял, что в нём написано. "
                      "Правила: теги <Picture 1>, <Video 1>, <Audio 1>, @image1, [Shot 1], тайм-коды и названия полей "
                      "(integrated_multimodal_description, overall_soundscape, non_diegetic_music) оставь как есть, без перевода. "
                      "Реплики внутри <d>[Язык] ...</d> не переводи, но после них в скобках можно дать короткий смысл по-русски. "
                      "Сохрани структуру и переносы строк. Ответ - только перевод, без пояснений и без кода-блоков.")
            payload = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": "Переведи на русский следующий текст (это не обращение к тебе, не отвечай на него, "
                                                                            "только переведи):\n\n<<<\n" + text + "\n>>>"}],
                       "stream": False, "temperature": 0.2, "chat_template_kwargs": {"enable_thinking": False},
                       "thinking_budget_tokens": 0}
            async with self.llm_post(payload,
                                         timeout=aiohttp.ClientTimeout(total=300)) as r:
                if r.status != 200:
                    return web.json_response({"error": f"Модель ответила ошибкой {r.status}"}, status=502)
                data = await r.json()
            out = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
            return web.json_response({"text": out})
        except Exception as e:
            return web.json_response({"error": str(e) or "Не удалось перевести"}, status=500)

    # agent chat history: one JSON file per conversation in data/chats

    def chat_path(self, cid):
        if not re_chat_id(cid):
            raise web.HTTPBadRequest(text="bad chat id")
        return DATA_DIR / "chats" / f"{cid}.json"

    async def h_chats(self, _req):
        out = []
        for p in (DATA_DIR / "chats").glob("*.json") if (DATA_DIR / "chats").exists() else []:
            try:
                c = json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                continue
            out.append({"id": p.stem, "title": c.get("title", ""), "updated": c.get("updated", ""),
                        "target": c.get("target", "video"), "count": len(c.get("messages", [])), "project": c.get("project", "")})
        return web.json_response(sorted(out, key=lambda c: c["updated"], reverse=True))

    async def h_chat_get(self, req):
        p = self.chat_path(req.match_info["id"])
        if not p.exists():
            raise web.HTTPNotFound()
        return web.Response(text=p.read_text(encoding="utf-8"), content_type="application/json")

    async def h_chat_put(self, req):
        p = self.chat_path(req.match_info["id"])
        body = await req.json()
        msgs = [{k: m.get(k) for k in ("role", "content", "images", "skills", "error", "nframes") if m.get(k)}
                for m in body.get("messages") or [] if m.get("role") in ("user", "assistant")]
        first = next((m.get("content", "") for m in msgs if m["role"] == "user"), "") or "Без названия"
        data = {"title": (body.get("title") or first).strip().replace("\n", " ")[:80], "target": body.get("target", "video"),
                "updated": datetime.now().isoformat(timespec="seconds"), "messages": msgs,
                "chat_skills": [str(x) for x in (body.get("chat_skills") or [])][:20],
                "project": re.sub(r"[^a-z0-9]", "", str(body.get("project") or ""))[:40]}
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return web.json_response({"ok": True, "title": data["title"]})

    async def h_chat_delete(self, req):
        self.chat_path(req.match_info["id"]).unlink(missing_ok=True)
        return web.json_response({"ok": True})

    async def h_chats_clear(self, _req):
        for p in (DATA_DIR / "chats").glob("*.json") if (DATA_DIR / "chats").exists() else []:
            p.unlink(missing_ok=True)
        return web.json_response({"ok": True})

    async def h_skill_upload(self, req):
        files = []
        async for field in await req.multipart():
            if field.filename:
                files.append((field.filename.replace("\\", "/"), await field.read()))
        try:
            ids = await asyncio.to_thread(self.skills.save_upload, files)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True, "id": ids[0], "ids": ids})

    async def h_skill_patch(self, req):
        body = await req.json()
        self.skills.save_settings(req.match_info["id"], body.get("mode"), body.get("keywords"))
        return web.json_response({"ok": True})

    async def h_skill_delete(self, req):
        self.skills.delete(req.match_info["id"])
        return web.json_response({"ok": True})

    # projects of the LLM section

    def _proj(self, req):
        pid = req.match_info["id"]
        try:
            self.projects._meta(pid)
        except (KeyError, ValueError):
            raise web.HTTPNotFound(text="Проект не найден")
        return pid

    @staticmethod
    async def _files(req):
        files = []
        async for field in await req.multipart():
            if field.filename:
                files.append((field.filename.replace("\\", "/"), await field.read()))
        return files

    async def h_projects(self, _req):
        return web.json_response(self.projects.list())

    async def h_project_create(self, req):
        body = await req.json()
        return web.json_response({"ok": True, "id": self.projects.create(body.get("name"))})

    async def h_project_get(self, req):
        return web.json_response(self.projects.detail(self._proj(req)))

    async def h_project_patch(self, req):
        pid, body = self._proj(req), await req.json()
        if body.get("name") is not None:
            self.projects.rename(pid, body["name"])
        if body.get("summary") is not None:
            self.projects.set_summary(pid, body["summary"])
        return web.json_response({"ok": True})

    async def h_project_delete(self, req):
        pid = self._proj(req)
        self._project_chats(pid, delete=True)
        self.projects.delete(pid)
        return web.json_response({"ok": True})

    async def h_project_clear(self, req):
        pid = self._proj(req)
        self._project_chats(pid, delete=True)
        self.projects.clear(pid)
        return web.json_response({"ok": True})

    def _project_chats(self, pid, delete=False):
        n = 0
        for p in (DATA_DIR / "chats").glob("*.json") if (DATA_DIR / "chats").exists() else []:
            try:
                if json.loads(p.read_text(encoding="utf-8")).get("project") == pid:
                    n += 1
                    if delete:
                        p.unlink(missing_ok=True)
            except ValueError:
                continue
        return n

    async def h_project_docs(self, req):
        pid, files = self._proj(req), await self._files(req)
        try:
            n = await asyncio.to_thread(self.projects.add_docs, pid, files)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True, "added": n})

    async def h_project_doc_delete(self, req):
        self.projects.del_doc(self._proj(req), req.match_info["name"])
        return web.json_response({"ok": True})

    async def h_project_skills(self, req):
        pid, files = self._proj(req), await self._files(req)
        try:
            n = await asyncio.to_thread(self.projects.add_skills, pid, files)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True, "added": n})

    async def h_project_skill_delete(self, req):
        self.projects.del_skill(self._proj(req), req.match_info["name"])
        return web.json_response({"ok": True})

    async def h_project_open(self, req):
        d = self.projects.path(self._proj(req))
        try:
            subprocess.Popen(["explorer", str(d)])
        except Exception as e:
            return web.json_response({"error": str(e)}, status=500)
        return web.json_response({"ok": True, "path": str(d)})

    async def h_project_summary(self, req):
        """«Update summary»: the model rewrites the project's summary from the old one and the current chat."""
        pid, body = self._proj(req), await req.json()
        if self.jobs and not self.remote():
            return web.json_response({"error": "Сейчас идёт генерация видео — сводку можно обновить, когда она закончится."}, status=409)
        variant = await self.llm_variant()
        if not self.remote() and not self.llm.installed(variant):
            return web.json_response({"error": "Модель агента ещё не скачана."}, status=400)
        chat = "\n".join(f"{'Пользователь' if m.get('role') == 'user' else 'Помощник'}: {(m.get('content') or '')[:3000]}"
                         for m in (body.get("messages") or [])[-16:] if m.get("role") in ("user", "assistant") and m.get("content"))
        old = self.projects.detail(pid)["summary"]
        if not chat.strip() and not old.strip():
            return web.json_response({"error": "Сводку не из чего собрать: напишите что-нибудь в чате проекта."}, status=400)
        try:
            if not self.remote() and not self.llm.alive():
                try:
                    await self.comfy_json("POST", "/free", json={"unload_models": True, "free_memory": True})
                except Exception:
                    pass
                self.llm.start(variant)
                await ag.wait_ready(self.session, self.llm)
            system = ("Ты ведёшь краткую сводку проекта (его «память»). По старой сводке и последней переписке напиши новую сводку целиком: "
                      "герои и их особенности, стиль и настроение, принятые решения, о чём договорились, что осталось сделать. "
                      "Сохрани важное из старой сводки, добавь новое, убери устаревшее. Короткие пункты списком, не больше 1500 слов. "
                      "Язык: русский. Ответ - только текст сводки, без пояснений.")
            payload = {"messages": [{"role": "system", "content": system},
                                    {"role": "user", "content": f"СТАРАЯ СВОДКА:\n{old or '(пусто)'}\n\nПОСЛЕДНЯЯ ПЕРЕПИСКА:\n{chat or '(пусто)'}"}],
                       "stream": False, "temperature": 0.2, "chat_template_kwargs": {"enable_thinking": False}, "thinking_budget_tokens": 0}
            async with self.llm_post(payload, timeout=aiohttp.ClientTimeout(total=300)) as r:
                if r.status != 200:
                    return web.json_response({"error": f"Модель ответила ошибкой {r.status}"}, status=502)
                data = await r.json()
            out = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
            if not out:
                return web.json_response({"error": "Модель вернула пустой ответ"}, status=502)
            self.projects.set_summary(pid, out)
            return web.json_response({"ok": True, "summary": out})
        except Exception as e:
            return web.json_response({"error": str(e) or "Не удалось обновить сводку"}, status=500)

    async def h_index(self, _req):
        if MOTION_ENABLED:
            html = (UI_DIR / "index.html").read_text(encoding="utf-8")
            return web.Response(text=html.replace('<html lang="ru">', '<html lang="ru" data-motion>', 1),
                                content_type="text/html", headers={"Cache-Control": "no-store"})
        return web.FileResponse(UI_DIR / "index.html", headers={"Cache-Control": "no-store"})


def lora_strength(form, key, default):
    """Strength sent by the UI: a number when the LoRA is on, "off" when off, nothing -> the default (None = off)."""
    v = form.get(f"lora_{key}")
    if v in (None, ""):
        return default
    if v == "off":
        return None
    try:
        return float(v)
    except ValueError:
        return default


def re_chat_id(cid):
    return cid.isalnum() and 4 <= len(cid) <= 40


def gpu_name(raw):
    # "cuda:0 NVIDIA GeForce RTX 4060 Ti : cudaMallocAsync" -> "NVIDIA GeForce RTX 4060 Ti"
    name = raw.split(" : ")[0]
    return name.split(" ", 1)[1] if name.startswith("cuda:") and " " in name else name


def comfy_error_text(res):
    if not isinstance(res, dict):
        return "ComfyUI отклонил задание"
    err = res.get("error") or {}
    parts = [err.get("message", "") + (": " + err.get("details", "") if err.get("details") else "")]
    for node_id, ne in (res.get("node_errors") or {}).items():
        for e in ne.get("errors", []):
            parts.append(f'{ne.get("class_type", node_id)}: {e.get("message")} {e.get("details", "")}'.strip())
    return "\n".join(p for p in parts if p) or "ComfyUI отклонил задание"


def send_to_recycle_bin(paths):
    """Move files to the Recycle Bin with ONE hidden PowerShell (before: one visible blue window per file). Returns the paths that are gone."""
    paths = [Path(p) for p in ([paths] if isinstance(paths, (str, Path)) else paths)]
    if not paths:
        return []
    ps = ("Add-Type -AssemblyName Microsoft.VisualBasic; "
          "foreach ($p in ($env:H3_DEL -split '\\|')) { if ($p) { try { [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($p, 'OnlyErrorDialogs', 'SendToRecycleBin') } catch {} } }")   # '|' cannot be in a Windows path
    subprocess.run(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps], capture_output=True,
                   env={**os.environ, "H3_DEL": "|".join(str(p) for p in paths)}, creationflags=engine.CREATE_NO_WINDOW)
    return [p for p in paths if not p.exists()]


APP_STATE = web.AppKey("workspace_state", App)


MOTION_ENABLED = not getattr(sys, "frozen", False) and (ROOT.parent / "MotionStudio" / "studio.py").is_file()


@functools.lru_cache(maxsize=1)
def load_motion_studio():
    import importlib.util
    spec = importlib.util.spec_from_file_location("motion_studio", ROOT.parent / "MotionStudio" / "studio.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def motion_studio(req):
    route = "/" + req.match_info["asset"]
    if req.method == "POST":
        if req.headers.get("Origin") != f"{req.scheme}://{req.host}" or req.headers.get("X-Studio") != "1":
            raise web.HTTPForbidden()
        if not 0 < (req.content_length or 0) <= 150000000:
            raise web.HTTPBadRequest()
    module = await asyncio.to_thread(load_motion_studio)
    try:
        if req.method == "POST":
            body, mime = await asyncio.to_thread(module.write, route, await req.read())
        else:
            body, mime = await asyncio.to_thread(module.read, route)
    except KeyError:
        raise web.HTTPNotFound()
    except Exception as exc:
        raise web.HTTPBadRequest() from exc
    return web.Response(body=body, headers={"Content-Type": mime})


def build_app(comfy_override=None):
    state = App(comfy_override)
    app = web.Application(client_max_size=300 * 1024 * 1024, middlewares=[mark_generation_request])
    if MOTION_ENABLED:
        app.router.add_get("/motion/{asset:.*}", motion_studio)
        app.router.add_post("/motion/{asset:.*}", motion_studio)
    app[APP_STATE] = state
    app.on_startup.append(state.start)
    app.on_cleanup.append(state.stop)
    app.add_routes([
        web.get("/", state.h_index),
        web.get("/api/status", state.h_status),
        web.get("/api/system", state.h_system),
        web.post("/api/settings/comfy-gpu", state.h_comfy_gpu_set),
        web.get("/api/audio/info", state.h_audio_info),
        web.post("/api/audio/separate", state.h_audio_separate),
        web.get("/api/clip/abc/info", state.h_clip_abc_info),
        web.post("/api/clip/abc", state.h_clip_abc),
        web.get("/api/reflab/presets", state.reflab.h_presets),
        web.post("/api/reflab/prompt", state.reflab.h_prompt),
        web.post("/api/reflab/presets", state.reflab.h_preset_save),
        web.delete("/api/reflab/presets/{id}", state.reflab.h_preset_delete),
        web.get("/api/reflab/runs", state.reflab.h_list),
        web.post("/api/reflab/runs", state.reflab.h_save),
        web.post("/api/reflab/runs/clear", state.reflab.h_clear),
        web.post("/api/reflab/runs/{id}/rate", state.reflab.h_rate),
        web.delete("/api/reflab/runs/{id}", state.reflab.h_delete),
        web.get("/api/reflab/file/{id}/{name}", state.reflab.h_file),
        web.post("/api/reflab/folder", state.h_reflab_folder),
        web.post("/api/reflab/describe", state.h_reflab_describe),
        web.post("/api/refmodes/describe", state.h_reflab_describe),
        web.get("/api/voice/status", state.h_voice_status),
        web.get("/api/voice/drama3/status", state.h_drama3_status),
        web.get("/api/voice/drama3/catalog", lambda _req: web.json_response(voicelab.DRAMA3_FILES)),
        web.post("/api/voice/drama3/local", state.h_drama3_local),
        web.get("/api/voice/drama3/download", state.h_drama3_download_status),
        web.post("/api/voice/drama3/download", state.h_drama3_download),
        web.post("/api/voice/drama3/download/cancel", state.h_drama3_download_cancel),
        web.get("/api/voice/progress", state.h_voice_progress),
        web.get("/api/voice/vc/repair", state.h_voice_vc_repair_status),
        web.post("/api/voice/vc/repair", state.h_voice_vc_repair),
        web.get("/api/voice/drama3/render/{id}", state.h_drama3_render_progress),
        web.post("/api/voice/drama3/render/{id}/cancel", state.h_drama3_render_cancel),
        web.post("/api/voice/install", state.h_voice_install),
        web.post("/api/voice/generate", state.h_voice_generate),
        web.post("/api/voice/cancel", state.h_voice_cancel),
        web.get("/api/voice/out/{name}", state.voices.h_out),
        web.get("/api/voice/takes", state.voices.h_takes),
        web.post("/api/voice/takes/clear", state.voices.h_takes_clear),
        web.post("/api/voice/takes/{id}/star", state.voices.h_take_star),
        web.post("/api/voice/takes/{id}/rename", state.voices.h_take_rename),
        web.delete("/api/voice/takes/{id}", state.voices.h_take_delete),
        web.get("/api/voice/saved", state.voices.h_list),
        web.post("/api/voice/saved", state.voices.h_save),
        web.get("/api/voice/saved/{id}/file", state.voices.h_file),
        web.delete("/api/voice/saved/{id}", state.voices.h_delete),
        web.get("/api/setup/info", state.h_setup_info),
        web.post("/api/setup/external", state.h_setup_external),
        web.post("/api/setup/install", state.h_setup_install),
        web.post("/api/mode/add", state.h_mode_add),
        web.post("/api/settings/mirror", state.h_mirror),
        web.post("/api/settings/live-preview", state.h_live_preview),
        web.post("/api/mode/offered", state.h_mode_offered),
        web.post("/api/setup/cancel", state.h_setup_cancel),
        web.post("/api/comfy/update", state.h_comfy_update),
        web.post("/api/comfy/update-own", state.h_comfy_update_own),
        web.post("/api/prepare_item", state.h_prepare_item),
        web.post("/api/prepare_location",state.h_prepare_location),
        web.get("/api/extra_file", state.h_extra_file),
        web.post("/api/extra_file", state.h_extra_file_do),
        web.post("/api/comfy/fix-torch", state.h_comfy_fix_torch),
        web.post("/api/comfy/restart", state.h_comfy_restart),
        *v2p.routes(state, DATA_DIR),
        web.get("/api/settings/comfy-flags", state.h_comfy_flags),
        web.post("/api/settings/comfy-flags", state.h_comfy_flags),
        web.post("/api/open-driver-page", state.h_open_driver),
        web.post("/api/dmad/open", state.h_open_dmad),
        web.post("/api/results/open", state.h_results_open),
        web.post("/api/results/output-folder", state.h_output_folder_set),
        web.post("/api/results/project", state.h_project_results_set),
        web.get("/api/results/projects", state.h_workspace_projects),
        web.post("/api/dmad/folder", state.h_dmad_folder),
        web.post("/api/dmad/install", state.h_dmad_install),
        web.post("/api/clipboard", state.h_clipboard),
        web.post("/api/support", state.h_support),
        web.post("/api/rent/open", state.h_rent_open),
        web.get("/api/rent/info", state.h_rent_info),
        web.post("/api/ltx/navigation-status", state.h_ltx_navigation_status),
        web.get("/api/queue/saved", state.h_queue_saved),
        web.post("/api/queue/resume", state.h_queue_resume),
        web.post("/api/queue/discard", state.h_queue_discard),
        web.post("/api/search-web", state.h_search_web),
        web.post("/api/report", state.h_report),
        web.post("/api/setup/reset", state.h_setup_reset),
        web.post("/api/generate/video", state.video_route("video", state.h_generate_video)),
        web.get("/ui/ltx.js",ltx.ui),
        web.get("/api/ltx/status", functools.partial(ltx.status,state)),
        web.post("/api/ltx/nodes", functools.partial(ltx.ltx_node_action,state,root=ROOT)),
        web.get("/api/ltx/loras", functools.partial(ltx.lora_list,state)),
        web.post("/api/ltx/loras/open-folder", functools.partial(ltx.lora_open_folder,state)),
        web.post("/api/ltx/enhance", functools.partial(ltx.enhance,state)),
        web.post("/api/generate/ltx", functools.partial(ltx.generate,state,root=ROOT,project_of=studio_project_of,tag_outputs=tag_studio_outputs)),
        web.get("/api/accelerated/status", functools.partial(accelerated.status, state)),
        web.get("/ui/accelerated.js", accelerated.ui),
        web.post("/api/accelerated/prepare", functools.partial(accelerated.prepare, state)),
        web.post("/api/accelerated/file", functools.partial(accelerated.file_action, state)),
        web.post("/api/generate/accelerated", state.video_route('accelerated', functools.partial(accelerated.generate, state))),
        web.post("/api/generate/krea", state.image_route(state.h_generate_krea)),
        web.get("/api/quant-runtime/status", state.h_quant_runtime_status),
        web.post("/api/quant-runtime/repair", state.h_quant_runtime_repair),
        web.get("/api/ideogram/status", state.h_ideogram_status),
        web.post("/api/ideogram/caption", state.h_ideogram_caption),
        web.post("/api/ideogram/magic", state.h_ideogram_magic),
        web.get("/api/rh_images", state.h_rh_images),
        web.post("/api/rh_images", state.h_rh_images),
        web.post("/api/rh_images/check", state.h_rh_images_check),
        web.get("/api/dlss_check", state.h_dlss_check),
        web.post("/api/dlss_open", state.h_dlss_open),
        *dlss_setup.routes(state),
        web.post("/api/upscale", state.h_upscale),
        web.post("/api/upscale_file", state.h_upscale_file),
        web.post("/api/grain", state.h_grain),
        web.get("/api/texture/info", state.h_texture_info),
        web.post("/api/texture/prepare", state.h_texture_prepare),
        web.post("/api/texture/run", state.h_texture_run),
        web.get("/api/td/info", state.h_td_info),
        web.post("/api/td/install", state.h_td_install),
        web.post("/api/td/run", state.h_td_run),
        web.post("/api/td/prepare", state.h_td_prepare),
        web.post("/api/td/prepare-cancel", state.h_td_prepare_cancel),
        web.post("/api/icons/prepare", state.h_icons_prepare),
        web.get("/api/td/file", state.h_td_file),
        web.get("/api/td/library", state.h_td_library),
        web.get("/api/td/library-file", state.h_td_library_file),
        web.get("/vendor/{name}", state.h_vendor),
        web.post("/api/td/save-to", state.h_td_save_to),
        web.post("/api/td/open", state.h_td_open),
        web.get("/api/icons/info", state.h_icons_info),
        web.get("/api/icons/models", state.h_icons_models),
        web.post("/api/icons/models", state.h_icons_models),
        web.post("/api/icons/cut", state.h_icons_cut),
        web.post("/api/icons/prep", state.h_icons_prep),
        web.post("/api/icons/picture", state.h_icons_picture),
        web.post("/api/icons/video", state.h_icons_video),
        web.post("/api/icons/run", state.h_icons_run),
        web.post("/api/icons/open", state.h_icons_open),
        web.get("/api/icons/frame", state.h_icons_frame),
        web.post("/api/icons/frames", state.h_icons_frames),
        web.post("/api/icons/rebuild_sprite", state.h_icons_rebuild_sprite),
        web.get("/api/version", lambda _req: web.json_response({"version": APP_VERSION,
                                                                 "built": build_stamp()})),
        web.post("/api/nodes/install", state.h_nodes_install),
        web.post("/api/nodes/fix", state.h_nodes_fix),
        web.get("/api/update/check", state.h_update_check),
        web.get("/api/update/progress", state.h_update_progress),
        web.post("/api/update/install", state.h_update_install),
        web.post("/api/generate/qwen", state.image_route(state.h_generate_qwen)),
        web.post("/api/generate/inpaint", state.image_route(state.h_generate_inpaint)),
        web.post("/api/generate/lipsync", state.video_route("lipsync", state.h_generate_lipsync)),
        web.get("/api/nodes", state.h_nodes),
        web.get("/api/models/files", state.h_models_files),
        web.post("/api/models/pick", state.h_models_pick),
        web.post("/api/models/local", state.h_local_models),
        web.get("/api/models/compat", state.h_models_compat),
        web.post("/api/loras/custom/mode", state.h_loras_custom_mode),
        web.post("/api/loras/strength", state.h_lora_strength),
        web.post("/api/image/tune", state.h_image_tune),
        web.post("/api/models/open", state.h_models_open),
        web.post("/api/models/location", state.h_model_location),
        web.post("/api/models/download", state.h_models_download),
        web.post("/api/models/download/cancel", state.h_models_download_cancel),
        web.post("/api/models/variant", state.h_models_variant),
        web.get("/api/wf/list", state.h_wf_list),
        web.post("/api/wf/add", state.h_wf_add),
        web.get("/api/wf/{id}", state.h_wf_get),
        web.delete("/api/wf/{id}", state.h_wf_delete),
        web.post("/api/generate/custom", state.h_generate_custom),
        web.get("/api/loras/custom", state.h_loras_custom),
        web.post("/api/loras/custom", state.h_loras_custom_set),
        web.post("/api/generate/refs", state.video_route("refs", state.h_generate_refs)),
        web.post("/api/generate/actor", state.video_route("actor", state.h_generate_actor)),
        web.post("/api/generate/swap", state.video_route("swap", state.h_generate_swap)),
        web.post("/api/generate/long", state.video_route("long", state.h_generate_long)),
        web.post("/api/montage", state.h_montage),
        web.post("/api/montage_ff", state.h_montage_ff),
        web.get("/api/ffmpeg", state.h_ffmpeg),
        web.get("/api/thumb/{id}", state.h_thumb),
        web.post("/api/export_to", state.h_export_to),
        web.get("/api/long/state", state.h_long_state),
        web.get("/api/long/settings", state.h_studio_settings),
        web.post("/api/long/settings", state.h_studio_settings),
        web.get("/api/long/project", state.h_long_project),
        web.post("/api/long/project", state.h_long_project),
        web.get("/api/long/ref/{run}/{name}", state.h_long_ref),
        web.post("/api/long/stage", state.h_long_stage),
        web.post("/api/generate/action", state.video_route("action", state.h_generate_action)),
        web.get("/api/action/info", state.h_action_info),
        web.get("/api/cloud", state.h_cloud_get),
        web.post("/api/cloud", state.h_cloud_set),
        web.post("/api/cloud/test", state.h_cloud_test),
        web.post("/api/setup/cloud", state.h_setup_cloud),
        web.post("/api/interrupt", state.h_interrupt),
        web.post("/api/free_mem", state.h_free_mem),
        web.get("/api/llmapi", state.h_llmapi_get),
        web.post("/api/llmapi", state.h_llmapi_set),
        web.post("/api/llmapi/test", state.h_llmapi_test),
        web.post("/api/llmapi/models", state.h_llmapi_models),
        web.get("/api/agent/status", state.h_agent_status),
        web.post("/api/agent/translate", state.h_agent_translate),
        web.post("/api/agent/install", state.h_agent_install),
        web.post("/api/agent/install/cancel", state.h_agent_install_cancel),
        web.post("/api/agent/model", state.h_agent_model),
        web.post("/api/agent/variant", state.h_agent_variant),
        web.post("/api/speech/transcribe", state.h_transcribe),
        web.post("/api/speech/folder", state.h_speech_folder),
        web.post("/api/agent/chat", state.h_agent_chat),
        web.get("/api/agent/chats", state.h_chats),
        web.delete("/api/agent/chats", state.h_chats_clear),
        web.get("/api/agent/chats/{id}", state.h_chat_get),
        web.put("/api/agent/chats/{id}", state.h_chat_put),
        web.delete("/api/agent/chats/{id}", state.h_chat_delete),
        web.get("/api/projects", state.h_projects),
        web.post("/api/projects", state.h_project_create),
        web.get("/api/projects/{id}", state.h_project_get),
        web.patch("/api/projects/{id}", state.h_project_patch),
        web.delete("/api/projects/{id}", state.h_project_delete),
        web.post("/api/projects/{id}/clear", state.h_project_clear),
        web.post("/api/projects/{id}/docs", state.h_project_docs),
        web.delete("/api/projects/{id}/docs/{name}", state.h_project_doc_delete),
        web.post("/api/projects/{id}/skills", state.h_project_skills),
        web.delete("/api/projects/{id}/skills/{name}", state.h_project_skill_delete),
        web.post("/api/projects/{id}/open", state.h_project_open),
        web.post("/api/projects/{id}/summary", state.h_project_summary),
        web.post("/api/agent/skills", state.h_skill_upload),
        web.patch("/api/agent/skills/{id}", state.h_skill_patch),
        web.delete("/api/agent/skills/{id}", state.h_skill_delete),
        web.get("/api/results", state.h_results_get),
        web.post("/api/results", state.h_results_set),
        web.get("/api/window-gpu", state.h_window_gpu_get),
        web.post("/api/full-mode", state.h_full_mode_set),
        web.post("/api/window-gpu", state.h_window_gpu_set),
        web.post("/api/results/backfill", state.h_results_backfill),
        web.post("/api/results/clean", state.h_results_clean),
        web.get("/api/library", state.h_library),
        web.post("/api/library/import-video", state.h_library_import_video),
        web.patch("/api/library/{id}", state.h_library_patch),
        web.delete("/api/library/{id}", state.h_library_delete),
        web.post("/api/library/delete", state.h_library_delete_many),
        web.post("/api/library/trash", state.h_library_trash),
        web.post("/api/frame", state.h_frame_save),
        web.get("/api/rhlib", state.h_rhlib_get),
        web.post("/api/rhlib/id", state.h_rhlib_id),
        web.post("/api/rhlib/link", state.h_open_link),
        web.post("/api/rhlib/run", state.h_rhlib_run),
        web.post("/api/generate/rh_refs", state.h_generate_rhrefs),
        web.post("/api/generate/rh_video", state.h_generate_rhvideo),
        web.post("/api/generate/rh_lipsync", state.h_generate_rhlipsync),
        web.post("/api/generate/rh_action", state.h_generate_rhaction),
        web.post("/api/generate/rh_actionsc", state.h_generate_rhactionsc),
        web.get("/api/refmodes", state.refmodes.h_list),
        web.post("/api/refmodes", state.refmodes.h_save),
        web.delete("/api/refmodes/{id}", state.refmodes.h_delete),
        web.get("/api/refmodes/{id}/file/{name}", state.refmodes.h_file),
        web.get("/api/file/{id}", state.h_file),
        web.get("/api/srcfile/{id}", state.h_srcfile),
        web.get("/api/events", state.h_events),
        web.static("/ui", UI_DIR),
    ])
    return app


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--comfy", help="always use this ComfyUI URL (skips the setup wizard)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true", help="open the UI in the default browser")
    args = ap.parse_args()

    app = build_app(args.comfy)
    if args.open:
        async def open_browser(_app):
            asyncio.get_running_loop().call_later(1, webbrowser.open, f"http://127.0.0.1:{args.port}")
        app.on_startup.append(open_browser)
    web.run_app(app, host="127.0.0.1", port=args.port, print=lambda *_: print(f"Minimax H3 Workspace: http://127.0.0.1:{args.port}"))


if __name__ == "__main__":
    main()
