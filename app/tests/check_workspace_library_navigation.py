"""Project library navigation in an isolated browser, without the live application or GPU."""
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

html = (Path(__file__).parents[1] / 'ui/index.html').read_text(encoding='utf-8')
navigation = html[html.index("$$('.nav[data-view]').forEach(b => b.onclick"):
                  html.index('/* ---------- resolution / duration math')]
context = html[html.index('function openWorkspaceLibrary('):html.index('function mountVideoSettings(')]
picker = html[html.index("  const projectSelect = $('#libProject'), projects = new Map();"):
              html.index('  renderLibraryFolder();', html.index('function renderLib()'))]
match = html[html.index('const libMatch ='):html.index('let workflowLibraryRevision =')]

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content('''<button class="nav" data-view="long">Studio</button>
        <button class="nav" data-view="video">Video</button>
        <button class="nav" data-view="presets">Home</button>
        <button class="nav" data-view="library">Library</button>
        <section class="view active" id="view-long"></section>
        <section class="view" id="view-video"></section>
        <section class="view" id="view-presets"></section>
        <section class="view" id="view-library"></section>
        <div id="libFilter"><button class="chip" data-f="all"></button></div>
        <select id="libProject"></select>''')
    page.add_script_tag(content='''
        const $ = (s, root = document) => root.querySelector(s);
        const $$ = (s, root = document) => [...root.querySelectorAll(s)];
        let LIB = [], workspaceLibraryProjects = [], libProject = '', currentLibProject = null, libReturnView = '', libReturnLtxMode = '', libReturnCloud = false, libFilter = 'all';
        const RHV = {on:false}, RHL = {on:false}, RHI = {on:false};
        function goTo(view) { $(`.nav[data-view="${view}"]`).click(); }
        function setLibraryProject(id) { libProject = id; renderLib(); }
        function loadWorkspaceLibraryProjects() {}
        function renderLib() { ''' + picker + ''' }
        ''' + context + navigation + match)
    page.evaluate("$('#view-long')._studioProject = {id:'intro', name:'Видеозаставка'}")
    page.get_by_text('Library', exact=True).click()
    expect(page.locator('#libProject')).to_have_value('intro')
    expect(page.locator('#libProject option:checked')).to_have_text('Видеозаставка')
    assert page.evaluate('libReturnView') == 'long'
    assert page.evaluate('currentLibProject.id') == 'intro'
    # Entering an already open library preserves an explicit 'All results' selection.
    page.evaluate("setLibraryProject('')")
    page.get_by_text('Library', exact=True).click()
    expect(page.locator('#libProject')).to_have_value('')
    # Entering from the studio selects its project again, even with no generated results.
    page.get_by_text('Studio', exact=True).click()
    page.get_by_text('Library', exact=True).click()
    expect(page.locator('#libProject')).to_have_value('intro')
    # A different workspace selects its own project, not the old studio's.
    page.evaluate("$('#view-video')._studioProject = {id:'second', name:'Second'}")
    page.get_by_text('Video', exact=True).click()
    page.get_by_text('Library', exact=True).click()
    expect(page.locator('#libProject')).to_have_value('second')
    # The projects screen and unrelated pages open the complete library.
    page.get_by_text('Studio', exact=True).click()
    page.evaluate("$('#view-long').classList.add('studio-starting')")
    page.get_by_text('Library', exact=True).click()
    expect(page.locator('#libProject')).to_have_value('')
    page.get_by_text('Home', exact=True).click()
    page.get_by_text('Library', exact=True).click()
    expect(page.locator('#libProject')).to_have_value('')
    # The dedicated 'Project library' route still works.
    page.evaluate("openWorkspaceLibrary({id:'intro', name:'Видеозаставка'}, 'long')")
    expect(page.locator('#libProject')).to_have_value('intro')
    # All video and image workspaces share the same project-aware navigation.
    for mode in ['lipsync', 'refs', 'actor', 'swap', 'action', 'actionsc', 'clip', 'accelerated',
                 'rhlong', 'rhclip', 'rhrefs', 'rhaction', 'rhactionsc', 'krea', 'qwen', 'inpaint', 'ltx']:
        page.evaluate('''mode => {
            const nav = document.createElement('button'); nav.className = 'nav'; nav.dataset.view = mode;
            const view = document.createElement('section'); view.className = 'view'; view.id = 'view-' + mode;
            view._studioProject = {id: mode, name: mode + ' project'};
            document.body.append(nav, view);
        }''', mode)
        page.add_script_tag(content=navigation)
        page.evaluate('mode => goTo(mode)', mode)
        page.get_by_text('Library', exact=True).click()
        expect(page.locator('#libProject')).to_have_value(mode)
    assert page.evaluate('libReturnLtxMode') == 'i2v'
    page.evaluate("$('#view-ltx')._ltxVariant='ingredients'; setWorkspaceLibrary({id:'refs',name:'Refs'},'ltx')")
    assert page.evaluate('libReturnLtxMode') == 'ingredients'
    page.evaluate("workspaceLibraryProjects = [{id:'savedEmpty', name:'Saved empty project'}]; renderLib()")
    expect(page.locator('#libProject option[value="savedEmpty"]')).to_have_text('Saved empty project')
    for filter_name in ['all', 'images', 'videos', 'fav', 'trash']:
        page.evaluate('''filter => {
            libFilter = filter; libProject = 'intro';
            LIB = [
                {id:'own', studio_project:{id:'intro'}, kind:filter === 'images' ? 'image' : 'video', fav:true, trashed:filter === 'trash'},
                {id:'other', studio_project:{id:'second'}, kind:'image', fav:true, trashed:filter === 'trash'},
                {id:'general', kind:'video', fav:true, trashed:filter === 'trash'}
            ];
        }''', filter_name)
        assert page.evaluate('LIB.filter(libMatch).map(x => x.id)') == ['own']
    browser.close()
print('PASS: all video/image workspaces, active/empty/saved projects, switching projects, repeated library click, projects screen, global and dedicated library.')
