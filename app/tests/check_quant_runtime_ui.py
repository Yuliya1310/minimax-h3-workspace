"""Real clicks through incompatible Ideogram runtime, cancellation, failure and repair; no pip."""
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
ui=Path(__file__).parents[1]/'ui'
rootpath=r'C:\Minimax H3 Workspace\ComfyUI_windows_portable\ComfyUI'
expected={'root':rootpath,'specs':['comfy-kitchen==0.2.44'],'confirmed':True}
fixed=False
calls=[]
def runtime():
    return {'state':'ready' if fixed else 'incompatible','message':'Библиотеки совместимы' if fixed else 'Версии INT8 не совпадают',
            'root':rootpath,'python':r'C:\Minimax H3 Workspace\ComfyUI_windows_portable\python_embeded\python.exe',
            'managed':True,'repairable':not fixed,'specs':[] if fixed else expected['specs'],
            'packages':[{'name':'comfy-kitchen','required':'0.2.44','installed':'0.2.44' if fixed else '0.2.30'}]}
with sync_playwright() as p:
    b=p.chromium.launch(headless=True);page=b.new_page(viewport={'width':1700,'height':1000});page.set_default_timeout(9000)
    errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
    def route(r):
        global fixed
        url=r.request.url
        if url.split('?')[0].endswith(('/ui/accelerated.js','/ui/ltx.js')):r.fulfill(body=(ui/url.split('?')[0].rsplit('/',1)[-1]).read_text(encoding='utf8'),content_type='text/javascript')
        elif '/api/quant-runtime/repair' in url:
            calls.append(r.request.post_data_json)
            if len(calls)==1:r.fulfill(status=400,json={'error':'Сбой загрузки — повторите.'})
            else:fixed=True;r.fulfill(json={'ok':True,'status':runtime()})
        elif '/api/quant-runtime/status' in url:r.fulfill(json=runtime())
        elif '/api/ideogram/status' in url:r.fulfill(json={'online':True,'managed':True,'model_folder':r'C:\Models','samplers':['euler'],'quant_runtime':runtime(),'files':[{'role':'ideogram_unet','category':'diffusion_models','file':'ideogram_4.6_int8_convrot.safetensors','have':True,'optional':False}]})
        elif '/api/status' in url:r.fulfill(json={'online':True,'engine':'managed','models':[],'modes':['krea','ideogram','qwen'],'setup_done':True,'configured':True})
        elif '/api/' in url:
            if any(x in url for x in ['/api/library','/api/refmodes','/api/results/projects','/api/reflab/runs','/api/long/project?list']):r.fulfill(json=[])
            elif '/api/llmapi' in url:r.fulfill(json={'services':{'openrouter':{'title':'Test','keyurl':'','model':''}},'profiles':[]})
            elif '/api/reflab/presets' in url:r.fulfill(json={'types':{},'presets':{'character':{},'object':{},'location':{}},'mine':[]})
            else:r.fulfill(json={})
        elif '/ui/' in url:r.fulfill(status=404,body='')
        else:r.fulfill(body=(ui/'index.html').read_text(encoding='utf-8'),content_type='text/html')
    page.route('**/*',route)
    page.goto('http://int8.test',wait_until='domcontentloaded');page.wait_for_timeout(3000)
    page.evaluate("goTo('krea');document.querySelector('#view-krea')._showStudioEditor()")
    k=page.locator('#view-krea')
    k.locator('.kr-choose').click()
    k.locator('.kr-eng [data-e=ideogram]').click()
    expect(k.locator('.kr-model-state')).to_have_text('Несовместим движок')
    expect(k.locator('.kr-file-list')).to_contain_text('✓ ideogram')
    repair=k.locator('.kr-quant-runtime .quant-repair')
    expect(repair).to_be_visible()
    page.evaluate("window.askYes=async(t)=>{window.confirmText=t;return false}")
    repair.click();page.wait_for_timeout(250)
    assert not calls and 'comfy-kitchen==0.2.44' in page.evaluate('window.confirmText')
    page.evaluate("window.askYes=async()=>true")
    repair.click()
    expect(k.locator('.kr-quant-runtime')).to_contain_text('Сбой загрузки')
    expect(repair).to_be_enabled()
    repair.click()
    expect(k.locator('.kr-model-state')).to_have_text('Готова')
    expect(k.locator('.kr-file-list')).to_contain_text('✓ ideogram')
    assert calls==[expected,expected]
    page.evaluate("goTo('models')")
    expect(page.locator('#mdQuantRuntime')).to_contain_text('совместимы')
    expect(page.locator('#mdQuantRuntime .quant-repair')).to_have_count(0)
    assert not errors,errors
    b.close()
print('PASS: all files present but runtime incompatible; cancel, failed repair, retry, ready; exact confirmed packages.')
