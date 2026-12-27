from pathlib import Path
from playwright.sync_api import sync_playwright, expect
app = Path(__file__).parents[1]
ui=app/'ui'
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    page=browser.new_page(viewport={'width':1200,'height':800})
    errors=[]; theme_requests=[]; update_reply={'available':False,'current':'2.9'}
    page.add_init_script("localStorage.setItem('h3-theme','night');localStorage.setItem('h3-ui-zoom','0.85')")
    page.on('pageerror',lambda e:errors.append(e.stack))
    def route(r):
        url=r.request.url
        if url.endswith('/api/ui/dialog-theme'):
            theme_requests.append(r.request.post_data_json);r.fulfill(json={'ok':True})
        elif url.split('?')[0].endswith('/ui/ltx.js') or url.endswith('/ui/accelerated.js'):
            r.fulfill(body=(ui/url.split('?')[0].rsplit('/',1)[-1]).read_text(encoding='utf-8'),content_type='text/javascript')
        elif '/api/update/check' in url:r.fulfill(json=update_reply)
        elif '/api/' in url:
            if any(x in url for x in ['/api/library','/api/refmodes','/api/results/projects','/api/reflab/runs']):r.fulfill(json=[])
            elif '/api/status' in url:r.fulfill(json={'online':False,'engine':'external','models':[],'modes':[],'setup_done':True,'configured':True})
            elif '/api/llmapi' in url:r.fulfill(json={'services':{'openrouter':{'title':'Test','keyurl':'','model':''}},'profiles':[]})
            elif '/api/reflab/presets' in url:r.fulfill(json={'types':{},'presets':{'character':{},'object':{},'location':{}},'mine':[]})
            else:r.fulfill(json={})
        elif '/ui/' in url:r.fulfill(status=404,body='')
        else:r.fulfill(body=(ui/'index.html').read_text(encoding='utf-8'),content_type='text/html')
    page.set_default_timeout(8000)
    page.route('**/*',route)
    page.goto('http://dialog.test/',wait_until='domcontentloaded')
    page.wait_for_function('MEM.ready')
    page.wait_for_function("getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()==='#2fb5a8'")
    page.wait_for_timeout(600)
    assert theme_requests and theme_requests[-1]['palette']['accent']=='#2fb5a8' and theme_requests[-1]['zoom']==0.85,theme_requests
    assert not page.evaluate('!!window.pywebview?.api')
    print('Startup theme without bridge: night/85%',flush=True)
    print('UI initialized',flush=True)
    page.evaluate("""() => {window.paletteCalls=[];window.pywebview={api:{set_dialog_theme:(colors,zoom)=>{paletteCalls.push({colors,zoom});return Promise.resolve({ok:true});}}};document.documentElement.dataset.theme='night';syncNativeDialogTheme();window.answer=null;askYes('Сохранить изменения?','Сохранить','Проект').then(x=>window.answer=x)}""")
    expect(page.locator('dialog.workspace-question')).to_be_visible()
    print('dialog visible',flush=True)
    assert page.evaluate('paletteCalls.at(-1).colors.accent')=='#2fb5a8'
    expect(page.locator('dialog.workspace-question [data-n]')).to_be_focused()
    page.keyboard.press('Escape')
    page.wait_for_function('window.answer===false')
    expect(page.locator('dialog.workspace-question')).to_have_count(0)
    page.evaluate("window.answer=null;askYes('Сохранить изменения?','Сохранить','Проект').then(x=>window.answer=x);undefined")
    page.locator('dialog.workspace-question [data-y]').click()
    page.wait_for_function('window.answer===true')
    page.evaluate("window.answer=null;const d=document.createElement('dialog');d.id='parentTest';d.textContent='Основной диалог';document.body.append(d);d.showModal();askYes('Заменить?','Заменить').then(x=>window.answer=x);undefined")
    page.locator('dialog.workspace-question [data-n]').click()
    page.wait_for_function('window.answer===false')
    expect(page.locator('#parentTest')).to_be_visible()
    page.evaluate("$('#parentTest').close();$('#parentTest').remove();window.answer=null;askText('Полный путь','G:/Models','Папка','Сохранить').then(x=>window.answer=x);undefined")
    page.locator('dialog.workspace-question input').fill('D:/Models')
    page.locator('dialog.workspace-question [data-y]').click()
    page.wait_for_function("window.answer==='D:/Models'")
    # Check actual rendered update banners and the right-hand library tab in
    # both light themes and all dark themes; never install an update.
    page.evaluate("goTo('video');$('#view-video')._showStudioEditor()")
    tab=page.locator('#libTray .lt-tab')
    expect(tab).to_be_visible()
    def contrast(locator):
        return locator.evaluate("""el=>{const s=getComputedStyle(el),rgb=v=>v.match(/[\d.]+/g).slice(0,3).map(Number),lum=c=>c.map(x=>{x/=255;return x<=0.04045?x/12.92:((x+0.055)/1.055)**2.4}).reduce((a,x,i)=>a+x*[0.2126,0.7152,0.0722][i],0),a=lum(rgb(s.color)),b=lum(rgb(s.backgroundColor));return (Math.max(a,b)+0.05)/(Math.min(a,b)+0.05)}""")
    for theme in ('light','gray','graphite','night','forest',''):
        page.locator('#themes [data-t="'+theme+'"]').click()
        assert contrast(tab)>=4.5,(theme,'library',contrast(tab))
        for answer in ({'available':False,'current':'2.9'},{'available':True,'can_update':True,'version':'3.0','current':'2.9'},{'failed':'test'}):
            update_reply.clear();update_reply.update(answer)
            page.locator('#appUpd').click()
            expected='Вышла версия' if answer.get('available') else 'Не удалось проверить обновления' if answer.get('failed') else 'У вас последняя версия'
            banner=page.locator('.upd')
            expect(banner).to_contain_text(expected)
            expect(banner).to_be_visible()
            assert contrast(banner)>=4.5,(theme,'update',contrast(banner))
            banner.locator('[data-a="later"]').click()
            expect(banner).to_be_hidden()
        print('Contrast OK:',theme or 'default',flush=True)
    assert not errors,errors
    browser.close()
print('PASS: web theme, cancel/Escape, confirm, nested modal, path input')
