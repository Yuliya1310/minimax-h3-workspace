from pathlib import Path
import base64
from playwright.sync_api import sync_playwright,expect
ui=Path(__file__).resolve().parents[1]/"ui"
submitted=[]
state={'missing':False,'offline':False}
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    page=browser.new_page(viewport={"width":1500,"height":1000});page.set_default_timeout(10000)
    errors=[];page.on("pageerror",lambda e:errors.append(str(e)))
    def route(r):
        url=r.request.url
        if url.split("?")[0].endswith(("/ui/ltx.js","/ui/accelerated.js")):r.fulfill(body=(ui/url.split("?")[0].rsplit("/",1)[-1]).read_text(encoding="utf-8"),content_type="text/javascript")
        elif "/api/icons/info" in url:
            r.fulfill(json={"comfy":not state["offline"],"local":True,"managed":False,"nodes":{n:True for n in ("MiniMaxH3ImageToVideo","MiniMaxH3ReferenceToVideo","VHS_LoadVideo","JoinImageWithAlpha","RMBG","MatAnyone2","LoopCleanup","TelegramStickerWebM")},"files":[],"packs":{"mat":{"loaded":True,"weights":[]},"rmbg":{"loaded":not state["missing"],"weights":[]}},"models_dir":"G:/ModelHub/Models"})
        elif "/api/icons/run" in url:
            submitted.append((r.request.post_data_buffer or b"").decode("utf-8","replace"));r.fulfill(status=400,body="Test intercepted; no generation")
        elif "/api/status" in url:r.fulfill(json={"online":True,"engine":"external","models":[],"modes":["icons"],"setup_done":True,"configured":True})
        elif any(x in url for x in ["/api/library","/api/refmodes","/api/results/projects","/api/reflab/runs"]):r.fulfill(json=[])
        elif "/api/reflab/presets" in url:r.fulfill(json={"types":{},"presets":{"character":{},"object":{},"location":{}},"mine":[]})
        elif "/api/llmapi" in url:r.fulfill(json={"services":{},"profiles":[]})
        elif "/api/" in url:r.fulfill(json={})
        elif "/ui/" in url:r.fulfill(status=404,body="")
        else:r.fulfill(body=(ui/"index.html").read_text(encoding="utf-8"),content_type="text/html")
    page.route("**/*",route);page.goto("http://icon-cycle.test/",wait_until="domcontentloaded");page.wait_for_timeout(2000)
    page.evaluate("goTo('icons')")
    root=page.locator("#view-icons")
    expect(root).to_be_visible()
    note=root.locator('.ic-note')
    ready=note.locator('.nd-ready')
    expect(ready.locator('summary').first).to_contain_text('Все компоненты установлены')
    expect(note.locator('.nd-check')).to_be_hidden()
    assert note.bounding_box()['height'] < 65
    ready.locator('summary').first.click()
    expect(note.locator('.nd-check')).to_be_visible()
    expect(note.locator('.nd-folder')).to_be_visible()
    ready.locator('summary').first.click()
    expect(note.locator('.nd-check')).to_be_hidden()
    root.locator('.ic-workflow-info summary').click()
    expect(root.locator('.ic-workflow-body')).to_be_visible()
    root.locator('.ic-workflow-info summary').click()
    ready.locator('summary').first.click()
    state['missing']=True
    note.locator('.nd-check').click()
    expect(note.locator('h3')).to_contain_text('Что нужно для работы')
    expect(note.locator('.nd-item[data-i=rmbg]')).to_be_visible()
    assert ready.count()==0
    state['offline']=True
    note.locator('.nd-check').click()
    expect(note).to_contain_text('ComfyUI не отвечает')
    expect(note.locator('.nd-check')).to_be_visible()
    state.update(missing=False,offline=False)
    note.locator('.nd-check').click()
    expect(ready.locator('summary').first).to_be_visible()
    expect(note.locator('.nd-check')).to_be_hidden()
    root.locator('.ic-meth [data-m="rmbg"]').click()
    root.locator('.ic-fine summary').click()
    loop=root.locator(".ic-fine .ic-loop")
    expect(loop).to_be_checked()
    expect(root.locator(".ic-fine .ic-cycle-hint")).to_contain_text("Последний кадр совпадает")
    loop.uncheck()
    expect(root.locator(".ic-cycle-hint")).to_contain_text("только первый кадр")
    expect(root.locator(".ic-adv-g")).to_be_hidden()
    expect(root.locator(".ic-adv-m")).to_be_hidden()
    root.locator(".ic-with-bg").check()
    expect(root.locator(".ic-fine")).to_be_visible()
    expect(loop).not_to_be_checked()
    root.locator('.ic-img').set_input_files({"name":"test.png","mimeType":"image/png","buffer":base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==")})
    root.locator(".ic-prompt").fill("The character raises an arm.")
    root.locator(".ic-go").click()
    page.wait_for_function("document.querySelector('#view-icons .ic-st').textContent.includes('Test intercepted')")
    assert submitted and 'name="loop"\r\n\r\n0' in submitted[-1],submitted
    loop.check()
    root.locator(".ic-go").click()
    page.wait_for_timeout(800)
    assert len(submitted)==2 and 'name="loop"\r\n\r\n1' in submitted[-1]
    page.evaluate("goTo('tgsticker')")
    expect(page.locator("#view-tgsticker .ic-edge-controls .ic-loop")).to_be_checked()
    assert not errors,errors
    browser.close()
print("PASS: RMBG fine settings, cycle switch, MP4, form 0/1, Telegram unchanged")
