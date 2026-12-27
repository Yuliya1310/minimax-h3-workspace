"""Full montage vs selected clip upscale: isolated browser, mocked API/queue."""
from pathlib import Path
import subprocess
from playwright.sync_api import sync_playwright, expect
ui = Path(__file__).parents[1] / 'ui'
video = subprocess.run([str(ui.parent/'bin/ffmpeg.exe'), '-v','error','-f','lavfi','-i','color=c=blue:s=64x48:r=24','-t','0.5','-an','-c:v','libx264','-pix_fmt','yuv420p','-movflags','frag_keyframe+empty_moov','-f','mp4','pipe:1'],capture_output=True,check=True).stdout

def item(id,mode='montage',src=None,project=None):
    x={'id':id,'kind':'video','mode':mode,'url':'/sample-'+id+'.mp4','res':'64×48','len':0.5,'prompt':id,'date':'2026-12-24T17:00:00Z'}
    if src: x['src']=src
    if project: x['studio_project']={'id':project,'name':project,'workspace':'long'}
    return x
initial=[item('joined'),item('clip-a','video'),item('clip-b','video'),item('other','montage',project='other-project')]
submitted=[]; errors=[]; joins=[]; interrupts=[]
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    page=browser.new_page(viewport={'width':1600,'height':1000});page.set_default_timeout(12000)
    page.on('pageerror',lambda e:errors.append(e.stack))
    def route(r):
        u=r.request.url
        if '/sample-' in u:r.fulfill(body=video,content_type='video/mp4')
        elif u.endswith('/ui/accelerated.js'):r.fulfill(body=(ui/'accelerated.js').read_text(encoding='utf8'),content_type='text/javascript')
        elif u.endswith('/api/upscale'):
            submitted.append(r.request.post_data_json);r.fulfill(json={'prompt_id':'test-'+str(len(submitted))})
        elif u.endswith('/api/ffmpeg'):r.fulfill(json={'ok':True})
        elif u.endswith('/api/montage_ff'):
            joins.append(r.request.post_data);r.fulfill(json={'prompt_id':'batch-join'})
        elif u.endswith('/api/interrupt'):
            interrupts.append(r.request.post_data_json);r.fulfill(json={'ok':True})
        elif '/api/library' in u:r.fulfill(json=initial)
        elif '/api/status' in u:r.fulfill(json={'online':True,'engine':'external','models':[],'modes':['upscale','relayvsr','video'],'comfy_version':'0.45.0','vram_total':17179869184,'setup_done':True,'configured':True})
        elif '/api/dlss_check' in u:r.fulfill(json={'video':True,'image':True})
        elif '/api/llmapi' in u:r.fulfill(json={'services':{'openrouter':{'title':'Test','keyurl':'','model':''}},'profiles':[]})
        elif any(x in u for x in ['/api/refmodes','/api/results/projects','/api/reflab/runs','/api/long/project?list']):r.fulfill(json=[])
        elif '/api/reflab/presets' in u:r.fulfill(json={'types':{},'presets':{'character':{},'object':{},'location':{}},'mine':[]})
        elif '/api/' in u:r.fulfill(json={})
        elif '/ui/' in u:r.fulfill(status=404,body='')
        else:r.fulfill(body=(ui/'index.html').read_text(encoding='utf8'),content_type='text/html')
    page.route('**/*',route)
    page.add_init_script("""if (!localStorage.getItem('h3-montage-test')) {localStorage.setItem('h3-montage-test','1');localStorage.setItem('h3-mt-pipe',JSON.stringify({steps:{},joined:{id:'joined',key:'old'}})); localStorage.setItem('h3-mt-pool',JSON.stringify(['clip-a','clip-b']));localStorage.setItem('h3-mt-state',JSON.stringify({ids:['clip-a','clip-b'],cuts:[0.3,0.4],starts:[0.1,0],looks:[null,null],mute:[true,false]}));}""")
    page.goto('http://montage-upscale.test/',wait_until='domcontentloaded');page.wait_for_timeout(3500)
    assert not errors,errors
    page.evaluate("goTo('montage');mtRestoreResult()")
    root=page.locator('#view-montage'); actions=root.locator('.mt-result-actions'); dlg=page.locator('#upMenu')
    expect(root.locator('.mt-res')).to_have_attribute('src','/sample-joined.mp4')
    expect(root.locator('#mtFullUp')).to_be_visible()
    root.locator('#mtFullUp').click();expect(dlg).to_be_visible();expect(dlg.locator('h3')).to_have_text('Увеличить весь готовый ролик')
    expect(dlg.locator('[data-t=relay]')).to_be_visible();expect(dlg.locator('[data-t=seed]')).to_be_visible();expect(dlg.locator('[data-t=dlss]')).to_be_visible()
    dlg.locator('[data-t=seed]').click();dlg.locator('[data-p=seed] .up-s[data-k="1.5"]').click();expect(dlg).to_be_hidden()
    expect(root.locator('#mtFullUp')).to_be_disabled();assert submitted[-1]['id']=='joined' and submitted[-1]['scale']=='1.5',submitted
    def event(typ,**extra):
        m={'type':typ,'prompt_id':'test-'+str(len(submitted)),**extra};page.evaluate('(m)=>{qHandle(m);promptHandlers.get(m.prompt_id)?.(m)}',m)
    result=item('joined-up','upscale','joined');initial.append(result);event('done',item=result)
    expect(root.locator('.mt-res')).to_have_attribute('src','/sample-joined-up.mp4');expect(root.locator('#mtSave')).to_be_visible();expect(root.locator('#mtOriginal')).to_be_visible()
    root.locator('#mtOriginal').click();expect(root.locator('.mt-res')).to_have_attribute('src','/sample-joined.mp4')
    root.locator('#mtUpscaled').click();expect(root.locator('.mt-res')).to_have_attribute('src','/sample-joined-up.mp4')
    root.locator('.mt-tabs [data-pv=seq]').click();expect(actions).to_be_hidden();expect(root.locator('.mt-item')).to_have_count(2)
    root.locator('.mt-item').first.click();root.locator('.mt-up-selected').click();expect(dlg.locator('h3')).to_have_text('Увеличить видео')
    dlg.locator('[data-e=relay]').click();expect(dlg).to_be_hidden();assert submitted[-1]['id']=='clip-a' and submitted[-1]['engine']=='relay',submitted
    event('error',message='test failure');expect(root.locator('.mt-item')).to_have_count(2)
    root.locator('.mt-tabs [data-pv=res]').click();root.locator('#mtOriginal').click();root.locator('#mtFullUp').click();dlg.locator('[data-e=relay]').click();expect(dlg).to_be_hidden();assert submitted[-1]['id']=='joined' and submitted[-1]['engine']=='relay'
    event('error',message='test failure');expect(root.locator('#mtFullUp')).to_be_enabled();expect(root.locator('.mt-res')).to_have_attribute('src','/sample-joined.mp4')
    page.reload(wait_until='domcontentloaded');page.wait_for_timeout(3500);page.evaluate("goTo('montage');mtRestoreResult()")
    expect(root.locator('.mt-res')).to_have_attribute('src','/sample-joined-up.mp4')
    page.evaluate("montageSetProject({id:'other-project',name:'Other'})");expect(actions).to_be_hidden()
    page.evaluate('montageSetProject(null)');expect(root.locator('.mt-res')).to_have_attribute('src','/sample-joined-up.mp4')
    # Three clearly separate actions; none of the upscale controls is in color correction.
    expect(root.locator('.mt-up-grid .btn')).to_have_count(3)
    expect(root.locator('.mt-props .mt-upgo,.mt-props .mt-up-selected,.mt-props .mt-iup')).to_have_count(0)
    # Batch processes one clip at a time, with the exact chosen settings.
    root.locator('.mt-upgo').click();expect(dlg.locator('h3')).to_have_text('Увеличить все клипы по очереди')
    dlg.locator('[data-t=seed]').click();dlg.locator('[data-p=seed] .up-s[data-k="1.5"]').click();expect(dlg).to_be_hidden()
    page.wait_for_timeout(300);assert submitted[-1]['id']=='clip-a' and submitted[-1]['scale']=='1.5';n=len(submitted)
    page.wait_for_timeout(250);assert len(submitted)==n,'submitted multiple simultaneous clips'
    first=item('clip-a-up','upscale','clip-a');first['res']='96×72';initial.append(first);event('done',item=first)
    page.wait_for_timeout(650);assert len(submitted)==n+1 and submitted[-1]['id']=='clip-b',submitted
    # Stop during second clip: first stays saved and resume skips it.
    root.locator('.mt-upgo').click();assert interrupts[-1]['prompt_id']=='test-'+str(len(submitted));event('interrupted')
    expect(root.locator('.mt-status')).to_contain_text('Готово 1 из 2 клипов')
    expect(root.locator('.mt-upgo')).to_be_enabled()
    root.locator('.mt-upgo').click();dlg.locator('[data-t=seed]').click();dlg.locator('[data-p=seed] .up-s[data-k="1.5"]').click();expect(dlg).to_be_hidden()
    page.wait_for_timeout(300);assert len(submitted)==n+2 and submitted[-1]['id']=='clip-b',submitted
    second=item('clip-b-up','upscale','clip-b');second['res']='96×72';initial.append(second);event('done',item=second)
    page.wait_for_timeout(650);assert len(joins)==1,joins
    for key in ('["clip-a-up","clip-b-up"]','[0.3,0.4]','[0.1,0]','[true,false]'): assert key in joins[0],(key,joins[0])
    # Even if the automatic join fails, the timeline already contains the enlarged clips.
    assert page.evaluate("JSON.parse(localStorage.getItem('h3-mt-state')).ids")==['clip-a-up','clip-b-up']
    batch=item('joined-batch');initial.append(batch);page.evaluate('(m)=>{qHandle(m);promptHandlers.get(m.prompt_id)?.(m)}',{'type':'done','prompt_id':'batch-join','item':batch})
    expect(root.locator('.mt-res')).to_have_attribute('src','/sample-joined-batch.mp4');expect(root.locator('.mt-item')).to_have_count(2)
    assert page.evaluate("JSON.parse(localStorage.getItem('h3-mt-state')).ids")==['clip-a-up','clip-b-up']
    expect(root.locator('.mt-item video').first).to_have_attribute('src','/sample-clip-a-up.mp4#t=0.60')
    expect(root.locator('.mt-item .mt-ok')).to_have_count(2)
    # Normal export after batch must use the actual enlarged media, not the originals.
    root.locator('.mt-go').click();expect(page.locator('#mtSaveDlg')).to_be_visible()
    page.locator('#mtSaveDlg [data-y]').click();page.wait_for_timeout(400)
    assert len(joins)==2 and '["clip-a-up","clip-b-up"]' in joins[-1],joins
    assert '[0.3,0.4]' in joins[-1] and '[0.1,0]' in joins[-1] and '[true,false]' in joins[-1]
    next_batch=item('joined-saved');initial.append(next_batch);page.evaluate('(m)=>{qHandle(m);promptHandlers.get(m.prompt_id)?.(m)}',{'type':'done','prompt_id':'batch-join','item':next_batch})
    expect(root.locator('.mt-res')).to_have_attribute('src','/sample-joined-saved.mp4')
    page.reload(wait_until='domcontentloaded');page.wait_for_timeout(3500);page.evaluate("goTo('montage');mtRestoreResult()")
    expect(root.locator('.mt-item video').first).to_have_attribute('src','/sample-clip-a-up.mp4#t=0.60')
    expect(root.locator('.mt-item .mt-ok')).to_have_count(2)
    # Recover already-generated files from an old build, no new upscale job.
    page.evaluate("""() => {let st=JSON.parse(localStorage.getItem('h3-mt-state'));st.ids=['clip-a','clip-b'];localStorage.setItem('h3-mt-state',JSON.stringify(st));let pipe=JSON.parse(localStorage.getItem('h3-mt-pipe'));delete pipe.applied;localStorage.setItem('h3-mt-pipe',JSON.stringify(pipe));}""")
    page.reload(wait_until='domcontentloaded');page.wait_for_timeout(3500);page.evaluate("goTo('montage');mtRestoreResult()")
    expect(root.locator('#mtApplyUpscaled')).to_be_visible()
    count=len(submitted);root.locator('#mtApplyUpscaled').click()
    expect(root.locator('.mt-item video').first).to_have_attribute('src','/sample-clip-a-up.mp4#t=0.60')
    expect(root.locator('#mtApplyUpscaled')).to_be_hidden()
    assert len(submitted)==count

    # Alternate models are really passed through when chosen for the batch; they do not reuse a SeedVR2 cache.
    for engine in ('relay','dlss'):
        root.locator('.mt-upgo').click();expect(dlg).to_be_visible();dlg.locator('[data-t='+engine+']').click();dlg.locator('[data-e='+engine+']').click();expect(dlg).to_be_hidden();page.wait_for_timeout(300)
        assert submitted[-1]['id']=='clip-a-up' and submitted[-1]['engine']==engine,submitted[-1]
        if engine=='dlss':assert submitted[-1]['dlss']['upscaling_mode']=='1.5x (Quality)'
        event('error',message='test error');expect(root.locator('.mt-upgo')).to_be_enabled()
    # Snapshot the separate three-button block at a narrow central column.
    page.set_viewport_size({'width':1280,'height':900});root.locator('.mt-up-actions').scroll_into_view_if_needed();root.locator('.mt-up-actions').screenshot(path=str(ui.parent/'build/work/montage-upscale-ui.png'))
    assert not errors,errors
    browser.close()
print('PASS: three upscale choices, isolated controls, original retained, batch sequential/stop/resume, trims/mute, project isolation')
