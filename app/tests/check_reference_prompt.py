"""Real browser navigation and image prompt controls, mocked local inference."""
import base64
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
ui=Path(__file__).parents[1]/'ui'
png=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==")
submitted=[]
with sync_playwright() as p:
    b=p.chromium.launch(headless=True)
    page=b.new_page(viewport={'width':1920,'height':1080})
    page.set_default_timeout(8000)
    page.add_init_script("localStorage.setItem('h3-last-view','presets')")
    errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    def route(r):
        url=r.request.url
        if '/ui/' in url and url.rsplit('/',1)[-1] in ('ltx.js','accelerated.js'):
            r.fulfill(body=(ui/url.rsplit('/',1)[-1]).read_text(encoding='utf-8'),content_type='text/javascript')
        elif '/api/i2p/sources' in url:
            r.fulfill(json={'local':[{'id':'gemma4-12b','title':'Gemma 4 12B'},{'id':'qwen3vl-8b','title':'Qwen3-VL 8B'}],'api':[{'id':'test-api','name':'Test API','model':'vision-model','svc':'openrouter','url':''}],'current':'test-api','skills':[{'id':'hailuo-h3','title':'MiniMax H3 · видео','kind':'video','short':True},{'id':'ltx-2-5-director','title':'LTX 2.5 · видео','kind':'video','short':False},{'id':'krea-2','title':'Krea 2 · изображения','kind':'image','short':False},{'id':'my-skill','title':'Мой скилл','kind':'other','short':False}]})
        elif '/api/i2p/vision' in url:
            submitted.append(r.request.post_data_json)
            r.fulfill(json={'id':'test'})
        elif '/api/i2p/status' in url:
            models={k:dict(name='Qwen3-VL',gb=8.9,vram=10,folder='Qwen3-VL-4B-Instruct',ready=k=='std',path='G:/Comfy/models/VLM/Qwen3-VL-4B-Instruct',page='https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct') for k in ('std','light')}
            r.fulfill(json=dict(local=True,online=True,python=True,models=models,models_folder='G:/Comfy/models/VLM',managed=False,dl={}))
        elif '/api/i2p/run' in url:
            submitted.append(r.request.post_data_buffer)
            r.fulfill(json={'id':'test'})
        elif '/api/i2p/result' in url:r.fulfill(json={'state':'done','prompt':'A red square and blue circle.'})
        elif '/api/status' in url:r.fulfill(json={'online':True,'engine':'external','models':[],'modes':['qwen','ideogram','video','ltx'],'setup_done':True,'configured':True})
        elif '/api/' in url:
            if any(x in url for x in ['/api/library','/api/refmodes','/api/results/projects','/api/reflab/runs','/api/long/project?list']):r.fulfill(json=[])
            elif '/api/llmapi' in url:r.fulfill(json={'services':{'openrouter':{'title':'Test','keyurl':'','model':''}},'profiles':[]})
            elif '/api/reflab/presets' in url:r.fulfill(json={'types':{},'presets':{'character':{},'object':{},'location':{}},'mine':[]})
            else:r.fulfill(json={})
        elif '/ui/' in url:r.fulfill(status=404,body='')
        else:r.fulfill(body=(ui/'index.html').read_text(encoding='utf-8'),content_type='text/html')
    page.route('**/*',route)
    page.goto('http://refprompt.test',wait_until='domcontentloaded')
    page.wait_for_timeout(2500)
    page.evaluate("goTo('presets')")
    page.locator('#modeBar [data-dd=vid]').hover()
    expect(page.locator('#ddMenu [data-go=v2p]')).to_have_count(0)
    expect(page.locator('#ddMenu button').last).to_have_attribute('data-go','ltx')
    expect(page.locator('#ddMenu .dd-separator + [data-go=ltx]')).to_be_visible()
    page.locator('#modeBar [data-dd=refprompt]').hover()
    expect(page.locator('#ddMenu [data-go=v2p]')).to_be_visible()
    expect(page.locator('#ddMenu [data-go=i2p]')).to_be_visible()
    page.locator('#ddMenu [data-go=v2p]').click()
    expect(page.locator('#view-v2p')).to_have_class('view active')
    expect(page.locator('#view-v2p .v-to-studio')).to_be_visible()
    expect(page.locator('#view-v2p .v-to-studio')).to_have_text('Перенести в видеостудию')
    page.locator('#modeBar [data-dd=refprompt]').hover()
    page.locator('#ddMenu [data-go=i2p]').click()
    root=page.locator('#view-i2p')
    expect(root).to_have_class('view active')
    expect(root.locator('.ip-status')).to_have_text('✓ Модель готова')
    expect(root.locator('.ip-run')).to_be_disabled()
    root.locator('.ip-drop').click()
    expect(page.locator('#picSrc [data-s=lib]')).to_be_visible()
    expect(page.locator('#picSrc [data-s=pc]')).to_be_visible()
    with page.expect_file_chooser() as chooser:
        page.locator('#picSrc [data-s=pc]').click()
    chooser.value.set_files({'name':'test.png','mimeType':'image/png','buffer':png})
    expect(root.locator('.ip-preview')).to_be_visible()
    expect(root.locator('.ip-run')).to_be_enabled()
    expect(root.locator('.ip-universal')).to_be_visible()
    expect(root.locator('.ip-notes + .mic-ta')).to_be_visible()
    root.locator('.ip-skill').locator('..').locator('.studio-dd-btn').click()
    expect(root.locator('.ip-skill').locator('..').locator('[data-value=ltx-2-5-director]')).to_be_visible()
    root.locator('.ip-skill').locator('..').locator('[data-value=ltx-2-5-director]').click()
    expect(root.locator('.ip-universal')).to_be_hidden()
    expect(root.locator('.ip-notes-hint')).to_contain_text('первый кадр')
    root.locator('.ip-notes').fill('Плавный наезд камеры. Без музыки.')
    root.locator('.ip-run').click()
    expect(root.locator('.ip-out')).to_have_value('A red square and blue circle.')
    assert submitted and b'name="image"' in submitted[0] and b'name="language"' in submitted[0]
    assert b'name="skill"' in submitted[0] and b'ltx-2-5-director' in submitted[0] and b'name="notes"' in submitted[0] and 'Плавный наезд камеры'.encode() in submitted[0]
    root.locator('.ip-clear').click()
    expect(root.locator('.ip-out')).to_have_value('')
    root.locator('.ip-source').evaluate("(e)=>{e.value='local';e.dispatchEvent(new Event('change',{bubbles:true}));}")
    expect(root.locator('.ip-vision option[value=gemma4-12b]')).to_have_count(1)
    expect(root.locator('.ip-vision option[value=qwen3vl-8b]')).to_have_count(1)
    root.locator('.ip-vision').evaluate("(e)=>{e.value='gemma4-12b';e.dispatchEvent(new Event('change',{bubbles:true}));}")
    root.locator('.ip-run').click()
    expect(root.locator('.ip-out')).to_have_value('A red square and blue circle.')
    assert submitted[-1]['source']=='local' and submitted[-1]['local_model']=='gemma4-12b'
    assert submitted[-1]['skill']=='ltx-2-5-director' and submitted[-1]['notes']=='Плавный наезд камеры. Без музыки.'
    root.locator('.ip-source').evaluate("(e)=>{e.value='api';e.dispatchEvent(new Event('change',{bubbles:true}));}")
    expect(root.locator('.ip-vision option[value=test-api]')).to_have_count(1)
    root.locator('.ip-skill').locator('..').locator('.studio-dd-btn').click()
    root.locator('.ip-skill').locator('..').locator('[data-value=my-skill]').click()
    expect(root.locator('.ip-notes')).to_have_value('Плавный наезд камеры. Без музыки.')
    page.evaluate("window.confirmationText='';window.askYes=async(t)=>{window.confirmationText=t;return false}")

    before=len(submitted)
    root.locator('.ip-run').click()
    expect(root.locator('.ip-info')).to_have_text('Запрос отменён.')
    assert len(submitted)==before
    assert 'Мой скилл' in page.evaluate('window.confirmationText') and 'пожелания' in page.evaluate('window.confirmationText')
    page.evaluate("window.askYes=async()=>true")
    root.locator('.ip-run').click()
    expect(root.locator('.ip-info')).to_have_text('Промпт готов.')
    assert submitted[-1]['source']=='api' and submitted[-1]['confirmed_api'] and submitted[-1]['api_model']=='vision-model'
    assert submitted[-1]['skill']=='my-skill' and submitted[-1]['notes']=='Плавный наезд камеры. Без музыки.'
    root.locator('.ip-notes-clear').click()
    expect(root.locator('.ip-notes')).to_have_value('')
    root.locator('.ip-skill').locator('..').locator('.studio-dd-btn').click()
    root.locator('.ip-skill').locator('..').locator('[data-value=""]').click()
    expect(root.locator('.ip-universal')).to_be_visible()
    root.locator('.ip-remove').click()
    expect(root.locator('.ip-run')).to_be_disabled()
    print('PASS: top menu, video studio transfer retained, source chooser, image prompt request and clear.')
    print('JS errors:',errors[:10])
    assert not any('ip-' in e or 'studioDropdown' in e for e in errors),errors
    b.close()
