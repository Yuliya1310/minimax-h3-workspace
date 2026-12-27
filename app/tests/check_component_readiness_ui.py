"""Actual workflow UI with simulated installed/missing components; no real downloads."""
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
ui=Path(__file__).resolve().parents[1]/"ui"
state={"td":True,"texture":True,"ip":True}
with sync_playwright() as pw:
    browser=pw.chromium.launch(headless=True)
    page=browser.new_page(viewport={"width":1480,"height":900})
    page.set_default_timeout(7000)
    errors=[]; page.on("pageerror",lambda e:errors.append(str(e)))
    def route(r):
        url=r.request.url
        if url.split("?")[0].endswith(("/ui/ltx.js","/ui/accelerated.js")):
            r.fulfill(body=(ui/url.split("?")[0].rsplit("/",1)[-1]).read_text(encoding="utf-8"),content_type="text/javascript")
        elif "/api/icons/info" in url:
            r.fulfill(json={"comfy":True,"local":True,"managed":False,"nodes":{n:True for n in ("MiniMaxH3ImageToVideo","MiniMaxH3ReferenceToVideo","VHS_LoadVideo","JoinImageWithAlpha","RMBG","MatAnyone2","LoopCleanup","TelegramStickerWebM")},"files":[],"packs":{"mat":{"loaded":True,"weights":[]},"rmbg":{"loaded":True,"weights":[]}},"models_dir":"G:/ModelHub/Models"})
        elif "/api/td/info" in url:
            f={"file":"model.safetensors","found":"3D/model.safetensors" if state["td"] else "","size":1024,"url":"https://example.com/model","folder":"models/3D"}
            r.fulfill(json={"online":True,"local":True,"managed":False,"models_dir":"G:/ModelHub/Models","variants":{k:{"nodes":[],"models":[] if state["td"] else [f],"all_files":[f]} for k in ("triposplat","trellis")}})
        elif "/api/texture/info" in url:
            r.fulfill(json={"ready":state["texture"],"groups":{"ComfyUI":[]},"packs":{},"libs":[],"missing":[],"modelsDir":"G:/ModelHub/Models","models":[{"file":"texture.safetensors","found":"3D/texture.safetensors" if state["texture"] else "","size":1024,"url":"https://example.com/texture","sub":"vae","folder":"3D"}]})
        elif "/api/i2p/status" in url:
            m={"ready":state["ip"],"gb":9,"vram":10,"path":"G:/ModelHub/Models/VLM/model","folder":"model"}
            r.fulfill(json={"local":True,"managed":False,"models_folder":"G:/ModelHub/Models","python":"G:/ComfyUI/python.exe","models":{"std":m,"light":m}})
        elif "/api/i2p/sources" in url:r.fulfill(json={"local":[],"api":[],"skills":[]})
        elif "/api/status" in url:r.fulfill(json={"online":True,"engine":"external","models":[],"modes":["icons","td","texture","v2p"],"setup_done":True,"configured":True})
        elif any(x in url for x in ["/api/library","/api/refmodes","/api/results/projects","/api/reflab/runs"]):r.fulfill(json=[])
        elif "/api/reflab/presets" in url:r.fulfill(json={"types":{},"presets":{"character":{},"object":{},"location":{}},"mine":[]})
        elif "/api/llmapi" in url:r.fulfill(json={"services":{},"profiles":[]})
        elif "/api/" in url:r.fulfill(json={})
        elif "/ui/" in url:r.fulfill(status=404,body="")
        else:r.fulfill(body=(ui/"index.html").read_text(encoding="utf-8"),content_type="text/html")
    page.route("**/*",route)
    page.goto("http://component-readiness.test/",wait_until="domcontentloaded")
    page.wait_for_timeout(1000)
    def check_card(view,selector):
        page.evaluate(f"goTo('{view}')")
        root=page.locator("#view-"+view)
        card=root.locator(selector)
        summary=card.locator(".nd-ready>summary")
        expect(summary).to_contain_text("Все компоненты установлены")
        expect(card.locator(".nd-check")).to_be_hidden()
        assert card.bounding_box()["height"]<65,card.bounding_box()
        summary.click()
        expect(card.locator(".nd-check")).to_be_visible()
        expect(card.locator(".nd-folder")).to_be_visible()
        summary.click()
        expect(card.locator(".nd-check")).to_be_hidden()
        return card
    check_card("icons",".ic-note")
    check_card("tgsticker",".ic-note")
    td=check_card("td",".td-note")
    td.locator(".nd-ready>summary").click()
    state["td"]=False
    td.locator(".nd-check").click()
    expect(td.locator(".nd-item")).to_be_visible()
    expect(td).to_contain_text("Что нужно для работы")
    state["td"]=True
    td.locator(".nd-check").click()
    expect(td.locator(".nd-ready>summary")).to_be_visible()
    expect(td.locator(".nd-check")).to_be_hidden()
    page.evaluate("goTo('texture')")
    tx=page.locator("#view-texture")
    expect(tx.locator(".tx-ready")).to_contain_text("Все компоненты установлены")
    expect(tx.locator(".tx-deps")).to_be_hidden()
    tx.locator(".tx-ready").click()
    expect(tx.locator(".tx-deps")).to_be_visible()
    state["texture"]=False
    tx.locator(".tx-check").click()
    expect(tx.locator(".tx-ready")).to_contain_text("Нужна установка")
    expect(tx.locator(".nd-check")).to_be_visible()
    state["texture"]=True
    tx.locator(".nd-check").click()
    expect(tx.locator(".tx-ready")).to_contain_text("Все компоненты установлены")
    expect(tx.locator(".tx-deps")).to_be_hidden()
    page.evaluate("goTo('i2p')")
    ip=page.locator("#view-i2p")
    expect(ip.locator(".ip-status")).to_contain_text("Модель готова")
    expect(ip.locator(".ip-setup")).to_be_hidden()
    ip.locator(".ip-fold").click()
    expect(ip.locator(".ip-check")).to_be_visible()
    ip.locator(".ip-fold").click()
    expect(ip.locator(".ip-setup")).to_be_hidden()
    assert not errors,errors
    browser.close()
print("PASS: icons, Telegram, 3D, texture and Image2Prompt; missing and recovery; actual expand/collapse clicks.")
