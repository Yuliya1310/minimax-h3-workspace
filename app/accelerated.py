"""Independent pi-H3 1.5 workflow and preparation endpoints.

Recipe: Lakonik/ComfyUI-piFlow workflows/pi-H3-1_5.json (non-DWD).
Kijai's standard-key LoRA conversions use ordinary LoraLoaderModelOnly.
No settings or models of the existing video workflows are changed.
"""
import asyncio
import json
import math
import os
import webbrowser
from pathlib import Path

from aiohttp import web
import catalog
import workflows as wf
import extrafiles

SCHEDULER = "ManualSigmas"
MAX_SECONDS = 30
EXPERIMENTAL_AFTER = 15
# Exact recommendations embedded in Kijai's 1.5 conversion headers. Keep these
# paired with the named adapters, rather than borrowing another release's recipe.
SIGMAS = {2: "0.99377, 0.86534, 0", 4: "0.99654, 0.96445, 0.89930, 0.69564, 0"}
BASE = catalog._m("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors", 21.0, "diffusion_models")
SING = catalog.VARIANTS['lipsync_unet']['pruned']
LMS = catalog._m('Alissonerdx/Minimax-H3-ComfyUI', 'loras/minimax_h3_lms_v1.0_r64.safetensors', 1.24, 'loras')
AFTERLIGHT = catalog._m('animemakerai/loras-sept2926', 'MMH3-AfterlightStyle-V1.safetensors', .09846, 'loras')
ADAPTERS = {steps: catalog._m("Kijai/MiniMax-H3_comfy",
    f"loras/pi-H3/minimax_pi_h3_1_5_{steps}step_fl2va_pruned_rank_64_fp16.safetensors", .582, "loras") for steps in (2, 4)}


async def ui(req):
    return web.FileResponse(Path(__file__).resolve().parent / "ui" / "accelerated.js", headers={"Cache-Control": "no-store"})


def selections(query):
    try:
        steps = int(query.get("steps", 4))
        strength = float(query.get("strength", .65))
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="Проверьте количество шагов и силу LoRA.")
    if steps not in ADAPTERS or not math.isfinite(strength) or not 0 <= strength <= 1:
        raise web.HTTPBadRequest(text="Доступны 2 или 4 шага; сила реализма — от 0 до 1.")
    return steps, str(query.get("realism", "0")) == "1", strength


def resources(state, steps, realism, model=None, styles=False):
    choice = state.choice()
    files = {"base": BASE, "adapter": ADAPTERS[steps]}
    if model:
        spec = next((v for v in catalog.VARIANTS['lipsync_unet'].values()
                     if v['file'] == str(model).replace('\\', '/').rsplit('/', 1)[-1]), None)
        files['base'] = SING if model == 'singularity' else BASE if model == 'fl2va' else spec or {**SING, 'file': str(model).replace('\\', '/').rsplit('/', 1)[-1], 'name': model, 'downloadable': False}
    if styles:
        files.update(lms=LMS, afterlight=AFTERLIGHT)
    for role in ("text_encoder", "video_vae", "audio_vae"):
        files[role] = catalog.VARIANTS[role][choice[role]]
    if realism:
        files["realism"] = catalog.VARIANTS["realism_lora"]["v1"]
    return files


async def inspect(state, steps, realism, model=None, styles=False, sampler='custom'):
    specs = resources(state, steps, realism, model, styles)
    classes = {"UNETLoader", "CLIPLoader", "VAELoader", "LoraLoaderModelOnly",
               "MiniMaxH3ImageToVideo", "MiniMaxH3SigmaShift", "RandomNoise", "KSamplerSelect",
               "BasicGuider", "SamplerCustomAdvanced", "VAEDecode", "VAEDecodeAudio",
               "CreateVideo", "SaveVideo", "LoadImage", "ImageScale", SCHEDULER}
    if model and 'fl2va' not in specs['base']['file'].lower():
        classes.discard('MiniMaxH3ImageToVideo')
        classes.add('MiniMaxH3ReferenceToVideo')
    if sampler not in ('custom', 'standard'):
        raise ValueError('Unknown sampler')
    if sampler == 'standard':
        classes -= {'RandomNoise', 'KSamplerSelect', 'BasicGuider', 'SamplerCustomAdvanced', SCHEDULER}
        classes |= {'KSampler', 'ConditioningZeroOut'}
    async def one(cls):
        status, result = await state.comfy_json("GET", "/object_info/" + cls)
        return cls, result.get(cls) if status == 200 and isinstance(result, dict) else None
    try:
        infos = dict(await asyncio.gather(*(one(cls) for cls in classes | {"SolAttnPatch"})))
    except Exception:
        raise web.HTTPServiceUnavailable(text="ComfyUI не отвечает. Запустите его и нажмите «Проверить снова».")
    names, files = {}, []
    labels = {"base": "Основная модель MiniMax H3 FL2VA", "adapter": f"pi-H3 1.5 · {steps} шага",
              "text_encoder": "Текстовый энкодер", "video_vae": "Видео VAE", "audio_vae": "Аудио VAE", "realism": "Реализм людей",
              'lms': 'Детали LMS · сила 0.35', 'afterlight': 'Освещение Afterlight · сила 0.30'}
    if model:
        labels['base'] = 'Основная модель · ' + specs['base']['file'].removesuffix('.safetensors')
    inputs = {"diffusion_models": ("UNETLoader", "unet_name"), "text_encoders": ("CLIPLoader", "clip_name"),
              "vae": ("VAELoader", "vae_name"), "loras": ("LoraLoaderModelOnly", "lora_name")}
    for role, spec in specs.items():
        cls, field = inputs[spec["category"]]
        schema = (((infos.get(cls) or {}).get("input") or {}).get("required") or {}).get(field) or [[]]
        options = schema[0] if isinstance(schema[0], list) else []
        matches = [n for n in options if str(n).replace("\\", "/").rsplit("/", 1)[-1] == spec["file"]]
        found = next((n for n in matches if n == spec["name"]), matches[0] if matches else None)
        if found:
            names[role] = found
        files.append({**spec, "role": role, "title": labels[role], "have": bool(found), 'selected': found,
                      'options': compatible(role, options, spec), 'required': True})
    missing = sorted(cls for cls in classes if not infos.get(cls))
    sol_schema = (((infos.get("SolAttnPatch") or {}).get("input") or {}).get("required") or {})
    sol = {}
    for name, entry in sol_schema.items():
        opts = entry[1] if len(entry) > 1 and isinstance(entry[1], dict) else {}
        if "default" in opts:
            sol[name] = opts["default"]
    if infos.get("SolAttnPatch"):
        sol.update(tau=1.3, start_percent=0.0, end_percent=1.0, min_tokens=4096,
                   int8_qk=False, int8_pv=False, sink_conditioning="exact_kv_and_rows")
    model_options = (((infos.get('UNETLoader') or {}).get('input') or {}).get('required') or {}).get('unet_name', [[]])[0]
    models = [{'id': 'singularity', 'title': 'Singularity V1.3 Pruned INT8 · как в workflow', 'file': SING['file']},
              {'id': 'fl2va', 'title': 'MiniMax H3 FL2VA Pruned INT8', 'file': BASE['file']}]
    for name in model_options:
        base = str(name).replace('\\', '/').rsplit('/', 1)[-1]
        if 'pruned' in base.lower() and any(x in base.lower() for x in ('singularity', 'fl2va')) and base not in (SING['file'], BASE['file']):
            models.append({'id': name, 'title': base.removesuffix('.safetensors'), 'file': base})
    return {"names": names, "files": files, "missing_nodes": missing, 'models': models,
            "ready": not missing and all(f["have"] for f in files), "steps": steps, "realism": realism,
            'nodes': [{'title': 'Встроенные ноды ComfyUI', 'have': not missing, 'missing': missing,
                       'description': 'Загрузка моделей, генерация, обработка звука и сохранение видео. Отдельные пакеты не нужны.'}],
            "sol": sol if infos.get("SolAttnPatch") else None}


def compatible(role, options, spec):
    def fits(n):
        name = str(n).replace('\\', '/').rsplit('/', 1)[-1].lower()
        if role == 'base':
            return 'pruned' in name and any(x in name for x in ('singularity', 'fl2va'))
        if role == 'adapter':
            return name == spec['file'].lower()
        if role in ('lms', 'afterlight', 'realism'):
            return name == spec['file'].lower()  # Keep style and speed adapters in their intended slots.
        if role == 'audio_vae': return 'audio' in name and 'h3' in name
        if role == 'video_vae': return 'video' in name and 'h3' in name
        if role == 'text_encoder': return 'minimax' in name or ('qwen3vl_32b' in name)
        return False
    return [n for n in options if fits(n)]


async def report_for(state, form):
    steps, realism, _ = selections(form)
    model, styles, sampler = recipe(form)
    result = await inspect(state, steps, realism, model, styles, sampler)
    raw = form.get('picks') or {}
    try:
        picks = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(picks, dict): raise ValueError()
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text='Не удалось прочитать выбор файлов. Обновите список компонентов.')
    for f in result['files']:
        picked = picks.get(f'adapter{steps}' if f['role'] == 'adapter' else f['role'])
        if picked and f['role'] != 'base':
            if picked not in f['options']:
                f.update(have=False, selected=None)
                result['names'].pop(f['role'], None)
            else:
                f.update(have=True, selected=picked)
                result['names'][f['role']] = picked
    result['ready'] = not result['missing_nodes'] and all(f['have'] for f in result['files'] if f['required'])
    return result


async def status(state, req):
    steps, realism, _ = selections(req.query)
    if state.rh():
        return web.json_response({"local": False, "ready": False, "files": [], "missing_nodes": []})
    model, styles, sampler = recipe(req.query)
    result = await report_for(state, req.query)
    try:
        models, _ = await state.comfy_dirs('')
        result['models_folder'] = str(models or '')
    except Exception:
        result['models_folder'] = ''
    result.pop("names")
    return web.json_response({"local": True, **result})


async def prepare(state, req):
    body = await req.json()
    steps, realism, _ = selections(body)
    if state.rh():
        raise web.HTTPBadRequest(text="Ускоренная генерация работает через ComfyUI, а не RunningHub.")
    model, styles, sampler = recipe(body)
    report = await report_for(state, body)
    unsupported = report["missing_nodes"]
    if unsupported:
        raise web.HTTPBadRequest(text="Обновите ComfyUI: не найдены встроенные ноды «" + ", ".join(unsupported) + "».")
    if any(not f['have'] and f.get('downloadable') is False for f in report['files']):
        raise web.HTTPBadRequest(text='Выбранная модель больше не найдена. Верните её в папку diffusion_models или выберите другую модель и обновите список.')
    role = body.get('role')
    if role and role not in {f['role'] for f in report['files']}:
        raise web.HTTPBadRequest(text='Этот компонент не используется в выбранном режиме. Обновите список.')
    files = [dict(f, sub=f["category"], folder=catalog.SUB) for f in report["files"] if not f["have"] and (not role or f['role'] == role)]
    if not files:
        return web.json_response({"ok": True, "ready": True})
    return await state.start_prepare("accelerated", body.get("dir"), files)


async def file_action(state, req):
    body = await req.json()
    report = await report_for(state, body)
    entry = next((f for f in report['files'] if f['role'] == body.get('role')), None)
    if not entry:
        raise web.HTTPBadRequest(text='Компонент не найден. Обновите список.')
    action = body.get('action')
    if action == 'page':
        if entry.get('downloadable') is False:
            raise web.HTTPBadRequest(text='Это ваш файл. Для него нет страницы скачивания в каталоге.')
        webbrowser.open(entry['url'])
        return web.json_response({'ok': True})
    models, _ = await state.comfy_dirs(str(body.get('dir') or ''))
    if not models or not models.is_dir():
        return web.json_response({'need_dir': True, 'error': 'Выберите папку ComfyUI, чтобы открыть или добавить модель.'}, status=400)
    folder = models / entry['category'] / catalog.SUB
    if action == 'folder':
        # Prefer a real existing file in one of ComfyUI's registered folders.
        try:
            _, kinds = await state.comfy_json('GET', '/experiment/models')
            for kind in kinds or []:
                if kind.get('name') == entry['category']:
                    for root in kind.get('folders') or []:
                        candidate = Path(root) / str(entry.get('selected') or entry['name']).replace('\\', '/')
                        if candidate.is_file():
                            os.startfile(str(candidate.parent))
                            return web.json_response({'ok': True})
        except (OSError, TypeError, AttributeError):
            pass
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(folder))
        return web.json_response({'ok': True})
    if action == 'import':
        src = Path(str(body.get('path') or ''))
        if not src.is_file() or src.suffix.lower() != '.safetensors':
            raise web.HTTPBadRequest(text='Выберите полностью скачанный файл .safetensors.')
        try:
            with src.open('rb') as stream:
                length = int.from_bytes(stream.read(8), 'little')
                if not 2 <= length <= min(64 * 1024 * 1024, src.stat().st_size - 8):
                    raise ValueError()
                header = json.loads(stream.read(length))
                if not isinstance(header, dict) or not any(isinstance(v, dict) and 'shape' in v for v in header.values()):
                    raise ValueError()
                remaining = src.stat().st_size - length - 8
                for key, tensor in header.items():
                    if key == '__metadata__': continue
                    if not isinstance(tensor, dict): raise ValueError()
                    offsets = tensor.get('data_offsets', [])
                    if len(offsets) != 2 or not 0 <= offsets[0] <= offsets[1] <= remaining:
                        raise ValueError()
        except (OSError, ValueError, TypeError):
            raise web.HTTPBadRequest(text='Файл повреждён или ещё не скачался полностью. Дождитесь окончания загрузки.')
        options = compatible(entry['role'], [src.name], entry)
        if not options:
            raise web.HTTPBadRequest(text='Этот файл не подходит для данной строки. Ожидается: ' + entry['file'])
        dest = folder / src.name
        if dest.exists() and dest.resolve() != src.resolve():
            raise web.HTTPBadRequest(text='Файл с таким именем уже есть в папке моделей. Нажмите «Обновить список».')
        await asyncio.to_thread(extrafiles.put, src, dest)
        return web.json_response({'ok': True, 'pick': catalog.SUB + '/' + src.name,
                                  'message': 'Файл добавлен. Обновляю список; если ComfyUI его не увидит, перезапустите ComfyUI.'})
    raise web.HTTPBadRequest(text='Неизвестное действие.')


def recipe(form):
    model = str(form.get('model') or 'singularity')
    sampler = str(form.get('sampler') or 'custom')
    if sampler not in ('custom', 'standard'):
        raise web.HTTPBadRequest(text='Выберите способ генерации: Kijai или обычный KSampler.')
    if model not in ('singularity', 'fl2va') and ('pruned' not in model.lower() or not any(x in model.lower() for x in ('singularity', 'fl2va'))):
        raise web.HTTPBadRequest(text='Для этих LoRA выберите модель Pruned. Полная Singularity несовместима с их слоями.')
    return model, str(form.get('styles', '1')) == '1', sampler


def graph(names, prompt, width, height, seconds, seed, steps=4, first=None, last=None, realism=False, strength=.65, sol=None,
          reference=False, styles=False, sampler='custom', blogger=False, extra_refs=()):
    if steps not in ADAPTERS:
        raise ValueError("pi-H3 supports 2 or 4 steps")
    if sampler not in ('custom', 'standard'):
        raise ValueError('Unknown sampler')
    if extra_refs and (not reference or not first or len(extra_refs) > 8):
        raise ValueError('Extra references require reference mode and a first image; maximum 9 images')
    if realism and not prompt.lstrip().startswith("r34l1sm"):
        prompt = "r34l1sm, " + prompt
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": names["base"], "weight_dtype": "default"}},
        "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": names["adapter"], "strength_model": 1.0}},
        "3": {"class_type": "MiniMaxH3SigmaShift", "inputs": {"model": ["2", 0], "shift_video": 12.0, "shift_audio": 3.0}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": names["text_encoder"], "type": "minimax", "device": "default"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": names["video_vae"]}},
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": names["audio_vae"]}},
        "7": {"class_type": "MiniMaxH3ImageToVideo", "inputs": {"clip": ["4", 0], "vae": ["5", 0], "prompt": prompt,
                   "width": width, "height": height, "length": wf.frames(seconds)}},
        "8": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "9": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "10": {"class_type": SCHEDULER, "inputs": {"sigmas": SIGMAS[steps]}},
        "11": {"class_type": "BasicGuider", "inputs": {"model": ["3", 0], "conditioning": ["7", 0]}},
        "12": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["8", 0], "guider": ["11", 0],
                   "sampler": ["9", 0], "sigmas": ["10", 0], "latent_image": ["7", 1]}},
        "13": {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["5", 0]}},
        "14": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["12", 0], "vae": ["6", 0]}},
        "15": {"class_type": "CreateVideo", "inputs": {"images": ["13", 0], "audio": ["14", 0], "fps": 24.0,
                    "bit_depth": "auto", "color_space": "sRGB", "codec": "none"}},
        "16": {"class_type": "SaveVideo", "inputs": {"video": ["15", 0], "filename_prefix": "H3Workspace/accelerated", "format": "auto", "format.codec": "auto"}},
    }
    if realism:
        g["17"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["2", 0], "lora_name": names["realism"], "strength_model": strength}}
        g["3"]["inputs"]["model"] = ["17", 0]
    if blogger:
        g['2']['inputs']['strength_model'] = .9 if steps == 2 else 1.0
    if styles:
        g['24'] = {'class_type': 'LoraLoaderModelOnly', 'inputs': {'model': ['1', 0], 'lora_name': names['lms'], 'strength_model': .35}}
        g['2']['inputs']['model'] = ['24', 0]
        upstream = g['3']['inputs']['model']
        g['25'] = {'class_type': 'LoraLoaderModelOnly', 'inputs': {'model': upstream, 'lora_name': names['afterlight'], 'strength_model': .30}}
        g['3']['inputs']['model'] = ['25', 0]
    if sol is not None:
        g["18"] = {"class_type": "SolAttnPatch", "inputs": {**sol, "model": ["3", 0]}}
        g["11"]["inputs"]["model"] = ["18", 0]
    for slot, nid, filename in (("first_frame", 20, first), ("last_frame", 22, last)):
        if filename:
            g[str(nid)] = {"class_type": "LoadImage", "inputs": {"image": filename}}
            g[str(nid + 1)] = {"class_type": "ImageScale", "inputs": {"image": [str(nid), 0], "upscale_method": "lanczos", "width": width, "height": height, "crop": "center"}}
            g["7"]["inputs"][slot] = [str(nid + 1), 0]
    if reference:
        if last:
            raise ValueError('Reference mode uses reference images, not last frames')
        g['7']['class_type'] = 'MiniMaxH3ReferenceToVideo'
        inputs = g['7']['inputs']
        inputs.update(audio_vae=['6', 0], ref_image_size='match')
        if first:
            inputs['ref_images.ref_image_0'] = inputs.pop('first_frame')
        for index, filename in enumerate(extra_refs, 1):
            nid = str(30 + index)
            g[nid] = {'class_type': 'LoadImage', 'inputs': {'image': filename}}
            inputs[f'ref_images.ref_image_{index}'] = [nid, 0]
    if sampler == 'standard':
        model_ref = ['18', 0] if sol is not None else ['3', 0]
        g['26'] = {'class_type': 'ConditioningZeroOut', 'inputs': {'conditioning': ['7', 0]}}
        g['12'] = {'class_type': 'KSampler', 'inputs': {'model': model_ref, 'seed': seed, 'steps': steps, 'cfg': 1.0,
            'sampler_name': 'euler', 'scheduler': 'simple', 'denoise': 1.0,
            'positive': ['7', 0], 'negative': ['26', 0], 'latent_image': ['7', 1]}}
        for nid in ('8', '9', '10', '11'):
            g.pop(nid)
    # H3 needs a 17k+5 frame count. Trim just the excess in video and audio after
    # decoding, without splitting the generation or repeating frames.
    if seconds > EXPERIMENTAL_AFTER and wf.frames(seconds) != round(seconds * wf.FPS):
        g['27'] = {'class_type': 'Video Slice', 'inputs': {'video': ['15', 0],
            'start_time': 0.0, 'duration': round(seconds * wf.FPS) / wf.FPS, 'strict_duration': True}}
        g['16']['inputs']['video'] = ['27', 0]
    stages = {nid: "load" for nid in g}
    if '27' in g:
        stages['27'] = 'save'
    stages.update({"7": "encode", "12": "sample", "13": "decode", "14": "decode", "15": "save", "16": "save"})
    return g, stages, prompt


async def generate(state, req):
    if state.rh():
        raise web.HTTPBadRequest(text="Ускоренная генерация работает только через ComfyUI.")
    form, images, prompt, aspect, quality, seed = await state.read_form(req, ("first", "last", *(f'ref{i}' for i in range(2, 10))))
    steps, realism, strength = selections(form)
    model, styles, sampler = recipe(form)
    try:
        seconds = float(form.get("duration", 5))
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="Проверьте длительность видео.")
    if not math.isfinite(seconds) or not 3 <= seconds <= MAX_SECONDS:
        raise web.HTTPBadRequest(text=f"Выберите длительность от 3 до {MAX_SECONDS} секунд.")
    if images.get("last") and not images.get("first"):
        raise web.HTTPBadRequest(text="Для последнего кадра сначала добавьте первый.")
    report = await report_for(state, form)
    if not report["ready"]:
        raise web.HTTPBadRequest(text="Сначала установите недостающие файлы и компоненты в блоке «Что нужно для работы».")
    width, height = wf.resolution(aspect, quality, form)
    first, last = images.get("first"), images.get("last")
    reference = 'fl2va' not in report['names']['base'].lower()
    extra_refs = [images[f'ref{i}'] for i in range(2, 10) if images.get(f'ref{i}')]
    if extra_refs and (not reference or not first):
        raise web.HTTPBadRequest(text='Несколько референсов доступны с Singularity. Добавьте первое изображение.')
    if reference and (last or form.get('loop') == '1'):
        raise web.HTTPBadRequest(text='Singularity использует изображение как референс. Последний кадр и цикл доступны с моделью FL2VA.')
    if first and form.get("loop") == "1":
        last = first
    sol = report["sol"] if form.get("attention", "dense") == "auto" else None
    g, stages, actual_prompt = graph(report["names"], prompt, width, height, seconds, seed, steps, first, last, realism, strength, sol,
                                    reference=reference, styles=styles, sampler=sampler, blogger=True, extra_refs=extra_refs)
    output_frames = wf.frames(seconds)
    if '27' in g:
        status, info = await state.comfy_json('GET', '/object_info/Video%20Slice')
        if status != 200 or not isinstance(info, dict) or 'Video Slice' not in info:
            raise web.HTTPBadRequest(text='Для роликов дольше 15 секунд обновите ComfyUI: нужна встроенная нода Video Slice.')
        output_frames = round(seconds * wf.FPS)
    sampler_title = 'Kijai' if sampler == 'custom' else 'KSampler'
    meta = {"mode": "accelerated", "sub": f"pi-H3 1.5 · {steps} шага · {sampler_title}" + (" · реализм" if realism else ""),
        "prompt": actual_prompt, "aspect": aspect, "q": quality, "len": output_frames / wf.FPS,
        "res": f"{width}×{height}", "seed": seed, "accelerated": {"steps": steps, "model": report['names']['base'], 'sampler': sampler, 'styles': styles,
        "realism": realism, "strength": strength, 'reference_images': int(bool(first)) + len(extra_refs),
        "attention": "sol" if sol is not None else "dense"}}
    # own build: «Плавность» / «×2 RelayVSR» / «До 4K» in the same task, as on the other video pages
    meta = await state.with_post(form, g, stages, seconds, width, height, seed, meta)
    return await state.queue(g, stages, meta)
