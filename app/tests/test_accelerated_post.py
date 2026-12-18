"""Own build: «Плавность» / «×2» on the accelerated page, also for clips trimmed by Video Slice (over 15 s)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import accelerated
import workflows as wf

NAMES = {k: k for k in ("base", "adapter", "text_encoder", "video_vae", "audio_vae", "realism", "lms", "afterlight")}
MODELS = {"relayvsr_unet": "ru", "relayvsr_vae": "rv"}


@pytest.mark.parametrize("seconds", (5, 10, 20, 30))
@pytest.mark.parametrize("reference", (False, True))
def test_post(seconds, reference):
    g, stages, _ = accelerated.graph(NAMES, "p", 1344, 768, seconds, 1, steps=2, first="a.png", reference=reference,
                                     extra_refs=("b.png",) if reference else ())
    wf.post_video(g, stages, MODELS, 1, "x2", 0.7, 1344, 768)
    cv = next(n for n in g.values() if n["class_type"] == "CreateVideo")
    assert cv["inputs"]["fps"] == 48.0 and cv["inputs"]["images"] == ["PU7", 0]
    assert g["PRF"]["inputs"]["frames"] == ["13", 0] and g["PU4"]["inputs"]["images"] == ["PRF", 0]
    for n in g.values():   # every link points to an existing node
        for v in n["inputs"].values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                assert v[0] in g
    assert set(g) <= set(stages)


def test_untouched_without_post():
    a = accelerated.graph(NAMES, "p", 1344, 768, 20, 1)
    b = accelerated.graph(NAMES, "p", 1344, 768, 20, 1)
    wf.post_video(b[0], b[1], MODELS, 1)
    assert a == b
