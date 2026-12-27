"""Real UI clicks with a synthetic library and mocked ComfyUI events; no generation or downloads."""
from pathlib import Path
import io
from PIL import Image
from playwright.sync_api import sync_playwright, expect
ui=Path(__file__).parents[1]/'ui'
def image(color):
    s=io.BytesIO();Image.new('RGB',(120,180),color).save(s,'PNG');return s.getvalue()
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    page=browser.new_page(viewport={'width':1600,'height':900});page.set_default_timeout(8000)
    errors=[];submitted=[];interrupts=[];forms=[]
    page.on('pageerror',lambda e:errors.append(e.stack))
    def route(r):
        url=r.request.url
        if '/sample-' in url:r.fulfill(body=image('blue' if 'old' in url else 'orange'),content_type='image/png')
        elif url.endswith('/ui/accelerated.js'):r.fulfill(body=(ui/'accelerated.js').read_text(encoding='utf-8'),content_type='text/javascript')
        elif '/api/generate/' in url:
            submitted.append(url);forms.append((r.request.post_data_buffer or b'').decode('utf-8','replace'));r.fulfill(json={'prompt_id':'test-'+str(len(submitted))})
        elif '/api/interrupt' in url:interrupts.append(r.request.post_data_json);r.fulfill(json={'ok':True})
        elif '/api/status' in url:r.fulfill(json={'online':True,'engine':'external','models':[],'modes':['krea','qwen','ideogram'],'setup_done':True,'configured':True})
        elif '/api/llmapi' in url:r.fulfill(json={'services':{'openrouter':{'title':'Test','keyurl':'','model':''}},'profiles':[]})
        elif '/api/ideogram/status' in url:r.fulfill(json={'online':True,'samplers':['euler'],'files':[]})
        elif any(x in url for x in ['/api/library','/api/refmodes','/api/results/projects','/api/reflab/runs','/api/long/project?list']):r.fulfill(json=[])
        elif '/api/reflab/presets' in url:r.fulfill(json={'types':{},'presets':{'character':{},'object':{},'location':{}},'mine':[]})
        elif '/api/' in url:r.fulfill(json={})
        elif '/ui/' in url:r.fulfill(status=404,body='')
        else:r.fulfill(body=(ui/'index.html').read_text(encoding='utf-8'),content_type='text/html')
    page.route('**/*',route)
    page.goto('http://history-test.local/',wait_until='domcontentloaded');page.wait_for_timeout(3500)
    page.evaluate("goTo('krea');document.querySelector('#view-krea')._showStudioEditor()")
    page.evaluate("""()=>{for(const [id,seed] of [['old1',123],['old2',456]])addToLib({id,mode:'krea',kind:'image',url:'/sample-'+id+'.png',seed,prompt:id},new Date());}""")
    k=page.locator('#view-krea');old=k.locator('.ip-hist [data-id=old1]');old2=k.locator('.ip-hist [data-id=old2]')
    old.click();expect(k.locator('.ip-res')).to_have_attribute('src','/sample-old1.png')
    k.locator('.ip-fixseed').click()
    expect(k.locator('[data-seedin]')).to_be_visible()
    expect(k.locator('[data-seedin]')).to_have_value('123')
    expect(k.locator('[data-sf="1"]')).to_have_class('on')
    k.locator('.kr-prompt').fill('Test image');k.locator('.ip-go').click();expect(k.locator('.ip-stop')).to_be_visible()
    def event(typ,**extra):
        arg={'type':typ,'prompt_id':'test-'+str(len(submitted)),**extra}
        page.evaluate('(m)=>{qHandle(m);promptHandlers.get(m.prompt_id)?.(m)}',arg)
    event('stage',stage='sample',step=2,max=12)
    expect(k.locator('.ip-status')).to_contain_text('2 из 12')
    old2.click();expect(k.locator('.ip-history-layer')).to_be_visible();expect(k.locator('.ip-history-layer img')).to_have_attribute('src','/sample-old2.png');expect(k.locator('.ip-history-meta')).to_contain_text('456')
    k.locator('.ip-history-seed').click()
    expect(k.locator('[data-seedin]')).to_have_value('456')
    expect(k.locator('.ip-status')).to_contain_text('2 из 12');expect(k.locator('.ip-stop')).to_be_visible()
    k.locator('.ip-history-layer .cw-zb').click();expect(page.locator('#zoomv')).to_be_visible();expect(page.locator('#zvImg')).to_have_attribute('src','/sample-old2.png');page.keyboard.press('Escape');expect(page.locator('#zoomv')).to_be_hidden();expect(k.locator('.ip-history-layer')).to_be_visible()
    event('stage',stage='sample',step=7,max=12);expect(k.locator('.ip-status')).to_contain_text('7 из 12')
    page.evaluate("()=>previewHandlers.get(document.querySelector('#view-krea .kr-prev'))?.(new Blob(['preview'],{type:'image/png'}))")
    expect(k.locator('.ip-history-layer')).to_be_visible();expect(k.locator('.ip-history-layer img')).to_have_attribute('src','/sample-old2.png')
    k.locator('.ip-history-return').click();expect(k.locator('.ip-history-layer')).to_be_hidden();expect(k.locator('.ip-live')).to_be_visible()
    old.click();expect(k.locator('.ip-history-layer')).to_be_visible()
    event('done',item={'id':'new1','mode':'krea','kind':'image','url':'/sample-new1.png','seed':789,'date':'2026-12-23T06:43:00Z','prompt':'new'})
    expect(k.locator('.ip-status')).to_contain_text('Готово');expect(k.locator('.ip-history-layer img')).to_have_attribute('src','/sample-old1.png');expect(k.locator('.ip-history-return')).to_have_text('К результату');expect(k.locator('.ip-stop')).to_be_hidden()
    k.locator('.ip-history-return').click();expect(k.locator('.ip-res')).to_have_attribute('src','/sample-new1.png');expect(k.locator('.ip-acts')).to_be_visible()
    k.locator('.ip-fixseed').click()
    expect(k.locator('[data-seedin]')).to_have_value('789')
    k.locator('.ip-go').click();expect(k.locator('.ip-stop')).to_be_visible();old2.click();k.locator('.ip-stop').click();page.wait_for_timeout(200);assert interrupts==[{'prompt_id':'test-2'}],interrupts
    event('interrupted');expect(k.locator('.ip-status')).to_contain_text('остановлена');expect(k.locator('.ip-history-layer')).to_be_visible();k.locator('.ip-history-return').click()
    assert 'name="seed"\r\n\r\n123' in forms[0] and 'name="seed"\r\n\r\n789' in forms[1],forms
    assert len(submitted)==2 and not errors,(submitted,errors)
    browser.close()
print('PASS: history clicks during queued/running, progress, preview stream, new completion, stop and return')
