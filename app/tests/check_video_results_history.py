"""Video result retention and thumbnail history, with silent synthetic media and mocked job events."""
from pathlib import Path
import io,subprocess
from PIL import Image
from playwright.sync_api import sync_playwright,expect
ui=Path(__file__).parents[1]/'ui'
video=subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-f','lavfi','-i','color=c=blue:s=96x160:r=24','-t','0.5','-an','-c:v','libx264','-pix_fmt','yuv420p','-movflags','frag_keyframe+empty_moov','-f','mp4','pipe:1'],capture_output=True,check=True).stdout
b=io.BytesIO();Image.new('RGB',(96,160),'blue').save(b,'JPEG');thumb=b.getvalue()
def row(id,mode,project=None,seed=1):
    result={'id':id,'mode':mode,'url':'/sample-video-'+id+'.mp4','seed':seed,'res':'96×160','len':0.5,'date':'2026-12-24T17:42:00Z','prompt':'test'}
    if project:result['studio_project']={'id':project,'name':project,'workspace':mode}
    return result
initial=[{**row('ltx-one','ltx',seed=405595557936283),'ltx':{'variant':'i2v'}},{**row('ltx-two','ltx',seed=405595557936283),'ltx':{'variant':'i2v'}},row('old-a','accelerated',seed=1096270018962828),row('old-v','video',seed=910179314836199),row('own-a','accelerated','projectA'),row('own-v','video','projectA'),{**row('trash-a','accelerated'),'trashed':True},{**row('gone-a','accelerated'),'missing':True}]
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    page=browser.new_page(viewport={'width':1600,'height':1000});page.set_default_timeout(10000)
    errors=[];submitted=[];interrupts=[];forms=[]
    page.on('pageerror',lambda e:errors.append(e.stack))
    def route(r):
        url=r.request.url
        if '/sample-video-' in url:r.fulfill(body=video,content_type='video/mp4',headers={'Accept-Ranges':'bytes'})
        elif '/api/thumb/' in url:r.fulfill(body=thumb,content_type='image/jpeg')
        elif url.split("?")[0].endswith(("/ui/accelerated.js","/ui/ltx.js")):r.fulfill(body=(ui/url.split("?")[0].rsplit("/",1)[-1]).read_text(encoding="utf8"),content_type="text/javascript")
        elif "/api/ltx/status?" in url:r.fulfill(json={"local":True,"ready":True,"files":[],"missing_nodes":[],"sage_available":True,"kitchen_available":True})
        elif '/api/generate/' in url:
            submitted.append(url);forms.append((r.request.post_data_buffer or b'').decode('utf-8','replace'));r.fulfill(json={'prompt_id':'test-'+str(len(submitted))})
        elif '/api/accelerated/status?' in url:r.fulfill(json={'local':True,'ready':True,'installing':False,'models':[{'id':'singularity','title':'Singularity'}],'files':[],'nodes':[],'missing_nodes':[],'sol':True})
        elif '/api/interrupt' in url:interrupts.append(r.request.post_data_json);r.fulfill(json={'ok':True})
        elif '/api/library' in url:r.fulfill(json=initial)
        elif '/api/status' in url:r.fulfill(json={'online':True,'engine':'external','models':[],'modes':['accelerated','video'],'setup_done':True,'configured':True})
        elif '/api/llmapi' in url:r.fulfill(json={'services':{'openrouter':{'title':'Test','keyurl':'','model':''}},'profiles':[]})
        elif any(x in url for x in ['/api/refmodes','/api/results/projects','/api/reflab/runs','/api/long/project?list']):r.fulfill(json=[])
        elif '/api/reflab/presets' in url:r.fulfill(json={'types':{},'presets':{'character':{},'object':{},'location':{}},'mine':[]})
        elif '/api/' in url:r.fulfill(json={})
        elif '/ui/' in url:r.fulfill(status=404,body='')
        else:r.fulfill(body=(ui/'index.html').read_text(encoding='utf8'),content_type='text/html')
    page.route('**/*',route);page.goto('http://video-history.test/',wait_until='domcontentloaded');page.wait_for_timeout(3500)
    assert not errors,errors
    page.evaluate("goTo('accelerated');$('#view-accelerated')._showStudioEditor()")
    root=page.locator('#view-accelerated');panel=root.locator('#acPreview')
    expect(panel.locator('.result')).to_be_visible()
    expect(panel.locator('.result')).to_have_attribute('src','/sample-video-old-a.mp4')
    expect(panel.locator('.video-history-thumb')).to_have_count(1)
    page.wait_for_function("$('#acPreview .result').readyState>=1")
    panel.locator('#keepSeed').click()
    expect(root.locator('.seed-seg [data-sf="1"]')).to_have_class('on')
    expect(root.locator('.seed-in')).to_be_visible()
    expect(root.locator('.seed-in')).to_have_value('1096270018962828')
    root.locator('#acPrompt').fill('Test accelerated');panel.locator('.go').click()
    expect(panel.locator('.stop')).to_be_visible()
    def event(typ,**extra):
        arg={'type':typ,'prompt_id':'test-'+str(len(submitted)),**extra}
        page.evaluate('(m)=>{qHandle(m);promptHandlers.get(m.prompt_id)?.(m)}',arg)
    event('stage',stage='sample',step=1,max=2)
    expect(panel.locator('.pbox')).to_be_visible()
    panel.locator('.video-history-thumb[data-id=old-a]').click()
    expect(page.locator('#viewer')).to_be_visible()
    page.keyboard.press('Escape');expect(panel.locator('.stop')).to_be_visible()
    event('done',item=row('new-a','accelerated',seed=321))
    expect(panel.locator('.result')).to_have_attribute('src','/sample-video-new-a.mp4')
    expect(panel.locator('.result')).to_be_visible()
    expect(panel.locator('.video-history-thumb')).to_have_count(2)
    # The original regression: ordinary prompt/parameter refresh used to call resetFrame.
    root.locator('#acPrompt').fill('Changed future prompt')
    page.wait_for_timeout(1000)
    expect(panel.locator('.result')).to_be_visible()
    expect(panel.locator('.result')).to_have_attribute('src','/sample-video-new-a.mp4')
    expect(panel.locator('.res')).to_be_hidden()
    panel.locator('.video-history-thumb[data-id=old-a]').click()
    expect(panel.locator('.result')).to_have_attribute('src','/sample-video-old-a.mp4')
    expect(panel.locator('.status')).to_contain_text('Seed')
    # Switch projects: unrelated results never bleed into the selected project.
    page.evaluate("setVideoProject($('#view-accelerated'),{id:'projectA',name:'A',folder:'A'});")
    expect(panel.locator('.video-history-thumb')).to_have_count(1)
    expect(panel.locator('.result')).to_have_attribute('src','/sample-video-own-a.mp4')
    page.evaluate("setVideoProject($('#view-accelerated'),null)")
    expect(panel.locator('.video-history-thumb')).to_have_count(2)
    # Ordinary video uses the same player, but independent history.
    page.evaluate("goTo('video');$('#view-video')._showStudioEditor()")
    v=page.locator('#view-video #vPreview')
    expect(v.locator('.video-history-thumb')).to_have_count(1)
    expect(v.locator('.result')).to_have_attribute('src','/sample-video-old-v.mp4')
    v.locator('#keepSeed').click()
    expect(page.locator('#view-video .seed-in')).to_be_visible()
    expect(page.locator('#view-video .seed-in')).to_have_value('910179314836199')
    page.locator('#vPrompt').fill('Test ordinary video');v.locator('.go').click()
    expect(v.locator('.stop')).to_be_visible()
    event('done',item=row('new-v','video',seed=456))
    expect(v.locator('.result')).to_have_attribute('src','/sample-video-new-v.mp4')
    page.locator('#vPrompt').fill('Next ordinary video')
    page.evaluate('vPrev();vPrev();renderLib()')
    expect(v.locator('.result')).to_be_visible()
    expect(v.locator('.result')).to_have_attribute('src','/sample-video-new-v.mp4')
    expect(v.locator('.video-history-thumb')).to_have_count(2)
    # LTX hide controls are local to the thumbnail gallery, not library deletion.
    page.evaluate("goTo('ltx-i2v')")
    ltx=page.locator('#view-ltx #ltxPreview')
    expect(ltx.locator('.video-history-thumb')).to_have_count(2)
    ltx.locator('#keepSeed').click()
    expect(page.locator('#ltxSeed')).to_be_visible()
    expect(page.locator('#ltxSeed')).to_have_value('405595557936283')
    expect(page.locator('[data-ltx-seed="1"]')).to_have_attribute('aria-pressed','true')
    assert ltx.locator('.summary').bounding_box()['height']<75
    assert ltx.locator('.sum').first.bounding_box()['height']<45
    assert ltx.locator('.go').bounding_box()['height']<48
    ltx.locator('.video-history-entry').filter(has=page.locator('[data-id="ltx-one"]')).hover()
    ltx.locator('[data-dismiss-video="ltx-one"]').click()
    expect(ltx.locator('.video-history-thumb')).to_have_count(1)
    assert page.evaluate("LIB.some(x=>x.id==='ltx-one'&&!x.trashed)")
    page.evaluate("renderLib();$('#view-ltx')._refreshVideoResults()")
    expect(ltx.locator('.video-history-thumb')).to_have_count(1)
    # All thumbnail galleries use the shared non-destructive dismissal behavior.
    page.evaluate("goTo('video');$('#view-video')._showStudioEditor()")
    expect(v.locator('[data-dismiss-video]')).to_have_count(2)
    v.locator('[data-dismiss-video="old-v"]').click()
    expect(v.locator('.video-history-thumb')).to_have_count(1)
    assert page.evaluate("LIB.some(x=>x.id==='old-v'&&!x.trashed)")
    page.evaluate("renderLib()")
    expect(v.locator('.video-history-thumb')).to_have_count(1)
    # Re-open the app/profile and show the last result of the relevant workspace.
    initial.insert(0,row('new-a','accelerated',seed=321));initial[0]['date']='2026-12-24T17:43:00Z'
    initial.insert(0,row('new-v','video',seed=456));initial[0]['date']='2026-12-24T17:43:00Z'
    page.reload(wait_until='domcontentloaded');page.wait_for_timeout(3500)
    page.evaluate("goTo('accelerated');$('#view-accelerated')._showStudioEditor()")
    expect(page.locator('#acPreview .result')).to_be_visible()
    expect(page.locator('#acPreview .result')).to_have_attribute('src','/sample-video-new-a.mp4')
    page.evaluate("goTo('ltx-i2v')")
    expect(ltx.locator('.video-history-thumb')).to_have_count(1)
    assert page.evaluate("LIB.some(x=>x.id==='ltx-one'&&!x.trashed)")
    # The shared preview responds to the slider in ordinary video, accelerated,
    # lipsync, other single-video modes, and long-form studio scene previews.
    initial_modes=['video','accelerated','lipsync','refs','actor','swap','action','long','clip','actionsc']
    for mode in initial_modes:
        page.evaluate("(m)=>{goTo(m);document.querySelector('#view-'+m)?._showStudioEditor?.()}",mode)
        r=page.locator('#view-'+mode)
        panel=r.locator('.video-preview-compact')
        expect(panel).to_be_visible()
        slider=panel.locator('.lip-scale input')
        expect(slider).to_be_visible()
        # Portrait history makes the proportional scaling especially visible.
        if mode=='video':
            expect(panel.locator('.video-history-thumb')).to_have_count(1)
        slider.fill('20')
        page.wait_for_timeout(350)
        h1=panel.locator('.frame').bounding_box()['height']
        slider.fill('60')
        page.wait_for_timeout(350)
        h2=panel.locator('.frame').bounding_box()['height']
        assert h2>=h1 and h2>50,(mode,h1,h2)
        assert panel.locator('.summary').bounding_box()['height']<100,mode
    assert 'name="seed"\r\n\r\n1096270018962828' in forms[0] and 'name="seed"\r\n\r\n910179314836199' in forms[1],forms
    assert len(submitted)==2,(submitted,errors)
    assert not errors,errors
    browser.close()
print('PASS: real playable synthetic video, retained result after settings changes, thumbnails, generation progress, project isolation, ordinary video and restart')
