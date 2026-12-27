"""Actual LTX menu and control clicks, with mocked HTTP and no GPU or API charges."""
from pathlib import Path
from urllib.parse import parse_qs,urlparse
import json,base64
from playwright.sync_api import sync_playwright,expect

ui=Path(__file__).parents[1]/"ui"
media_png=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==")
media_failure=False
kitchen_supported=True
node_missing=False
nav_active=[]
nav_results={}
submitted=[];stops=[];checks=[];calls=[];enhances=[];linked=False
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    page=browser.new_page(viewport={"width":1500,"height":1000})
    page.set_default_timeout(10000)
    page.add_init_script("window.showSaveFilePicker=undefined; window.pywebview={api:{pick_folder:async()=> 'D:/Other/models',pick_gguf_file:async()=> 'D:/Downloads/test.gguf'}}")
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    def route(r):
        global linked,node_missing
        url=r.request.url
        if "/fixtures/ltx-library.png" in url:
            if media_failure:r.fulfill(status=404,body="missing")
            else:r.fulfill(body=media_png,content_type="image/png")
        elif url.endswith("/ui/accelerated.js") or url.split("?")[0].endswith("/ui/ltx.js"):
            r.fulfill(body=(ui/url.split("?")[0].rsplit("/",1)[-1]).read_text(encoding="utf8"),content_type="text/javascript")
        elif "/api/ltx/loras/open-folder" in url:
            calls.append(("lora_folder",r.request.post_data_json));r.fulfill(json={"ok":True})
        elif "/api/ltx/loras" in url:
            r.fulfill(json={"files":[{"file":"LTX 2.5/style.safetensors","kind":"ltx"},{"file":"LTX 2.5/motion.safetensors","kind":"ltx"},{"file":"ltx-ic-lora-depth.safetensors","kind":"special"},{"file":"unknown.safetensors","kind":"unknown"},{"file":"flux.safetensors","kind":"other"}],"dirs":["G:/ModelHub/models/loras"],"local":True,"locked":False,"message":""})
        elif "/api/ltx/status?" in url:
            query=parse_qs(urlparse(url).query);checks.append(query)
            profile=query["profile"][0];enhance=query["enhance"][0]=="1"
            files=[dict(role="ltx_dit_"+profile,title="Основная модель",file="test.gguf",category="diffusion_models",name="LTX 2.5/test.gguf",selected="LTX 2.5/test.gguf",path="G:/ModelHub/models/diffusion_models/LTX 2.5/test.gguf",target="",size=1000,page="https://huggingface.co/unsloth/LTX-2.5-GGUF",have=profile!="q2",checked=True,error="",gated=False,optional=False)]
            variant=query.get("variant",["i2v"])[0]
            if variant=="i2v" or (variant=="ingredients" and query.get("ref_method",["ingredients"])[0]=="msr"):files.append({**files[0],"role":"ltx_spatial","title":"Пространственный апскейлер","file":"upscale.safetensors","have":True})
            if variant=="ingredients":
                msr=query.get("ref_method",["ingredients"])[0]=="msr"
                files.append({**files[0],"role":"ltx_msr" if msr else "ltx_ingredients","title":"MSR V2" if msr else "IC-LoRA Ingredients","file":"msr.safetensors" if msr else "ingredients.safetensors","have":True,"gated":not msr})
            if enhance:files.append({**files[0],"role":"ltx_enhancer","title":"Gemma · Prompt Enhancer","file":"gemma.safetensors","have":True,"gated":True})
            own=[dict(file=x["file"],selected=x["file"],path="G:/ModelHub/models/loras/"+x["file"],have=True,error="",strength=x["strength"]) for x in json.loads(query.get("own_loras",["[]"])[0]) if x.get("on")]
            r.fulfill(json={"local":True,"ready":profile!="q2" and not node_missing,"files":files,"own_loras":own,"missing_nodes":["UnetLoaderGGUF"] if node_missing else [],"node_help":[{"key":"gguf","name":"ComfyUI-GGUF","classes":["UnetLoaderGGUF"],"url":"https://github.com/city96/ComfyUI-GGUF","hint":"Нужен для GGUF Q2/Q4.","auto":True}] if node_missing else [],"sage_available":True,"kitchen_available":kitchen_supported,"kitchen_hint":"Доступен: ничего устанавливать не нужно." if kitchen_supported else "Kitchen недоступен. В Настройках проверьте библиотеки INT8.", "message":""})
        elif "/api/ltx/navigation-status" in url:
            calls.append(("nav",r.request.post_data_json));r.fulfill(json={"active":nav_active,"results":nav_results})
        elif "/api/ltx/nodes" in url:
            d=r.request.post_data_json;calls.append(("node",d))
            if d["action"]=="plan":r.fulfill(json={"local":True,"managed":False,"nodes_dir":"G:/ComfyUI/custom_nodes","target":"G:/ComfyUI/custom_nodes/ComfyUI-GGUF","name":"ComfyUI-GGUF"})
            elif d["action"]=="install":
                node_missing=False;r.fulfill(json={"ok":True,"message":"Перезапустите свой ComfyUI и нажмите «Проверить снова»."})
            else:r.fulfill(json={"ok":True})
        elif "/api/models/location" in url:
            d=r.request.post_data_json;calls.append(("location",d));folder=d.get("folder") or "C:/ComfyUI/models"
            r.fulfill(json={"local":True,"folder":folder,"files":[folder+"/diffusion_models/LTX 2.5/test.gguf"],"managed":False,"ok":True})
        elif "/api/models/download" in url:
            calls.append(("download",r.request.post_data_json));r.fulfill(json={"ok":True,"folder":"D:/Other/models"})
        elif "/api/models/local" in url:
            d=r.request.post_data_json;calls.append(("local",d))
            row={"role":"ltx_dit_q2","id":"diffusion_models/ltx_dit_q2/test.gguf","name":"test.gguf","title":"GGUF Q2","category":"diffusion_models","size":1000,"folder":"D:/Other/models/diffusion_models","target":"D:/Other/models/diffusion_models/Workspace/test.gguf","url":"https://huggingface.co/unsloth/LTX-2.5-GGUF","bundle":False}
            if linked:row.update(relative="Workspace/test.gguf",path=row["target"])
            if d["action"]=="list":r.fulfill(json={"rows":[row],"warning":"","locked":False})
            elif d["action"]=="check":r.fulfill(json={"ok":True})
            elif d["action"]=="link":linked=True;r.fulfill(json={"path":row["target"],"relative":"Workspace/test.gguf"})
            else:r.fulfill(json={})
        elif "/api/ltx/enhance" in url:
            d=r.request.post_data_json;enhances.append(d)
            out=("Reference sheet: Panel 1 (left) shows A red product. Panel 2 (right) shows Wooden tabletop.\nGenerated video: The object from Panel 1 rolls across the surface from Panel 2." if d.get("variant")=="ingredients" else "Improved by "+d["source"]+": a steady forward tracking shot.")
            r.fulfill(body='data: '+json.dumps({"type":"delta","text":out})+'\n\ndata: {"type":"done"}\n\n',content_type="text/event-stream")
        elif "/api/agent/status" in url:r.fulfill(json={"title":"Selected local Gemma","installed":True,"vision":True,"speech_ready":True})
        elif "/api/speech/transcribe" in url:r.fulfill(json={"text":"Надиктованный текст"})
        elif "/api/generate/ltx" in url:
            submitted.append((r.request.post_data_buffer or b"").decode("utf8","replace"));r.fulfill(json={"prompt_id":"ltx-job" if len(submitted)==1 else "ltx-job-"+str(len(submitted)),"seed":123})
        elif "/api/interrupt" in url:
            stops.append(r.request.post_data_json);r.fulfill(json={"ok":True})
        elif "/api/library" in url:r.fulfill(json=[])
        elif "/api/status" in url:r.fulfill(json={"online":True,"engine":"external","models":[],"modes":["video"],"setup_done":True,"configured":True})
        elif "/api/llmapi" in url:r.fulfill(json={"on":False,"current":"p1","profiles":[{"id":"p1","name":"Test API","model":"test-strong","svc":"other","url":"https://example.invalid/v1","has_key":True}],"services":{}})
        elif "/api/refmodes" in url and url.endswith("/api/refmodes"):
            r.fulfill(json=[{"id":"refcard1","name":"Sample product","type":"object","what":"Product","features":"Blue","images":[{"file":"product1.png","url":"/fixtures/ltx-card.png","on":True},{"file":"product2.png","url":"/fixtures/ltx-card.png","on":True}]}])
        elif "/fixtures/ltx-card.png" in url:
            import io
            from PIL import Image
            stream=io.BytesIO();Image.new("RGB",(64,64),"red").save(stream,"PNG");r.fulfill(body=stream.getvalue(),content_type="image/png")
        elif any(x in url for x in ["/api/results/projects","/api/reflab/runs","/api/long/project?list"]):r.fulfill(json=[])
        elif "/api/reflab/presets" in url:r.fulfill(json={"types":{},"presets":{"character":{},"object":{},"location":{}},"mine":[]})
        elif "/api/" in url:r.fulfill(json={})
        elif "/ui/" in url:r.fulfill(status=404,body="")
        else:r.fulfill(body=(ui/"index.html").read_text(encoding="utf8"),content_type="text/html")
    page.route("**/*",route);page.goto("http://localhost:8888/",wait_until="domcontentloaded");page.wait_for_timeout(2000)
    page.locator('#modeBar [data-dd="vid"]').hover()
    page.locator('#ddMenu [data-go="ltx"]').click()
    root=page.locator("#view-ltx")
    expect(root).to_be_visible()
    expect(root.locator(".ltx-home-modes")).to_be_visible()
    expect(root.locator(".ltx-home-modes")).to_contain_text("MSR V2")
    expect(root.locator(".ltx-home-modes")).to_contain_text("Первый и последний кадр")
    expect(root.locator("#ltxPrompt")).to_be_hidden()
    if __import__("os").environ.get("LTX_HOME_SCREENSHOT"):
        page.wait_for_timeout(650);page.screenshot(path=__import__("os").environ["LTX_HOME_SCREENSHOT"])
    root.locator(".studio-home-new").click()
    page.get_by_role("textbox",name="Название проекта").fill("LTX project A")
    page.get_by_role("button",name="Создать проект",exact=True).click()
    expect(root.locator("#ltxPrompt")).to_be_visible()
    expect(root.locator(".studio-project-name")).to_contain_text("LTX project A")
    node_missing=True
    root.locator("#ltxModelCard").evaluate("(e)=>e.open=true")
    root.locator("#ltxFiles").evaluate("(e)=>e.open=true")
    root.locator('#ltxCheck').click()
    expect(root.locator('#ltxModelStatus')).to_contain_text("Не хватает компонентов")
    expect(root.locator('#ltxNodeActions')).to_contain_text("ComfyUI-GGUF")
    root.locator('[data-ltx-node="gguf"][data-action="install"]').click()
    expect(page.get_by_text("Установка нод LTX",exact=True)).to_be_visible()
    assert not any(t=="node" and d["action"]=="install" for t,d in calls)
    page.get_by_role("button",name="Установить",exact=True).click()
    expect(root.locator('#ltxNodeInstallStatus')).to_contain_text("Перезапустите свой ComfyUI")
    assert any(t=="node" and d["action"]=="install" and d["confirmed"] and d["confirmed_dir"]=="G:/ComfyUI/custom_nodes" for t,d in calls)
    expect(root.locator('#ltxNodeActions')).to_be_empty()
    expect(root.locator('#ltxModelStatus')).to_contain_text('Готово')
    root.locator('#ltxModelCard').evaluate('(e)=>e.open=false')
    # The visible slot label contains "с компьютера" but must still show both choices.
    page.evaluate("""() => {LIB.push(normItem({id:'ltx-lib',kind:'image',url:'/fixtures/ltx-library.png',ext:'png',label:'Library LTX image'}));}""")
    slot=root.locator("#ltxFirst");modal=page.locator("#picSrc")
    slot.locator(".ph").click()
    expect(modal).to_be_visible()
    expect(modal.locator('[data-s="lib"]')).to_be_visible()
    expect(modal.locator('[data-s="pc"]')).to_be_visible()
    modal.locator('[data-s="lib"]').click()
    modal.get_by_role("button",name="Добавить · Library LTX image",exact=True).click()
    expect(modal).to_be_hidden()
    expect(slot).to_have_class("drop filled")
    # Plain pasted prompt must receive an actual inline chip, not a separate image row.
    expect(root.locator("#ltxRefTag")).to_have_count(0)
    ta=root.locator("#ltxPrompt")
    ta.fill("Starting from the exact opening frame, a steady camera moves right.")
    ta.press("Tab")
    expect(ta).to_have_value("Starting from the exact opening frame @image1, a steady camera moves right.")
    tag=root.locator("#ltxPrompt").locator("..").locator(".rp-chip")
    expect(tag).to_be_visible()
    expect(tag.locator("img")).to_have_attribute("src",__import__("re").compile("^blob:"))
    box=tag.bounding_box();page.mouse.move(box["x"]+box["width"]/2,box["y"]+box["height"]/2)
    expect(page.locator(".rp-big img")).to_be_visible()
    page.mouse.move(10,10)
    # Migrate a saved leading anchor; do not duplicate a manually placed mention.
    ta.fill("@image1\nStarting from the exact opening frame, a steady camera moves right.")
    ta.press("Tab")
    expect(ta).to_have_value("Starting from the exact opening frame @image1, a steady camera moves right.")
    ta.fill("Начинаем с первого кадра, камера движется вправо.")
    ta.press("Tab")
    expect(ta).to_have_value("Начинаем с первого кадра @image1, камера движется вправо.")
    ta.fill("The boat in @image1 moves away.")
    ta.press("Tab")
    expect(ta).to_have_value("The boat in @image1 moves away.")
    # Exact style reported by the user: no explicit "first frame" phrase.
    raw="Photorealistic wildlife documentary footage of an Arctic fox standing on a snowy tundra slope. The fox remains calm and alert."
    ta.fill(raw);ta.press("Tab")
    expected=raw.replace("Arctic fox standing","Arctic fox (@image1) standing")
    expect(ta).to_have_value(expected)
    expect(tag).to_be_visible()
    ta.fill("@image1\n"+raw);ta.press("Tab")
    expect(ta).to_have_value(expected)
    ta.fill("The boat in @image1 moves away.");ta.press("Tab")

    library_name=slot.evaluate("(el)=>el._file.name")
    assert library_name.endswith(".png") and slot.evaluate("(el)=>el._file.size")==len(media_png)
    # Library failure after a new click must preserve existing reference.
    slot.click();modal.locator('[data-s="lib"]').click()
    media_failure=True
    modal.get_by_role("button",name="Добавить · Library LTX image",exact=True).click()
    expect(modal.locator('[role=status]')).to_contain_text("Не удалось")
    expect(slot).to_have_class("drop filled")
    assert slot.evaluate("(el)=>el._file.name")==library_name
    modal.locator('[data-x]').click()
    media_failure=False
    # Selecting "С компьютера" calls the native file chooser once and updates the same slot.
    slot.click()
    with page.expect_file_chooser() as chooser:modal.locator('[data-s="pc"]').click()
    chooser.value.set_files({"name":"local-test.png","mimeType":"image/png","buffer":media_png})
    expect(modal).to_be_hidden()
    assert slot.evaluate("(el)=>el._file.name")=="local-test.png"
    slot.locator(".x").click()
    expect(slot).not_to_have_class("drop filled")
    expect(root.locator("#ltxRefTag")).to_have_count(0)
    expect(root.locator("#ltxPrompt").locator("..").locator(".rp-none")).to_be_visible()

    # Reuse the real shared dictation and clear controls; fake only hardware and recognition.
    voice=root.locator("#ltxPromptVoice .mic-ta")
    expect(voice).to_be_visible()
    root.locator("#ltxPrompt").fill("Исходная идея")
    page.evaluate("""() => {
        window.__voiceOriginal={ctx:window.AudioContext,rec:window.MediaRecorder,get:navigator.mediaDevices.getUserMedia,wav:window.wavSlice};
        navigator.mediaDevices.getUserMedia=async()=>({getTracks:()=>[{stop(){}}]});
        window.MediaRecorder=class {start(){} stop(){this.ondataavailable({data:new Blob(['test fixture'])});this.onstop()}};
        window.AudioContext=class {async decodeAudioData(){return {duration:1}}};
        window.wavSlice=()=>new Blob(['test fixture']);
    }""")
    voice.click();expect(voice).to_contain_text("Идёт запись")
    voice.click();expect(root.locator("#ltxPrompt")).to_have_value("Исходная идея Надиктованный текст")
    expect(voice).to_contain_text("Голосом")
    page.evaluate("""() => {window.AudioContext=__voiceOriginal.ctx;window.MediaRecorder=__voiceOriginal.rec;navigator.mediaDevices.getUserMedia=__voiceOriginal.get;window.wavSlice=__voiceOriginal.wav;}""")
    clear=root.locator("#ltxPrompt").locator("..").locator(".ta-x")
    expect(clear).to_be_visible()
    clear.click();expect(root.locator("#ltxPrompt")).to_have_value("")
    expect(clear).to_be_hidden()

    expect(root.locator("#ltxModelStatus")).to_contain_text("Готово")
    card=root.locator("#ltxModelCard")
    expect(card).to_be_visible()
    assert root.locator(".col > .card").first.get_attribute("id")=="ltxModelCard"
    expect(card.locator("summary").first).to_contain_text("Подготовка к работе")
    expect(root.locator("#ltxModelSummary")).to_be_visible()
    expect(root.locator("#ltxProfile").locator("..").locator(".studio-dd-btn")).to_be_hidden()
    vae=root.locator("#ltxAttention #ltxVae")
    expect(vae.locator("..").locator(".studio-dd-btn")).to_be_visible()
    assert card.locator("#ltxVae").count()==0
    vae.locator("..").locator(".studio-dd-btn").click()
    vae.locator("..").locator(".studio-dd-option").filter(has_text="Conv VAE").click()
    expect(vae).to_have_value("conv")
    page.wait_for_function("document.querySelector('#ltxVaeHint').textContent.includes('Conv VAE')")
    vae.locator("..").locator(".studio-dd-btn").click()
    vae.locator("..").locator(".studio-dd-option").filter(has_text="Автоматически").click()
    expect(vae).to_have_value("auto")
    card.locator("summary").first.click()
    expect(root.locator("#ltxProfile").locator("..").locator(".studio-dd-btn")).to_be_visible()
    card.locator("summary").first.click()
    expect(root.locator("#ltxModelSummary")).to_be_visible()
    expect(root.locator("#ltxProfile").locator("..").locator(".studio-dd-btn")).to_be_hidden()
    card.locator("summary").first.click()
    expect(root.locator("#ltxProfile").locator("..").locator(".studio-dd-btn")).to_be_visible()
    expect(root.locator("#ltxFileRows a").first).to_have_attribute("href","https://huggingface.co/unsloth/LTX-2.5-GGUF")
    expect(root.locator("#ltxAspectChips button")).to_have_count(8)
    expect(root.locator("#ltxSizeChips button")).to_have_count(8)
    for aspect in ("16:9","9:16","1:1","4:3","3:4","3:2","2:3","21:9"):
        chip=root.locator('[data-ltx-aspect="'+aspect+'"]')
        chip.click();expect(chip).to_have_attribute("aria-pressed","true")
        expect(root.locator("#ltxAspect")).to_have_value(aspect)
        for btn in root.locator("#ltxSizeChips button").all():
            btn.click()
            size=btn.locator("span").inner_text()
            assert size.replace("×"," × ") in root.locator("#ltxActual").inner_text()
            assert all(int(v)%64==0 for v in size.split("×"))
    root.locator('[data-ltx-aspect="16:9"]').click()
    root.locator('[data-ltx-mp="0.9"]').click()
    dur=root.locator("#ltxDuration");dur.focus();dur.press("Home")
    expect(root.locator("#ltxDurationValue")).to_contain_text("1 с")
    dur.press("End");expect(root.locator("#ltxDurationValue")).to_contain_text("15 с")
    for _ in range(10):dur.press("ArrowLeft")
    expect(root.locator("#ltxDurationValue")).to_contain_text("5 с")
    # Attention modes are mutually exclusive and selected backend is transmitted; default is unchanged.
    expect(root.locator("#ltxAttention")).to_be_visible()
    expect(root.locator("#ltxSage")).to_be_visible()
    expect(root.locator("#ltxKitchen")).to_be_visible()
    expect(root.locator("#ltxAttention")).to_contain_text("Снижает расход видеопамяти")
    expect(root.locator("#ltxAttention")).to_contain_text("Ускоряет вычисления генерации")
    expect(root.locator("#ltxKitchen")).to_be_enabled()
    kitchen_supported=False
    if card.get_attribute("open") is None:card.locator("summary").first.click()
    if root.locator("#ltxFiles").get_attribute("open") is None:root.locator("#ltxFiles summary").click()
    root.locator("#ltxCheck").click()
    expect(root.locator("#ltxKitchenNotice")).to_contain_text("Kitchen недоступен")
    root.locator("#ltxKitchen").click()
    expect(root.locator("#ltxKitchen")).not_to_be_checked()
    expect(root.locator("#ltxKitchenHelp")).to_be_visible()
    kitchen_supported=True
    root.locator("#ltxCheck").click()
    expect(root.locator("#ltxKitchenNotice")).to_contain_text("Доступен")
    root.locator("#ltxKitchen").check()
    expect(root.locator("#ltxSage")).not_to_be_checked()
    expect(root.locator("#ltxKitchen")).to_be_checked()
    root.locator("#ltxSage").check()
    expect(root.locator("#ltxKitchen")).not_to_be_checked()
    root.locator("#ltxSage").uncheck()
    expect(root.locator("#ltxDfr")).to_have_count(0)
    expect(root.locator("#ltxTemporal")).to_have_count(0)
    root.locator("#ltxOwnLoras summary").click()
    root.locator("#ltxLoraAdd").click()
    expect(root.locator("#ltxLoraFile option")).to_have_count(2)
    root.locator("#ltxLoraAll").check();expect(root.locator("#ltxLoraFile option")).to_have_count(3)
    root.locator("#ltxLoraAll").uncheck()
    root.locator("#ltxLoraFile").locator("..").locator(".studio-dd-btn").click()
    root.locator("#ltxLoraFile").locator("..").locator(".studio-dd-option").filter(has_text="style.safetensors").click()
    root.locator("#ltxLoraChoose").click()
    page.locator(".workspace-question[open]").get_by_role("button",name="Подключить",exact=True).click()
    lr=root.locator("#ltxLoraItems article")
    expect(lr).to_contain_text("style.safetensors")
    expect(lr).to_contain_text("Доступна в ComfyUI")
    lr.locator("[data-lora-strength]").fill("0.65");lr.locator("[data-lora-strength]").press("Tab")
    expect(lr.locator("[data-lora-slider]")).to_have_value("0.65")
    lr.locator("[data-lora-on]").uncheck();expect(root.locator("#ltxLoraCount")).to_contain_text("0 включено")
    lr.locator("[data-lora-on]").check();expect(root.locator("#ltxLoraCount")).to_contain_text("1 включено")


    # Screenshot compact model header and parameters with user's interface scale.
    if __import__("os").environ.get("LTX_UI_SCREENSHOT"):
        page.evaluate("document.documentElement.style.zoom='0.85'")
        card.locator("summary").first.click()
        card.scroll_into_view_if_needed()
        page.screenshot(path=str(Path(__import__("os").environ["LTX_UI_SCREENSHOT"]).with_name("ltx-video-style-header.png")))
        root.locator("#ltxAspectChips").scroll_into_view_if_needed()
        page.screenshot(path=str(Path(__import__("os").environ["LTX_UI_SCREENSHOT"]).with_name("ltx-video-style-parameters.png")))
        card.locator("summary").first.click()
        page.evaluate("document.documentElement.style.zoom='1'")


    root.locator("#ltxSound").uncheck()
    root.locator("#ltxPrompt").fill("Named project draft")
    # Explicit LTX choice from the video menu must reopen the three-mode welcome screen
    # even when a project is currently in the editor; reopening it must keep the draft.
    page.evaluate("goTo('library')")
    page.locator('#modeBar [data-dd="vid"]').hover()
    page.locator('#ddMenu [data-go="ltx"]').click()
    expect(root.locator(".ltx-home-modes")).to_be_visible()
    expect(root.locator(".ltx-home-mode")).to_have_count(3)
    expect(root.locator("#ltxPrompt")).to_be_hidden()
    root.locator(".organizer-card").filter(has_text="LTX project A").locator(".organizer-open").click()
    expect(root.locator("#ltxPrompt")).to_have_value("Named project draft")
    expect(root.locator("#ltxSound")).not_to_be_checked()
    # Re-selecting LTX while still on its editor also returns to the welcome.
    page.locator('#modeBar [data-dd="vid"]').hover()
    page.locator('#ddMenu [data-go="ltx"]').click()
    expect(root.locator(".ltx-home-modes")).to_be_visible()
    root.locator(".organizer-card").filter(has_text="LTX project A").locator(".organizer-open").click()
    expect(root.locator("#ltxPrompt")).to_have_value("Named project draft")
    root.locator(".studio-projects-back").click()
    expect(root.locator(".organizer-card")).to_have_count(1)
    root.locator(".studio-home-quick").click()
    page.locator("#confirm #cfOk").click()
    expect(root.locator("#ltxPrompt")).to_be_visible()
    expect(root.locator("#ltxPrompt")).to_have_value("")
    expect(root.locator("#ltxSound")).to_be_checked()
    root.locator("#ltxPrompt").fill("Unnamed draft retained")
    page.locator('#modeBar [data-dd="vid"]').hover()
    page.locator('#ddMenu [data-go="ltx"]').click()
    expect(root.locator(".ltx-home-modes")).to_be_visible()
    root.locator(".studio-home-continue").click()
    expect(root.locator("#ltxPrompt")).to_have_value("Unnamed draft retained")
    root.locator(".studio-projects-back").click()
    root.locator(".organizer-card").filter(has_text="LTX project A").locator(".organizer-open").click()
    expect(root.locator("#ltxPrompt")).to_have_value("Named project draft")
    expect(root.locator("#ltxSound")).not_to_be_checked()
    expect(root.locator("#ltxLoraCount")).to_contain_text("1 включено")
    expect(root.locator("#ltxLoraItems article")).to_contain_text("style.safetensors")
    expect(root.locator(".studio-project-name")).to_contain_text("LTX project A")
    expect(root.locator("#ltxModelStatus")).to_contain_text("Готово")
    root.locator("#ltxSaveProject").click()
    with page.expect_download() as downloaded:
        page.get_by_role("button",name="Скачать проект",exact=True).click()
    artifact=downloaded.value
    import zipfile
    with zipfile.ZipFile(artifact.path()) as z:
        meta=json.loads(z.read("project.json"))
        assert meta["app"]=="h3ltx" and meta["settings"]["sound"]=="0" and meta["prompt"]=="Named project draft"
        assert json.loads(meta["settings"]["own_loras"])[0]["strength"]==0.65
    project_bytes=artifact.path().read_bytes()
    root.locator("#ltxLoadProject").set_input_files({"name":"LTX imported.h3ltx","mimeType":"application/zip","buffer":project_bytes})
    page.locator("#confirm #cfOk").click()
    expect(root.locator(".studio-project-name")).to_contain_text("LTX imported")
    expect(root.locator("#ltxPrompt")).to_have_value("Named project draft")
    expect(root.locator("#ltxSound")).not_to_be_checked()
    root.locator("#ltxPrompt").fill("A realistic cinematic scene")
    root.locator('[data-ltx-seed="1"]').click()
    root.locator("#ltxSeed").fill("123")
    root.locator("#ltxEnhance").check()
    expect(root.locator("#ltxFileRows")).to_contain_text("Gemma")
    root.locator("#ltxProfile").locator("..").locator(".studio-dd-btn").click()
    root.locator("#ltxProfile").locator("..").locator(".studio-dd-option").filter(has_text="GGUF Q2").click()
    expect(root.locator("#ltxModelStatus")).to_contain_text("готовы")
    expect(root.locator("#ltxDownloadAll")).to_be_visible()
    root.locator('#ltxFileRows [data-ltx-folder="ltx_dit_q2"]').click()
    page.wait_for_timeout(200);assert ("location",{"role":"ltx_dit_q2","open":True}) in calls
    root.locator("#ltxDownloadAll").click()
    expect(page.get_by_text("Куда сохранить модели?")).to_be_visible()
    page.locator(".modal [data-n]").click()
    assert not any(x[0]=="download" for x in calls)
    root.locator("#ltxDownloadAll").click()
    page.locator(".modal [data-change]").click()
    expect(page.get_by_text("D:/Other/models",exact=True)).to_be_visible()
    page.locator(".modal [data-y]").click()
    page.wait_for_timeout(300)
    assert ("download",{"roles":["ltx_dit_q2"],"folder":"D:/Other/models","confirmed_folder":"D:/Other/models"}) in calls
    root.locator('#ltxFileRows [data-model-role="ltx_dit_q2"]').click()
    lm=page.locator("#localModels")
    expect(lm).to_be_visible()
    lm.get_by_role("button",name="Выбрать файл",exact=True).click()
    expect(lm.get_by_text("Найдено · D:/Downloads/test.gguf")).to_be_visible()
    lm.get_by_role("button",name="Подключить",exact=True).click()
    expect(lm.get_by_text("ComfyUI · D:/Other/models/diffusion_models/Workspace/test.gguf",exact=True)).to_be_visible()
    lm.locator("[data-close]").click()
    assert any(t=="local" and d.get("action")=="link" and d.get("path")=="D:/Downloads/test.gguf" for t,d in calls)

    root.locator("#ltxProfile").locator("..").locator(".studio-dd-btn").click()
    root.locator("#ltxProfile").locator("..").locator(".studio-dd-option").filter(has_text="GGUF Q4").click()
    expect(root.locator("#ltxModelStatus")).to_contain_text("Готово")
    slider=root.locator("#ltxPreview .lip-scale input")
    frame=root.locator("#ltxPreview .frame")
    before_res=root.locator("#ltxPreview .s-res").inner_text()
    slider.focus();slider.press("Home");page.wait_for_timeout(200);small=frame.bounding_box()["height"]
    slider.press("End");page.wait_for_timeout(200);large=frame.bounding_box()["height"]
    assert large>small+10,(small,large)
    assert root.locator("#ltxPreview .s-res").inner_text()==before_res
    page.evaluate("document.documentElement.style.zoom='0.85'")
    root.locator('[data-ltx-aspect="9:16"]').click()
    portrait_res=root.locator("#ltxPreview .s-res").inner_text()
    slider.focus();slider.press("Home");page.wait_for_timeout(200);psmall=frame.bounding_box()["height"]
    slider.press("End");page.wait_for_timeout(200);plarge=frame.bounding_box()["height"]
    assert plarge>psmall+20,(psmall,plarge)
    assert root.locator("#ltxPreview .s-res").inner_text()==portrait_res
    # Synthetic still only: the mocked agent receives a JPEG preview, never a real provider.
    import io
    from PIL import Image
    png=io.BytesIO();Image.new("RGB",(64,64),"blue").save(png,"PNG")
    root.locator("#ltxFirst input").set_input_files({"name":"test.png","mimeType":"image/png","buffer":png.getvalue()})
    expect(root.locator("#ltxFirst")).to_have_class("drop filled")
    expect(root.locator("#ltxPrompt")).to_have_value("A realistic cinematic scene (@image1)")
    expect(root.locator("#ltxPrompt").locator("..").locator(".rp-chip img")).to_be_visible()

    root.locator("#ltxEnhanceSource").locator("..").locator(".studio-dd-btn").click()
    root.locator("#ltxEnhanceSource").locator("..").locator(".studio-dd-option").filter(has_text="Локальная LLM").click()
    expect(root.locator("#ltxEnhanceSourceInfo")).to_contain_text("Selected local Gemma")
    page.evaluate("""() => {
      const real=window.fetch;
      window.fetch=(url,options)=>{
        if(typeof url!=='string'||!url.includes('/api/ltx/enhance'))return real(url,options);
        return new Promise((resolve,reject)=>{
          const signal=options?.signal;
          const timer=setTimeout(()=>real(url,options).then(resolve,reject),1200);
          const cancel=()=>{clearTimeout(timer);reject(new DOMException('Stopped','AbortError'))};
          if(signal?.aborted)cancel();else signal?.addEventListener('abort',cancel,{once:true});
        });
      };
    }""")
    root.locator("#ltxEnhanceNow").click()
    progress=root.locator("#ltxEnhanceProgress")
    expect(progress).to_be_visible()
    assert progress.locator("progress").get_attribute("value") is None
    root.locator("#ltxEnhanceStop").click()
    expect(progress).to_be_hidden()
    expect(root.locator("#ltxEnhanceStatus")).to_contain_text("остановлена")
    assert len(enhances)==0
    root.locator("#ltxEnhanceNow").click()
    expect(progress).to_be_visible()
    expect(root.locator("#ltxPreparedPrompt")).to_have_value("Improved by local: a steady forward tracking shot (@image1).")
    expect(progress).to_be_hidden()

    assert len(enhances)==1 and enhances[0]["source"]=="local" and enhances[0]["image"].startswith("data:image/jpeg;base64,")
    root.locator("#ltxEnhanceSource").locator("..").locator(".studio-dd-btn").click()
    root.locator("#ltxEnhanceSource").locator("..").locator(".studio-dd-option").filter(has_text="Через API").click()
    expect(root.locator("#ltxEnhanceSourceInfo")).to_contain_text("test-strong")
    root.locator("#ltxEnhanceNow").click()
    expect(page.locator(".workspace-question[open]")).to_contain_text("JPEG-превью")
    page.locator(".workspace-question[open]").get_by_role("button",name="Отмена",exact=True).click()
    assert len(enhances)==1
    root.locator("#ltxEnhanceNow").click()
    page.locator(".workspace-question[open]").get_by_role("button",name="Улучшить промпт",exact=True).click()
    expect(root.locator("#ltxPreparedPrompt")).to_have_value("Improved by api: a steady forward tracking shot (@image1).")
    expect(root.locator("#ltxPreparedPrompt").locator("..").locator(".rp-chip img")).to_be_visible()
    assert len(enhances)==2 and enhances[1]["api_profile"]=="p1" and enhances[1]["confirmed_api"] and enhances[1]["image"].startswith("data:image/jpeg;base64,")
    root.locator('[data-ltx-mp="1.5"]').click()
    expect(root.locator("#ltxPreparedState")).to_contain_text("готов")
    # Changing renderer parameters never invalidates or repeats the completed API prompt.
    d=root.locator("#ltxDuration");d.focus();d.press("ArrowRight");d.press("ArrowRight")
    expect(root.locator("#ltxDurationValue")).to_contain_text("7 с")
    root.locator("#ltxFps").locator("..").locator(".studio-dd-btn").click()
    root.locator("#ltxFps").locator("..").locator(".studio-dd-option").filter(has_text="25").click()
    root.locator("#ltxSound").check()
    root.locator('[data-ltx-aspect="16:9"]').click()
    expect(root.locator("#ltxPreparedState")).to_contain_text("готов")
    assert len(enhances)==2
    # Saving and importing a legacy prepared key must not force another API request.
    root.locator("#ltxSaveProject").click()
    with page.expect_download() as legacy_dl:
        page.get_by_role("button",name="Скачать проект",exact=True).click()
    with zipfile.ZipFile(legacy_dl.value.path()) as archive:
        old_data={n:archive.read(n) for n in archive.namelist()}
    meta=json.loads(old_data["project.json"])
    # Simulate the previous key stored when the clip was 5 seconds, with sound disabled.
    meta["preparedKey"]=json.dumps(["api",True,meta["prompt"].replace(" (@image1)","").removeprefix("@image1\n"),["test.png",len(png.getvalue())],5,False],separators=(",",":"))
    old_data["project.json"]=json.dumps(meta).encode()
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w") as archive:
        for n,contents in old_data.items():archive.writestr(n,contents)
    root.locator("#ltxLoadProject").set_input_files({"name":"Legacy enhancer.h3ltx","mimeType":"application/zip","buffer":buf.getvalue()})
    page.locator("#confirm #cfOk").click()
    expect(root.locator(".studio-project-name")).to_contain_text("Legacy enhancer")
    expect(root.locator("#ltxPreparedState")).to_contain_text("готов")
    expect(root.locator("#ltxPreparedPrompt")).to_have_value("Improved by api: a steady forward tracking shot (@image1).")
    assert len(enhances)==2
    # Actual source change is flagged but the user may explicitly keep their prepared text.
    root.locator("#ltxPrompt").fill("A realistic cinematic scene, new idea")
    expect(root.locator("#ltxPreparedState")).to_contain_text("исходник изменился")
    root.locator(".preview .go").click()
    expect(root.locator(".preview .status")).to_contain_text("Исходный текст или кадр изменился")
    assert not submitted
    root.locator("#ltxPreparedBox").evaluate("(e)=>e.open=true")
    root.locator("#ltxUsePrepared").click()
    expect(root.locator("#ltxPreparedState")).to_contain_text("готов")
    expect(root.locator(".preview .status")).to_have_text("")
    assert len(enhances)==2

    expect(root.locator("#ltxPreparedState")).to_contain_text("готов")
    expect(root.locator("#ltxModelStatus")).to_contain_text("Готово")
    root.locator(".preview .go").click()
    expect(root.locator(".preview .stop")).to_be_visible()
    assert submitted and 'name="seed"' in submitted[0] and "123" in submitted[0]
    assert 'name="enhance"' in submitted[0] and "Improved by api:" in submitted[0] and len(enhances)==2
    assert 'name="sound"' in submitted[0] and 'name="studio_project_id"' in submitted[0]
    # Replay backend timing events at the real LTX preview and the common queue.
    page.evaluate("""() => {const m={type:'stage',prompt_id:'ltx-job',stage:'sample',step:2,max:8,timing:{elapsed:90,prepare:5,queue:20,execution:65,running:true,phase_elapsed:30,eta:240,stage_eta:40,after_queue:null,samples:3}};qHandle(m);promptHandlers.get(m.prompt_id)?.(m)}""")
    expect(root.locator(".pbox-badges")).to_contain_text("Прошло всего 1:3")
    expect(root.locator(".pbox-badges")).to_contain_text("Очередь 0:20")
    expect(root.locator(".pbox-badges")).to_contain_text("До готового файла")
    expect(root.locator(".pbox-badges")).to_contain_text("всего ≈")
    page.evaluate("goTo('queue')")
    expect(page.locator("#qList")).to_contain_text("Прошло всего")
    expect(page.locator("#qList")).to_contain_text("До готового файла")
    page.evaluate("goTo('ltx')")
    root.locator(".preview .stop").click()
    page.wait_for_timeout(300)
    assert stops and stops[0]["prompt_id"]=="ltx-job"
    assert "name="+chr(34)+"own_loras"+chr(34) in submitted[0]
    assert "name="+chr(34)+"dfr"+chr(34) not in submitted[0] and "name="+chr(34)+"temporal"+chr(34) not in submitted[0]
    page.evaluate("""() => {const m={type:"interrupted",prompt_id:"ltx-job"};qHandle(m);promptHandlers.get(m.prompt_id)?.(m)}""")
    # First & Last Frame is a separate mode, reusing controls and preserving the I2V draft.
    page.locator('#modeBar [data-dd="vid"]').hover()
    page.locator('#ddMenu [data-go="ltx"]').click()
    expect(root.locator(".ltx-home-modes")).to_be_visible()
    root.locator('[data-ltx-variant="flf"]').click()
    expect(root.locator('[data-ltx-variant="flf"]')).to_have_attribute("aria-pressed","true")
    root.locator(".studio-home-quick").click()
    expect(root.locator("#ltxPrompt")).to_be_visible()
    expect(root.locator("#ltxLast")).to_be_visible()
    expect(root.locator("#ltxAttention #ltxVae").locator("..").locator(".studio-dd-btn")).to_be_visible()
    expect(root.locator("#ltxMode")).to_contain_text("Первый и последний кадр")
    expect(root.locator("#ltxAttention")).to_be_visible()
    expect(root.locator("#ltxSage")).to_be_visible()
    expect(root.locator("#ltxKitchen")).to_be_visible()
    root.locator("#ltxSage").check()
    root.locator("#ltxKitchen").check()
    expect(root.locator("#ltxSage")).not_to_be_checked()
    expect(root.locator("#ltxKitchen")).to_be_checked()
    root.locator("#ltxSage").check()
    expect(root.locator("#ltxKitchen")).not_to_be_checked()
    root.locator("#ltxSage").uncheck()
    expect(root.locator("#ltxFileRows")).not_to_contain_text("Пространственный апскейлер")
    root.locator("#ltxPrompt").fill("Starting from the first frame, the boat reaches the final frame.")
    root.locator("#ltxFirst input").set_input_files({"name":"first.png","mimeType":"image/png","buffer":media_png})
    root.locator(".preview .go").click()
    expect(root.locator(".preview .status")).to_contain_text("Загрузите первый и последний кадр")
    root.locator("#ltxLast").locator(".ph").click()
    expect(modal).to_be_visible()
    with page.expect_file_chooser() as chooser:modal.locator('[data-s="pc"]').click()
    chooser.value.set_files({"name":"last.png","mimeType":"image/png","buffer":png.getvalue()})
    expect(root.locator("#ltxLast")).to_have_class("drop filled")
    expect(root.locator("#ltxPrompt")).to_have_value("Starting from the first frame @image1, the boat reaches the final frame @image2.")
    expect(root.locator("#ltxPrompt").locator("..").locator(".rp-chip img")).to_have_count(2)
    root.locator("#ltxFirst .x").click()
    expect(root.locator("#ltxPrompt").locator("..").locator(".rp-none")).to_have_count(1)
    root.locator("#ltxFirst input").set_input_files({"name":"first.png","mimeType":"image/png","buffer":media_png})
    root.locator("#ltxSound").uncheck()
    root.locator("#ltxEnhance").check()
    root.locator("#ltxEnhanceSource").locator("..").locator(".studio-dd-btn").click()
    root.locator("#ltxEnhanceSource").locator("..").locator(".studio-dd-option").filter(has_text="Локальная LLM").click()
    root.locator("#ltxEnhanceNow").click()
    expect(root.locator("#ltxPreparedState")).to_have_text("готов к генерации")
    assert enhances[-1]["last_frame"] and enhances[-1]["image"].startswith("data:image/jpeg;base64,") and enhances[-1]["last_image"].startswith("data:image/jpeg;base64,")
    expect(root.locator("#ltxPreparedPrompt").locator("..").locator(".rp-chip img")).to_have_count(2)
    root.locator("#ltxEnhance").uncheck()
    expect(root.locator("#ltxModelStatus")).to_contain_text("Готово")
    root.locator(".preview .go").click()
    expect(root.locator(".preview .stop")).to_be_visible()
    assert 'name="variant"' in submitted[-1] and "flf" in submitted[-1] and 'name="first"' in submitted[-1] and 'name="last"' in submitted[-1]
    root.locator(".preview .stop").click()
    page.wait_for_timeout(300)
    page.evaluate("""() => {const m={type:"interrupted",prompt_id:"ltx-job-2"};qHandle(m);promptHandlers.get(m.prompt_id)?.(m)}""")
    root.locator("#ltxSaveProject").click()
    page.get_by_role("textbox",name="Название проекта").fill("FLF test project")
    with page.expect_download() as dl:
        page.get_by_role("button",name="Скачать проект",exact=True).click()
    with zipfile.ZipFile(dl.value.path()) as z:
        m=json.loads(z.read("project.json"))
        assert m["settings"]["variant"]=="flf" and z.read(m["source"])==media_png and z.read(m["lastSource"])==png.getvalue()
    root.locator(".studio-projects-back").click()
    expect(root.locator(".ltx-home-modes")).to_be_visible()
    root.locator('[data-ltx-variant="i2v"]').click()
    expect(root.locator('[data-ltx-variant="i2v"]')).to_have_attribute("aria-pressed","true")
    root.locator(".organizer-card").filter(has_text="Legacy enhancer").locator(".organizer-open").click()
    expect(root.locator("#ltxLast")).to_be_hidden()
    expect(root.locator("#ltxPrompt")).to_have_value(__import__("re").compile("A realistic cinematic scene, new idea"))
    root.locator(".studio-projects-back").click()
    root.locator('[data-ltx-variant="flf"]').click()
    expect(root.locator('[data-ltx-variant="flf"]')).to_have_attribute("aria-pressed","true")
    root.locator(".organizer-card").filter(has_text="FLF test project").locator(".organizer-open").click()
    expect(root.locator("#ltxLast")).to_have_class("drop filled")
    expect(root.locator("#ltxPrompt")).to_have_value("Starting from the first frame @image1, the boat reaches the final frame @image2.")
    # New independent Ingredients workflow with generated composite, thumbnail anchors and draft.
    root.locator(".studio-projects-back").click()
    root.locator('[data-ltx-variant="ingredients"]').click()
    expect(root.locator('[data-ltx-variant="ingredients"]')).to_have_attribute("aria-pressed","true")
    root.locator(".studio-home-quick").click()
    expect(root.locator("#ltxIngredients")).to_be_visible()
    expect(root.locator("#ltxAttention #ltxVae").locator("..").locator(".studio-dd-btn")).to_be_visible()
    expect(root.locator(".ltx-ingredient-slot:visible")).to_have_count(1)
    expect(root.locator("#ltxIngredientName1")).to_be_hidden()
    expect(root.locator("[data-ltx-ingredient-at]")).to_have_count(0)
    expect(root.locator("#ltxFrameInputs")).to_be_hidden()
    expect(root.locator("#ltxDuration")).to_have_attribute("min","5")
    expect(root.locator("#ltxRefMethod")).to_have_value("msr")
    root.locator("#ltxRefMethod").locator("..").locator(".studio-dd-btn").click()
    root.locator("#ltxRefMethod").locator("..").locator(".studio-dd-option").filter(has_text="Ingredients").click()
    expect(root.locator("#ltxFileRows")).to_contain_text("IC-LoRA Ingredients")
    expect(root.locator("#ltxFileRows")).not_to_contain_text("Пространственный апскейлер")
    root.locator("#ltxPrompt").fill("A product rolls across the wooden table.")
    root.locator(".preview .go").click()
    expect(root.locator(".preview .status")).to_contain_text("Добавьте хотя бы один референс")
    root.locator("#ltxIngredient1 input[type=file]").set_input_files({"name":"product.png","mimeType":"image/png","buffer":png.getvalue()})
    expect(root.locator(".ltx-ingredient-slot:visible")).to_have_count(2)
    expect(root.locator("#ltxIngredientName1")).to_be_visible()
    root.locator("#ltxIngredientName1").fill("A red product")
    root.locator("#ltxIngredient2 input[type=file]").set_input_files({"name":"location.png","mimeType":"image/png","buffer":png.getvalue()})
    root.locator("#ltxIngredientName2").fill("Wooden tabletop")
    expect(root.locator("#ltxSheetStatus")).to_contain_text("2 референсов")
    expect(root.locator(".ltx-ingredient-slot:visible")).to_have_count(3)
    expect(root.locator("#ltxSheetPreviewBox")).to_be_visible()
    expect(root.locator("#ltxSheetPreview")).to_be_hidden()
    root.locator("#ltxSheetPreviewBox summary").click()
    expect(root.locator("#ltxSheetPreview")).to_be_visible()
    root.locator("#ltxIngredientCard").click()
    expect(page.locator("#rmPickM")).to_be_visible()
    page.locator("#rmPickM .rmb-chip").filter(has_text="Sample product").click()
    expect(root.locator("#ltxIngredient3")).to_have_class("drop filled")
    expect(root.locator("#ltxIngredientName3")).to_have_value(__import__("re").compile("Sample product"))
    expect(root.locator("#ltxSheetStatus")).to_contain_text("3 референсов")
    expect(root.locator(".ltx-ingredient-slot:visible")).to_have_count(4)
    root.locator("#ltxIngredient3 .x").click()
    expect(root.locator(".ltx-ingredient-slot:visible")).to_have_count(3)
    expect(root.locator("#ltxSheetStatus")).to_contain_text("2 референсов")
    expect(root.locator("#ltxRefPrompt")).to_have_count(0)
    idea=root.locator("#ltxPrompt")
    expect(idea).to_be_editable()
    idea.click()
    idea.press("Control+A");idea.press("Backspace")
    expect(idea).to_have_value("")
    idea.press_sequentially("The person at @image1 walks through @image2.")
    expect(idea.locator("..").locator(".rp-chip img")).to_have_count(2)
    idea.press("End");idea.press("Backspace")
    expect(idea).to_have_value("The person at @image1 walks through @image2")
    idea.press("Control+A");idea.press("Backspace")
    expect(idea).to_have_value("")
    expect(idea.locator("..").locator(".rp-chip img")).to_have_count(0)
    idea.fill("A product rolls across the wooden table.")
    # The enhancer may return plain panel numbers; reattach thumbnails in the returned text.
    root.locator("#ltxEnhance").check()
    root.locator("#ltxEnhanceNow").click()
    expect(root.locator("#ltxPreparedState")).to_have_text("готов к генерации")
    expect(root.locator("#ltxPreparedPrompt")).to_have_value(__import__("re").compile(r"Panel 1 \(left\) @image1.*Panel 2 \(right\) @image2[\s\S]*Panel 1 @image1.*Panel 2 @image2"))
    expect(root.locator("#ltxPreparedPrompt").locator("..").locator(".rp-chip img")).to_have_count(4)
    assert '@image1' in enhances[-1]["prompt"] and '@image2' in enhances[-1]["prompt"]
    root.locator("#ltxSound").uncheck()
    expect(root.locator("#ltxPreparedState")).to_have_text("готов к генерации")
    expect(root.locator("#ltxModelStatus")).to_contain_text("Готово")
    root.locator(".preview .go").click()
    expect(root.locator(".preview .stop")).to_be_visible()
    assert 'ingredients-reference-sheet.png' in submitted[-1] and 'Reference sheet:' in submitted[-1] and 'Generated video:' in submitted[-1] and 'A red product' in submitted[-1] and 'Wooden tabletop' in submitted[-1]
    root.locator(".preview .stop").click()
    page.wait_for_timeout(250)
    lastpid="ltx-job-"+str(len(submitted))
    page.evaluate("(m)=>{qHandle(m);promptHandlers.get(m.prompt_id)?.(m)}",{"type":"interrupted","prompt_id":lastpid})
    root.locator("#ltxSaveProject").click()
    page.get_by_role("textbox",name="Название проекта").fill("Ingredients test project")
    with page.expect_download() as dl:
        page.get_by_role("button",name="Скачать проект",exact=True).click()
    with zipfile.ZipFile(dl.value.path()) as z:
        m=json.loads(z.read("project.json"))
        assert m["settings"]["variant"]=="ingredients" and m["ingredientNames"][:2]==["A red product","Wooden tabletop"]
        assert all(z.read(x)==png.getvalue() for x in m["ingredientSources"][:2])
    root.locator(".studio-projects-back").click()
    root.locator('[data-ltx-variant="flf"]').click()
    root.locator('[data-ltx-variant="ingredients"]').click()
    root.locator(".organizer-card").filter(has_text="Ingredients test project").locator(".organizer-open").click()
    expect(root.locator("#ltxIngredientName1")).to_have_value("A red product")
    expect(root.locator("#ltxSheetStatus")).to_contain_text("2 референсов")
    root.locator("#ltxRefMethod").locator("..").locator(".studio-dd-btn").click()
    root.locator("#ltxRefMethod").locator("..").locator(".studio-dd-option").filter(has_text="MSR V2").click()
    expect(root.locator("#ltxFileRows")).to_contain_text("MSR V2")
    expect(root.locator("#ltxFileRows")).to_contain_text("Пространственный апскейлер")
    expect(root.locator("#ltxSubtitle")).to_contain_text("8 + 3")
    expect(root.locator("#ltxSheetPreviewBox")).to_be_hidden()
    expect(root.locator("#ltxSheetStatus")).to_contain_text("2 отдельных изображений")
    expect(root.locator("#ltxRefRole1")).to_be_visible()
    expect(root.locator("#ltxRefRole3")).to_be_hidden()
    root.locator('#ltxRefRole1 [data-role="background"]').click()
    expect(root.locator('#ltxRefRole1 [data-role="background"]')).to_have_attribute("aria-pressed","true")
    root.locator('#ltxRefRole2 [data-role="background"]').click()
    expect(root.locator('#ltxRefRole2 [data-role="background"]')).to_have_attribute("aria-pressed","true")
    expect(root.locator('#ltxRefRole2 [data-role="background"]')).to_have_css("color","rgb(255, 255, 255)")
    expect(root.locator('#ltxRefRole1 [data-role="subject"]')).to_have_css("color","rgb(255, 255, 255)")
    expect(root.locator('#ltxRefRole1 [data-role="subject"]')).to_have_attribute("aria-pressed","true")
    root.locator("#ltxEnhance").check()
    root.locator("#ltxEnhanceNow").click()
    expect(root.locator("#ltxPreparedState")).to_have_text("готов к генерации")
    expect(root.locator("#ltxPreparedPrompt").locator("..").locator(".rp-chip img")).to_have_count(4)
    assert enhances[-1]["ref_indexes"]==[1,2] and len(enhances[-1]["ref_images"])==2 and enhances[-1]["ref_background"]==2
    root.locator(".preview .go").click()
    expect(root.locator(".preview .stop")).to_be_visible()
    assert 'name="ref1"' in submitted[-1] and 'name="ref2"' in submitted[-1] and 'ingredients-reference-sheet.png' not in submitted[-1]
    # The three LTX modes are distinct ordinary workspace tabs, with separate WIP.
    expect(page.locator('#openTabs [data-v="ltx-ingredients"]')).to_have_class("ot on")
    expect(page.locator('#openTabs [data-v="ltx-i2v"]')).to_be_visible()
    expect(page.locator('#openTabs [data-v="ltx-flf"]')).to_be_visible()
    old_prompt=root.locator("#ltxPrompt").input_value()
    old_prepared=root.locator("#ltxPreparedPrompt").input_value()
    root.locator(".preview .stop").click()
    page.wait_for_timeout(250)
    page.evaluate("(m)=>{qHandle(m);promptHandlers.get(m.prompt_id)?.(m)}",{"type":"interrupted","prompt_id":"ltx-job-"+str(len(submitted))})
    page.locator('#modeBar [data-dd="vid"]').hover()
    page.locator('#ddMenu [data-go="ltx"]').click()
    expect(root.locator(".ltx-home-modes")).to_be_visible()
    root.locator('[data-ltx-variant="i2v"]').click()
    expect(page.locator('#openTabs [data-v="ltx-i2v"]')).to_have_class("ot on")
    page.locator('#openTabs [data-v="ltx-i2v"] .ot-go').click()
    expect(root.locator("#ltxFrameInputs")).to_be_visible()
    root.locator("#ltxPrompt").fill("Controller moves gently left and right.")
    page.locator('#openTabs [data-v="ltx-ingredients"] .ot-go').click()
    expect(root.locator("#ltxIngredients")).to_be_visible()
    expect(root.locator("#ltxPrompt")).to_have_value(old_prompt)
    expect(root.locator("#ltxPreparedPrompt")).to_have_value(old_prepared)
    expect(root.locator('#ltxRefRole2 [data-role="background"]')).to_have_attribute("aria-pressed","true")
    expect(root.locator("#ltxIngredient1")).to_have_class("drop filled")
    expect(root.locator("#ltxIngredient2")).to_have_class("drop filled")
    page.locator('#openTabs [data-v="ltx-flf"] .ot-go').click()
    expect(root.locator("#ltxLast")).to_have_class("drop filled")
    page.locator('#openTabs [data-v="ltx-i2v"] .ot-go').click()
    expect(root.locator("#ltxPrompt")).to_have_value(__import__("re").compile("Controller moves gently left and right."))
    expect(page.locator('#openTabs [data-v="ltx-ingredients"]')).to_be_visible()
    page.locator('#openTabs [data-v="ltx-ingredients"] .ot-pin').click()
    expect(page.locator('#openTabs [data-v="ltx-ingredients"] .ot-pin')).to_have_attribute("aria-pressed","true")
    page.locator('#openTabs [data-v="ltx-flf"] .ot-x').click()
    expect(page.locator('#openTabs [data-v="ltx-flf"]')).to_have_count(0)
    page.wait_for_timeout(650)
    page.reload(wait_until="domcontentloaded")
    page.wait_for_function("document.querySelector('#view-ltx')._ltxTabsReady===true")
    expect(page.locator('#openTabs [data-v="ltx-ingredients"] .ot-pin')).to_have_attribute("aria-pressed","true")
    page.locator('#openTabs [data-v="ltx-ingredients"] .ot-go').click()
    expect(root.locator("#ltxPrompt")).to_have_value(old_prompt)
    expect(root.locator("#ltxPreparedPrompt")).to_have_value(old_prepared)
    expect(root.locator('#ltxRefRole2 [data-role="background"]')).to_have_attribute("aria-pressed","true")
    expect(root.locator("#ltxIngredient2")).to_have_class("drop filled")
    # Lost terminal event: the UI can look busy long after the backend finished.
    # A genuine active job must still block replacing its shared renderer.
    nav_active=["stale-ltx"]
    page.evaluate("qAdd('stale-ltx','ltx','stale',document.querySelector('#ltxPreview .go'))")
    page.locator('#openTabs [data-v="ltx-i2v"] .ot-go').click()
    page.wait_for_timeout(400)
    expect(root.locator("#ltxIngredients")).to_be_visible()
    assert any(t=="nav" for t,d in calls)
    nav_active=[]
    nav_results={"stale-ltx":{"id":"recovered-ltx","prompt_id":"stale-ltx","mode":"ltx","ltx":{"variant":"ingredients"},"url":"/fixtures/recovered.mp4","date":"2026-12-26T12:20:00Z","len":5,"res":"1280x704","seed":123}}
    page.locator('#modeBar [data-dd="vid"]').hover()
    page.locator('#ddMenu [data-go="ltx"]').click()
    expect(root.locator(".ltx-home-modes")).to_be_visible()
    assert page.evaluate("QUEUE.find(x=>x.id==='stale-ltx').state")=="done"
    assert page.evaluate("LIB.some(x=>x.id==='recovered-ltx')")
    page.locator('#openTabs [data-v="ltx-i2v"] .ot-go').click()
    expect(root.locator("#ltxFrameInputs")).to_be_visible()
    expect(root.locator("#ltxPrompt")).to_have_value(__import__("re").compile("Controller moves gently left and right."))
    page.locator('#openTabs [data-v="ltx-ingredients"] .ot-go').click()
    expect(root.locator("#ltxPrompt")).to_have_value(old_prompt)
    assert not errors,errors
    if __import__('os').environ.get('LTX_UI_SCREENSHOT'): page.screenshot(path=__import__('os').environ['LTX_UI_SCREENSHOT'])
    browser.close()
print("LTX home / project switching / sound / profile / missing models / enhancer / fixed seed / submit / stop passed")

# Filename logic exercised separately by test_ltx.py.
