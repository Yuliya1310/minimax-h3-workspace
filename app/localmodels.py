"""Local model discovery. Only explicit requests can add links to ComfyUI."""
import asyncio
import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from aiohttp import web
import catalog
import extrafiles
import sheetsage
import texture3d
import workflows as wf
import v2p


def entries(app, root, group):
    rows = []
    def add(cat, name, url="", size=0, title="", role="", bundle=False):
        # Some catalog sizes are rough download estimates, not the actual byte counts.
        size = {"taeh3.safetensors":9791388,
                "minimax_h3_video_vae_int8_convrot.safetensors":3171670912}.get(name, size)
        rows.append(dict(category=cat, name=name, url=url, size=size, title=title,
                         role=role, bundle=bundle, id=f"{cat}/{role}/{name}"))
    if group in wf.TD_MODELS:
        for cls, _, path in wf.TD_MODELS[group]:
            f = wf.TD_FILES[path.split("/")[-1].lower()]
            add(app.TD_FOLDERS[cls], f["file"], f["page"], f["size"])
    elif group == "texture":
        graph = json.loads((root / "graphs3d/texture.json").read_text(encoding="utf8"))
        for node, (field, cat, size, repo) in texture3d.FILES.items():
            file = Path(graph[node]["inputs"][field].replace(chr(92), "/")).name
            if node == "44:9":
                file = "ultratex_flux2_vae_fp32.safetensors"
                f = wf.TD_FILES["flux2-vae.safetensors"]
                add(cat, f["file"], f["page"], f["size"], "Альтернативный VAE · достаточно одного")
            add(cat, file, "https://huggingface.co/" + repo + file, size)
    elif group == "icons":
        for _, _, _, f in app.icon_files():
            add(f["sub"], f["file"], f["url"], f["size"], f["what"])
        add("RMBG", "model.safetensors", "https://huggingface.co/1038lab/RMBG-2.0",
            884878856, "RMBG-2.0 · веса для удаления фона")
    elif group == "sheet":
        add("audio_encoders", sheetsage.MODEL_FILE, sheetsage.MODEL_URL, title="SheetSage 2 · CC BY-NC 4.0")
    elif group == "omni":
        for name, repo in app.VOICE_REPOS.items():
            add("omnivoice", name, "https://huggingface.co/" + repo, bundle=True)
    elif group == "v2p":
        for m in v2p.MODELS.values():
            add("VLM", m["folder"], "https://huggingface.co/Qwen/" + m["folder"], int(m["gb"]*1e9), bundle=True)
    elif group == "lora":
        if app.locked():
            raise ValueError("Для своих LoRA включите расширенный режим в настройках.")
        add("loras", "*.safetensors", title="Своя LoRA")
        for key, f in extrafiles.FILES.items():
            add("loras",f["name"],f["url"],f["size"],
                "DMAD · черновик" if key=="draft" else "DMAD · движение")
    elif group == "catalog":
        for role, versions in catalog.VARIANTS.items():
            for variant, f in versions.items():
                if app.locked() and app.choice().get(role) != variant:
                    continue
                add(f["category"], f["file"], f["url"], f["size"], catalog.ROLE_TITLES[role], role)
    else:
        raise ValueError("Неизвестный раздел моделей.")
    return rows


def matches(row, path):
    if row.get("custom"):
        return path.suffix.lower()==".safetensors" and path.name == row["name"]
    if row["category"] == "RMBG" and path.parent.name.lower() != "rmbg-2.0":
        return False
    if row["name"] == "*.safetensors":
        return path.suffix.lower() == ".safetensors"
    return path.name.lower() in {n.lower() for n in (row["name"], *catalog.FILE_ALIASES.get(row["name"], ()))}


def tensors(path):
    # Read only the index. Never import code or deserialize weights.
    size = path.stat().st_size
    with path.open("rb") as stream:
        length = int.from_bytes(stream.read(8), "little")
        if not 2 < length <= min(size-9, 32*1024**2):
            raise ValueError("Нет корректного заголовка safetensors.")
        info = json.loads(stream.read(length))
    if not isinstance(info, dict):
        raise ValueError("Некорректное описание тензоров.")
    info.pop("__metadata__", None)
    spans = sorted(tuple(v["data_offsets"]) for v in info.values())
    end = 0
    for start, stop in spans:
        if start != end or stop < start:
            raise ValueError("Нарушена структура весов.")
        end = stop
    if end != size-length-8:
        raise ValueError("Проверьте, полностью ли скачаны веса.")
    return info


def validate(row, src):
    if not matches(row, src):
        raise ValueError("Имя не соответствует модели из списка.")
    if row["bundle"]:
        if not src.is_dir():
            raise ValueError("Выберите папку модели целиком.")
        cfg = json.loads((src / "config.json").read_text(encoding="utf-8-sig"))
        if not isinstance(cfg, dict) or not cfg:
            raise ValueError("Не найдено описание модели.")
        required = ["model.safetensors", "audio_tokenizer/model.safetensors"]
        if row["category"] == "VLM":
            if cfg.get("model_type") != "qwen3_vl":
                raise ValueError("Ожидается модель Qwen3-VL.")
            idx = src / "model.safetensors.index.json"
            required = list(set(json.loads(idx.read_text(encoding="utf8"))["weight_map"].values())) if idx.exists() else ["model.safetensors"]
            if not required or any(Path(n).name != n or not n.endswith(".safetensors") for n in required):
                raise ValueError("Неверный индекс весов.")
            if not (src / "tokenizer.json").is_file() or not (src / "preprocessor_config.json").is_file():
                raise ValueError("Нет токенизатора или конфигурации обработки изображений.")
        for name in required:
            tensors(src / name)
        if sum((src / n).stat().st_size for n in required) < row["size"]*.93:
            raise ValueError("Размер весов не соответствует выбранному варианту.")
    else:
        if row.get("role","").startswith("ltx_dit_") and src.suffix.lower()==".gguf":
            with src.open("rb") as stream: header=stream.read(24)
            if len(header)!=24 or header[:4]!=b"GGUF" or int.from_bytes(header[4:8],"little") not in (2,3) or not int.from_bytes(header[8:16],"little"):
                raise ValueError("Неверный заголовок GGUF или неполный файл.")
            if row["size"] and abs(src.stat().st_size-row["size"])>max(row["size"]*.03,4096):
                raise ValueError("Размер GGUF не соответствует ожидаемому. Проверьте полноту файла.")
            return
        info = tensors(src)
        if row["name"] == "*.safetensors" or row["category"] == "loras" and row.get("custom"):
            if not any(re.search(r"lora[._](up|down|a|b)|lora_[ab]|hada_w|lokr_w", k, re.I) for k in info):
                raise ValueError("Не найдены тензоры LoRA.")
        elif row["size"] and src.name.lower() == row["name"].lower():
            tolerance = .12 if row["role"] else .015
            if abs(src.stat().st_size-row["size"]) > max(row["size"]*tolerance, 4096):
                raise ValueError("Размер отличается от каталога. Проверьте версию и полноту файла.")


def scan(folder, rows):
    if not folder.is_dir():
        raise ValueError("Папка не найдена.")
    hits = []
    by_name = {}
    for row in rows:
        for name in (row["name"], *catalog.FILE_ALIASES.get(row["name"], ())):
            by_name.setdefault(name.lower(), []).append(row)
    for i, (base, dirs, files) in enumerate(os.walk(folder)):
        if i >= 5000:
            return hits, True
        dirs[:] = [d for d in dirs if not (Path(base)/d).is_symlink() and not os.path.isjunction(Path(base)/d)]
        for name in [Path(base).name, *files]:
            candidates = by_name.get(name.lower(), [])
            if name.lower().endswith(".safetensors"):
                candidates = candidates + by_name.get("*.safetensors", [])
            for row in candidates:
                path = Path(base) if row["bundle"] else Path(base)/name
                if not matches(row, path):
                    continue
                try:
                    validate(row, path)
                except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    continue
                hits.append({"id":row["id"], "path":str(path)})
                if len(hits) >= 100:
                    return hits, True
    return hits, False


def destination(row, folder, src):
    if row["bundle"]:
        return folder / row["name"]
    if row["category"] == "RMBG":
        return folder / "RMBG-2.0" / row["name"]
    name = src.name if row["name"] == "*.safetensors" else row["name"]
    return folder / "Workspace" / name


def attach(row, folder, src):
    validate(row, src)
    dest = destination(row, folder, src)
    if os.path.lexists(dest):
        if dest.samefile(src):
            return dest
        raise ValueError(f"Путь уже занят: {dest}. Существующие файлы сохранены.")
    if row["bundle"] and (dest.is_relative_to(src) or src.is_relative_to(dest)):
        raise ValueError("Папки источника и назначения вложены друг в друга.")
    if dest.parent != folder and (dest.parent.is_symlink() or os.path.isjunction(dest.parent)):
        raise ValueError("Папка назначения является ссылкой. Проверьте путь.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if row["bundle"]:
        import tempfile
        # Expose data only, never scripts. Publish a complete directory in one rename on Windows.
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".local-") as tmp:
            stage = Path(tmp) / row["name"]
            stage.mkdir()
            for base, dirs, files in os.walk(src):
                dirs[:] = [d for d in dirs if not d.startswith(".") and not os.path.isjunction(Path(base)/d)]
                for name in files:
                    f = Path(base) / name
                    if f.suffix.lower() not in {".safetensors",".json",".model",".txt",".tiktoken",".jinja"}:
                        continue
                    target = stage / f.relative_to(src)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    add_link(f, target)
            validate(row, stage)
            stage.rename(dest)
    else:
        add_link(src, dest)
    return dest


def add_link(src, dest):
    try:
        os.link(src, dest)
    except FileExistsError:
        raise
    except OSError:
        try:
            dest.symlink_to(src)
        except OSError:
            raise ValueError("Windows не разрешила создать ссылку. Для файлов на другом диске можно подключить папку через extra_model_paths.yaml. Копия не создана.") from None


async def inventory(app, rows):
    if app.rh() or urlparse(app.comfy).hostname not in ("localhost","127.0.0.1","::1"):
        return "Подключите локальный ComfyUI. Изменения на удалённом сервере недоступны."
    async def get(endpoint):
        try:
            status, data = await app.comfy_json("GET", endpoint, timeout=aiohttp.ClientTimeout(total=6, sock_connect=2))
            return data if status == 200 else None
        except (aiohttp.ClientConnectorError, asyncio.TimeoutError):
            return False
        except Exception:
            return None
    kinds = await get("/experiment/models")
    if not isinstance(kinds, list):
        if kinds is False or not isinstance(await get("/system_stats"), dict):
            return "ComfyUI не отвечает. Поиск на диске доступен. Для подключения запустите ComfyUI."
        kinds = []
    roots = {k["name"]:[Path(p) for p in k.get("folders") or [] if isinstance(p,str) and Path(p).is_absolute()]
             for k in kinds if isinstance(k,dict) and isinstance(k.get("name"),str)}
    cats = {r["category"] for r in rows}
    if "omnivoice" in cats:
        base = await app.voice_models_dir()
        if base:
            roots["omnivoice"] = [base]
    if "VLM" in cats:
        base = await v2p.V2P(app).models_dir()
        roots["VLM"] = [base/"VLM"] if base else []
    if any(not roots.get(c) for c in cats):
        base, _ = await app.comfy_dirs()
        if base:
            for cat in cats:
                if not roots.get(cat):
                    roots[cat] = [base / cat]
    async def read(cat):
        names = await get("/models/"+cat) if cat not in ("RMBG","VLM","omnivoice") else []
        return cat, [n for n in names if isinstance(n,str)] if isinstance(names,list) else []
    lists = dict(await asyncio.gather(*(read(c) for c in cats)))
    for row in rows:
        cat = row["category"]
        folders = roots.get(cat, [])
        folder = next((d for d in folders if d.is_dir()), next(iter(folders), None))
        if not folder:
            continue
        row["folder"] = str(folder)
        row["target"] = str(destination(row,folder,Path(row["name"])))
        if row["name"] == "*.safetensors":
            continue
        names = [n for n in lists[cat] if matches(row, Path(n.replace(chr(92),"/")))]
        if row["bundle"] or cat == "RMBG":
            names = [str(destination(row,folder,Path(row["name"])).relative_to(folder))]
        for name in names:
            rel = Path(name.replace(chr(92),"/"))
            if rel.is_absolute() or ".." in rel.parts or rel.drive:
                continue
            found = next((p/rel for p in folders if (p/rel).exists()), None)
            if found:
                row.update(path=str(found), relative=name)
                if row["bundle"]:
                    try:
                        await asyncio.to_thread(validate,row,found)
                    except (ValueError,KeyError,TypeError,AttributeError,OSError):
                        row["warning"] = "Папка занята. Не удалось подтвердить комплектность модели."
                break
        if names and not row.get("path") and not row["bundle"] and cat != "RMBG":
            row["relative"] = names[0]
    return ""


def local_path(raw):
    raw = str(raw or "").strip().strip('"')
    p = Path(raw)
    if not p.is_absolute() or raw.startswith(("//",chr(92)*2)) or ".." in p.parts or ":" in raw[2:]:
        raise ValueError("Укажите полный путь на локальном диске.")
    return p


async def handle(app, root, request):
    if request.content_type != "application/json" or request.headers.get("X-Workspace") != "local-models":
        raise web.HTTPForbidden()
    try:
        body = await request.json()
        action = body["action"]
        rows = entries(app,root,body["group"])
        if action == "list":
            warning = await inventory(app,rows)
            return web.json_response(dict(rows=rows, warning=warning, locked=app.locked()))
        src = local_path(body["path"])
        if action == "scan":
            hits, limited = await asyncio.to_thread(scan,src,rows)
            return web.json_response(dict(hits=hits, limited=limited))
        row = next((r for r in rows if r["id"] == body["id"]), None)
        if not row or action not in ("check","link"):
            raise ValueError("Выберите модель из списка.")
        if body.get("custom"):
            if app.locked() or body["group"] != "catalog" or not row.get("role"):
                raise ValueError("Ручной выбор недоступен для этого раздела.")
            role = row["role"]
            known = [r for r in rows if matches(r,src)]
            if known:
                row = next((r for r in known if r["role"]==role), None)
                if not row:
                    raise ValueError("Этот файл относится к другой модели из каталога.")
            else:
                if not catalog.looks_right(role,src.name):
                    raise ValueError("Название файла не соответствует выбранной роли. Проверьте вариант модели.")
                row = dict(row,name=src.name,size=0,custom=True)
        if action == "check":
            await asyncio.to_thread(validate,row,src)
            return web.json_response({"ok":True})
        warning = await inventory(app,[row])
        if warning or not row.get("folder") or row["folder"] != body.get("folder"):
            raise ValueError(warning or "Папка ComfyUI изменилась. Обновите список.")
        folder = Path(row["folder"])
        if row.get("relative"):
            if not row.get("path") or not src.samefile(row["path"]):
                raise ValueError("Такая модель уже есть в ComfyUI. Другая версия не будет записана поверх неё.")
            return web.json_response({"path":row["path"],"relative":row["relative"]})
        if getattr(app,"installer",None) or any(task and not task.done() for task in
                (getattr(app,"td_task",None),getattr(app,"drama3_task",None))):
            raise ValueError("Дождитесь завершения установки.")
        if src.is_relative_to(folder) and not row["bundle"] and row["category"] != "RMBG":
            await asyncio.to_thread(validate,row,src)
            dest = src
        else:
            dest = await asyncio.to_thread(attach,row,folder,src)
        return web.json_response({"path":str(dest),"relative":str(dest.relative_to(folder))})
    except (OSError,ValueError) as exc:
        return web.json_response({"error":str(exc)},status=400)
    except (TypeError, KeyError, AttributeError, RecursionError):
        return web.json_response({"error":"Не удалось проверить формат файла или ответ ComfyUI."},status=400)
