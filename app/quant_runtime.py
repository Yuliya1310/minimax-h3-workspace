"""Read-only diagnosis of the actual ComfyUI quantization runtime, plus narrowly scoped repair plan."""
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlparse

NAMES = ("comfy-kitchen", "comfy-aimdo")
METHODS = ("optimize_for_gemm", "optimize_for_gemv")
ERROR_RE = re.compile(r"QuantizedTensor.*has no attribute.*optimize_for_gem[vm]", re.I | re.S)
PIN_RE = re.compile(r"^(comfy-kitchen|comfy-aimdo)\s*==\s*([0-9]+(?:\.[0-9]+){1,3})(?:\s*(?:#.*)?)?$", re.I)

# Run in the ComfyUI Python, not the Workspace Python. No torch import, no GPU or package installation.
PROBE = r"""
import ast,json,importlib.metadata as md,importlib.util
from pathlib import Path
out={'versions':{},'methods':None}
for name in ('comfy-kitchen','comfy-aimdo'):
    try:
        dist=md.distribution(name)
        out['versions'][name]=dist.version
        if name=='comfy-kitchen':
            spec=importlib.util.find_spec('comfy_kitchen')
            f=Path(next(iter(spec.submodule_search_locations)))/'tensor'/'base.py' if spec and spec.submodule_search_locations else Path(dist.locate_file('comfy_kitchen/tensor/base.py'))
            if f.is_file():
                t=ast.parse(f.read_text(encoding='utf8'))
                c=next((n for n in ast.walk(t) if isinstance(n,ast.ClassDef) and n.name=='QuantizedTensor'),None)
                if c is not None:
                    out['methods']=[n.name for n in c.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))]
    except md.PackageNotFoundError:
        out['versions'][name]=None
    except Exception:
        pass
print(json.dumps(out))
"""


def graph_needs_runtime(graph):
    return any(
        isinstance(value, str) and re.search(r"(?:convrot|int8|fp8|fp4|mxfp)", value, re.I)
        and value.lower().endswith((".safetensors", ".sft"))
        for spec in (graph or {}).values() for value in (spec.get("inputs") or {}).values()
    )


def declared_requirements(root):
    req = root / "requirements.txt"
    raw = req.read_text(encoding="utf-8-sig")
    pins = {}
    for line in raw.splitlines():
        m = PIN_RE.fullmatch(line.strip())
        if m: pins[m.group(1).lower()] = m.group(2)
    return pins


def required_methods(root):
    f = root / "comfy" / "model_prefetch.py"
    if not f.is_file(): return []
    raw = f.read_text(encoding="utf8", errors="replace")
    return [m for m in METHODS if "." + m + "(" in raw]


def evaluate(pins, required, versions, methods):
    rows = [{"name": n, "required": pins.get(n), "installed": versions.get(n)}
            for n in NAMES if n in pins or n in versions]
    mismatch = [r for r in rows if r["required"] and r["installed"] != r["required"]]
    missing_methods = [m for m in required if methods is not None and m not in methods]
    missing_kitchen = "comfy-kitchen" in versions and versions["comfy-kitchen"] is None and bool(required)
    specs = [r["name"]+"=="+r["required"] for r in mismatch]
    if (missing_methods or missing_kitchen) and pins.get("comfy-kitchen"):
        spec = "comfy-kitchen=="+pins["comfy-kitchen"]
        if spec not in specs: specs.append(spec)
    if mismatch or missing_methods or missing_kitchen:
        messages = [r["name"]+": установлена "+(r["installed"] or "нет")+", нужна "+r["required"] for r in mismatch]
        if missing_methods: messages.append("ComfyUI требует отсутствующие методы QuantizedTensor: "+", ".join(missing_methods))
        if missing_kitchen and not mismatch: messages.append("Не установлена библиотека comfy-kitchen")
        return {"state":"incompatible","message":"Несовместимые библиотеки движка INT8/квантования. " + "; ".join(messages),
                "packages":rows,"specs":specs,"repairable":bool(specs)}
    if not pins or (required and methods is None):
        return {"state":"unknown","message":"Не удалось полностью проверить совместимость библиотек по требованиям этой копии ComfyUI.",
                "packages":rows,"specs":[],"repairable":False}
    return {"state":"ready","message":"Библиотеки INT8/квантования совместимы с этой копией ComfyUI.",
            "packages":rows,"specs":[],"repairable":False}


def check(root, python, env, creationflags=0):
    root = Path(root); python = Path(python)
    try:
        if not (root/"requirements.txt").is_file() or not python.is_file():
            raise OSError("Не найдены requirements.txt или Python выбранного ComfyUI")
        pins = declared_requirements(root)
        required = required_methods(root)
        r = subprocess.run([str(python), "-s", "-c", PROBE], cwd=str(root), env=env,
                           capture_output=True, timeout=20, creationflags=creationflags)
        if r.returncode: raise RuntimeError(r.stderr.decode("utf8","replace")[-250:])
        o = json.loads(r.stdout.decode("utf8","replace").strip().splitlines()[-1])
        result = evaluate(pins, required, o["versions"], o["methods"])
    except (OSError, ValueError, KeyError, IndexError, RuntimeError, subprocess.TimeoutExpired) as e:
        result = {"state":"unknown","message":"Не удалось проверить INT8-библиотеки: "+(str(e) or type(e).__name__),
                  "packages":[],"specs":[],"repairable":False}
    return {**result,"root":str(root.resolve()),"python":str(python.resolve())}


def repair_args(python, specs):
    if not specs or any(not PIN_RE.fullmatch(s) for s in specs):
        raise ValueError("Нужны точные версии двух разрешённых библиотек из requirements.txt")
    return [str(python),"-s","-m","pip","install","--no-deps","--only-binary=:all:",
            "--index-url","https://pypi.org/simple","--force-reinstall",*specs]
