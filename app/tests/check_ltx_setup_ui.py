"""Actual setup wizard clicks for LTX-only, with no real install/network."""
from pathlib import Path
from urllib.parse import parse_qs,urlparse
from playwright.sync_api import sync_playwright,expect
ui=Path(__file__).parents[1]/"ui"
with sync_playwright() as p:
 browser=p.chromium.launch(headless=True)
 for route_kind in ("new","external"):
    page=browser.new_page(viewport={"width":1600,"height":1000});page.set_default_timeout(10000)
    calls=[];errors=[];state={"engine":None,"modes":[]}
    page.on("pageerror",lambda e:errors.append(str(e)))
    def route(r):
        u=r.request.url
        if u.endswith("/ui/accelerated.js") or u.split("?")[0].endswith("/ui/ltx.js"):
            r.fulfill(body=(ui/u.split("?")[0].rsplit("/",1)[-1]).read_text(encoding="utf8"),content_type="text/javascript")
        elif "/api/setup/info" in u:
            modes=parse_qs(urlparse(u).query).get("modes",["video"])[0].split(",");calls.append(("info",modes))
            sizes={m:1 for m in ["video","ltx","lipsync","refs","actor","swap","action","long","krea","kreareal","qwen","flux","h3img","moss","upscale","relayvsr"]}
            sizes.update(ltx=0,selected=0 if modes==["ltx"] else 1)
            r.fulfill(json={"hardware":{"nvidia":True,"gpu":"Fake RTX","vram_gb":16,"ram_gb":32,"disk_free_gb":100,"driver":600},"notes":[],"verdict":"ok","profile":"standard","recommended":"standard","profiles":{k:{"title":k,"about":"Test","sizes":sizes} for k in ("lite","standard","max")},"config":{},"install_dir":"D:/Workspace","found_installs":[],"need_gb":5,"download_bytes":2000000000,"plan":[],"ltx_profile_gb":{"q2":27.7,"q4":32.2},"modes":modes})
        elif "/api/setup/install" in u or "/api/setup/external" in u:
            d=r.request.post_data_json;calls.append(("submit",d));state.update(engine="managed" if "/install" in u else "external",modes=d["modes"])
            r.fulfill(json={"ok":True,"version":"0.45.0","ws_ok":True,"url":"http://127.0.0.1:8188","missing":[],"nodes_missing":[]})
        elif "/api/status" in u:
            r.fulfill(json={"online":bool(state["engine"]),"configured":bool(state["engine"]),"setup_done":bool(state["engine"]),"engine":state["engine"],"modes":state["modes"],"saved_modes":state["modes"],"models":[],"add_modes":{}})
        elif "/api/ltx/status" in u:r.fulfill(json={"local":True,"ready":False,"files":[],"missing_nodes":[],"sage_available":False})
        elif "/api/llmapi" in u:r.fulfill(json={"profiles":[],"services":{}})
        elif any(x in u for x in ["/api/library","/api/refmodes","/api/results/projects","/api/reflab/runs","/api/long/project?list"]):r.fulfill(json=[])
        elif "/api/reflab/presets" in u:r.fulfill(json={"types":{},"presets":{"character":{},"object":{},"location":{}},"mine":[]})
        elif "/api/" in u:r.fulfill(json={})
        elif "/ui/" in u:r.fulfill(status=404,body="")
        else:r.fulfill(body=(ui/"index.html").read_text(encoding="utf8"),content_type="text/html")
    page.route("**/*",route);page.goto("http://localhost:8889/",wait_until="domcontentloaded")
    page.locator("#welcome "+(".wl-new" if route_kind=="new" else ".wl-own")).click()
    expect(page.locator('#modePick [data-m="ltx"]')).to_be_visible()
    page.locator('#modePick [data-m="ltx"]').click()
    expect(page.locator('#modePick [data-m="ltx"]')).to_have_class("mcard on")
    page.locator('#modePick [data-m="video"]').click()
    expect(page.locator("#modePick .mcard.on")).to_have_count(1)
    expect(page.locator('#modePick [data-m="ltx"]')).to_have_class("mcard on")
    expect(page.locator("#setupProfileField")).to_be_hidden()
    if route_kind=="new":expect(page.locator("#modeTotal")).to_contain_text("не входят веса LTX")
    page.locator("#wzStart").click()
    if route_kind=="new":
        expect(page.locator("#wzProgress")).to_be_visible()
        page.evaluate("onSetupEvent({step:'finish',state:'done',label:'Движок готов. Выберите модели в LTX.',ltx_deferred:true})")
        expect(page.locator("#pLabel")).to_contain_text("Выберите модели")
        page.locator("#pDone").click()
    expect(page.locator("#view-ltx")).to_be_visible()
    assert any(k=="submit" and d["modes"]==["ltx"] for k,d in calls),calls
    assert not errors,errors
    page.close()
 browser.close()
print("PASS: LTX-only selection for both setup paths and post-setup navigation")
