/* Independent accelerated generation page; shared Workspace controls and colours. */
(() => {
  const root = $('#view-accelerated'), key = 'h3-accelerated-v1';
  const MAX_DURATION = 30;
  const S = { aspect: '16:9', q: 'HD+', dur: 10, steps: 2, loop: false, attention: 'dense', model: 'singularity', sampler: 'custom', styles: true,
    loras: { realism: { on: false, v: .65 } }, len: () => S.dur };
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(key) || '{}'); } catch {}
  const fields = ['aspect', 'q', 'dur', 'steps', 'loop', 'seed', 'seedFixed', 'cw', 'ch', 'attention', 'manualSize', 'model', 'sampler', 'styles', 'picks', 'post'];
  for (const k of fields) if (saved[k] != null) S[k] = saved[k];
  if (saved.recipeVersion !== 2) Object.assign(S, {dur: 10, steps: 2, attention: 'dense', model: 'singularity', sampler: 'custom', styles: true, loop: false});
  if (!ASPECTS.some(x => x.id === S.aspect)) S.aspect = '16:9';
  if (!QUALITY_ALL.some(x => x.id === S.q)) S.q = 'HD+';
  S.steps = S.steps === 2 ? 2 : 4; S.dur = Math.min(MAX_DURATION, Math.max(3, +S.dur || 15));
  if (saved.recipeVersion === 2 && saved.realism) S.loras.realism = { on: !!saved.realism.on, v: Math.min(1, Math.max(0, +saved.realism.v || 0)) };
  if (!['custom', 'standard'].includes(S.sampler)) S.sampler = 'custom';
  if (!['dense', 'auto'].includes(S.attention)) S.attention = 'dense';
  $('#acPrompt').value = saved.prompt || '';
  root._studioProject = saved.project || null;
  let draftReady = false, restoring = false, saveRevision = 0, saveChain = Promise.resolve();
  let ready = false, report = null, checking = 0, busy = false, componentsManual = false;
  let cardRefs = null, agentBusy = false;
  S.picks = S.picks && typeof S.picks === 'object' ? S.picks : {};
  // own build: «Плавность» / «×2 RelayVSR» / «До 4K» after generation, as on the other video pages
  const fixPost = p => ({ smooth: ['x2', '60'].includes(p?.smooth) ? p.smooth : '', up: !!p?.up, k4: !!p?.k4,
    det: p?.det != null && Number.isFinite(+p.det) ? Math.min(100, Math.max(0, +p.det)) : 70 });
  S.post = fixPost(S.post);
  const query = () => ({ steps: S.steps, realism: S.loras.realism.on ? '1' : '0', model: S.model, sampler: S.sampler, styles: S.styles ? '1' : '0', picks: JSON.stringify(S.picks) });
  const isReference = () => S.model !== 'fl2va' && !S.model.toLowerCase().includes('fl2va');
  const persist = () => {
    const data = { prompt: $('#acPrompt').value, realism: S.loras.realism, recipeVersion: 2, project: root._studioProject, updatedAt: Date.now() };
    for (const k of fields) data[k] = S[k];
    try { localStorage.setItem(key, JSON.stringify(data)); } catch {}
    if (draftReady && !restoring) queueDraft(data);
  };
  const preview = previewPanel($('#acPreview'), S, {
    extraLabel: 'Шаги', extra: () => `${S.steps} · pi-H3`, passes: () => [S.steps],
    validate: () => agentBusy ? 'Дождитесь готового промпта или остановите агента' : !$('#acPrompt').value.trim() ? 'Напишите промпт' : busy ? 'Дождитесь установки компонентов' : !ready ? 'Откройте «Подготовка к работе» и проверьте компоненты' : isReference() ? cardRefs?.check() || '' : '',
    goLabel: () => 'Сгенерировать видео', target: () => $('#acFirst img'),
    real: { url: '/api/generate/accelerated?workspace=1', form: () => {
      const fd = new FormData();
      fd.append('prompt', isReference() ? cardRefs?.apply($('#acPrompt').value.trim()) || $('#acPrompt').value.trim() : $('#acPrompt').value.trim()); fd.append('aspect', S.aspect);
      fd.append('quality', S.q); fd.append('duration', S.dur); fd.append('steps', S.steps);
      fd.append('realism', S.loras.realism.on ? '1' : '0'); fd.append('strength', S.loras.realism.v);
      fd.append('attention', S.attention);
      fd.append('model', S.model); fd.append('sampler', S.sampler); fd.append('styles', S.styles ? '1' : '0');
      fd.append('picks', JSON.stringify(S.picks));
      seedForm(S, fd); sizeForm(S, fd);
      if (isReference()) {
        const files = [$('#acFirst')._file, $('#acRef2')._file].filter(Boolean).concat(cardRefs?.files() || []);
        files.forEach((file, i) => fd.append(i ? `ref${i + 1}` : 'first', file));
      } else if ($('#acFirst')._file) fd.append('first', $('#acFirst')._file);
      if (!isReference() && !S.loop && $('#acLast')._file) fd.append('last', $('#acLast')._file);
      if (!isReference() && S.loop && $('#acFirst')._file) fd.append('loop', '1');
      if (S.post.smooth) fd.append('smooth', S.post.smooth);
      if (S.post.up) { fd.append('upscale', 'relay'); fd.append('up_detail', String(S.post.det / 100)); if (S.post.k4) fd.append('to4k', '1'); }
      projectFields(fd, root._studioProject);
      return fd;
    } },
    meta: () => ({ mode: 'accelerated', prompt: $('#acPrompt').value.trim(), sub: `pi-H3 1.5 · ${S.steps} шага` }),
    onDone: item => { addToLib(item); persist(); },
  });
  const update = paramsCard($('#acParams'), S, { n: 3, duration: true, onChange: () => { paint(); },
    extraRow: `<div class="row"><div class="row-l">Режим генерации</div><div class="seg ac-steps" style="grid-template-columns:1fr 1fr"><button type="button" data-steps="2">2 шага<small>быстрее</small></button><button type="button" data-steps="4">4 шага<small>больше деталей</small></button></div><div class="hint" id="acRecipeHint"></div></div><details class="row" id="acAdvanced"><summary>Дополнительные настройки и сравнение</summary><div class="row"><div class="row-l">Способ генерации</div><div class="seg" style="grid-template-columns:1fr 1fr"><button type="button" data-sampler="custom">По настройкам Kijai<small>сигмы для выбранной LoRA</small></button><button type="button" data-sampler="standard">Обычный KSampler<small>Euler · simple · CFG 1</small></button></div></div><div class="row"><div class="row-l">Детали и освещение</div><div class="seg" style="grid-template-columns:1fr 1fr"><button type="button" data-styles="1">Как в workflow<small>LMS 0.35 · Afterlight 0.30</small></button><button type="button" data-styles="0">Выключено<small>только ускоряющая LoRA</small></button></div></div><div id="acLoras"></div></details>` });
  $('#acParams .card-h').after($('#acParams .ac-steps').closest('.row'));
  $('#acLoras').insertAdjacentHTML('afterend', '<div class="row"><div class="row-l">Ускорение attention</div><div class="seg ac-attention" style="grid-template-columns:1fr 1fr"><button type="button" data-attention="dense">Как в workflow<small>VEDA и Sol-Attn выключены</small></button><button type="button" data-attention="auto">Sol-Attn<small>отдельный вариант для теста</small></button></div><div class="hint" id="acAttentionHint">Проверяется при открытии раздела.</div></div>');
  $('#acAdvanced summary').textContent = 'Настройки изображения и скорости';
  $('[data-sampler="custom"]', root).innerHTML = 'Основной метод<small>начните с него</small>';
  $('[data-sampler="standard"]', root).innerHTML = 'Альтернативный метод<small>для сравнения результата</small>';
  $('[data-sampler="custom"]', root).closest('.row').insertAdjacentHTML('beforeend', '<div class="hint">Оба метода используют выбранные 2 или 4 шага, но рассчитывают видео по-разному. Менять метод необязательно. Для сравнения сохраните одинаковые промпт, изображения и Seed.</div>');
  $('[data-styles="1"]', root).innerHTML = 'Включена<small>детали и тёплый свет</small>';
  $('[data-styles="0"]', root).innerHTML = 'Выключена<small>без этой дополнительной обработки</small>';
  $('[data-styles="1"]', root).closest('.row').querySelector('.row-l').textContent = 'Дополнительная обработка изображения';
  $('[data-styles="1"]', root).closest('.row').insertAdjacentHTML('beforeend', '<div class="hint" id="acStylesHint"></div>');
  $('[data-attention="dense"]', root).innerHTML = 'Выключено<small>обычный расчёт</small>';
  $('[data-attention="auto"]', root).innerHTML = 'Включено<small>возможны изменения деталей</small>';
  $('.ac-attention', root).closest('.row').querySelector('.row-l').textContent = 'Дополнительное ускорение расчёта';
  const modelCard = document.createElement('details'); modelCard.className = 'card ac-preparation'; modelCard.id = 'acModelCard'; modelCard.open = true;
  modelCard.innerHTML = '<div class="card-h"><h3>Модель для быстрой генерации</h3></div><select id="acModel" style="width:100%;max-width:100%"><option value="singularity">Singularity V1.3 Pruned INT8 · как в workflow</option><option value="fl2va">MiniMax H3 FL2VA Pruned INT8</option></select><div class="hint" style="margin-top:10px">Выбор действует только в этом разделе. После ручного скачивания модели нажмите «Обновить список».</div><button type="button" class="btn mini" id="acRefreshModels" style="margin-top:10px">Обновить список</button><div class="hint" id="acModelHint" style="margin-top:10px"></div>';
  $('.col', root).prepend(modelCard);
  modelCard.querySelector('h3').textContent = 'Подготовка к работе';
  modelCard.querySelector('.card-h').append($('#acReadyLabel'));
  const heading = modelCard.querySelector('.card-h');
  const summary = document.createElement('summary'); summary.className = 'card-h'; summary.id = 'acToggleComponents';
  summary.innerHTML = heading.innerHTML + '<span class="ac-fold"><span>Свернуть</span><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="m6 9 6 6 6-6"/></svg></span>';
  heading.replaceWith(summary);
  summary.onclick = () => { componentsManual = true; };
  modelCard.addEventListener('toggle', () => {
    summary.setAttribute('aria-expanded', String(modelCard.open));
    $('.ac-fold span', summary).textContent = modelCard.open ? 'Свернуть' : 'Развернуть';
  });
  $('#acModel').insertAdjacentHTML('beforebegin', '<div class="row-l" style="margin-bottom:8px">Основная модель</div>');
  $('#acModelHint').hidden = true;
  $('#acDeps').className = ''; $('#acDeps').style.marginTop = '12px'; $('#acDeps').open = true;
  $('#acDeps > summary').hidden = true; modelCard.append($('#acDeps'));
  $('#acPrepare').textContent = 'Подготовить всё необходимое';
  $('#acModel').onchange = () => { S.model = $('#acModel').value; S.loop = false; paint(); check(); };
  $('#acRefreshModels').onclick = () => check();
  const secondRef = $('#acFirst').cloneNode(true); secondRef.id = 'acRef2';
  secondRef.querySelector('b').textContent = 'Референс 2'; secondRef.querySelector('.ph span').textContent = 'необязательно';
  secondRef.querySelector('.tag').textContent = 'Референс 2'; secondRef.querySelector('.x').setAttribute('aria-label', 'Убрать референс 2');
  $('#acLast').before(secondRef);
  const cardHost = document.createElement('div'); cardHost.id = 'acReferenceCards'; cardHost.style.marginTop = '14px';
  $('#acFrameHint').before(cardHost);
  cardRefs = rmSimple(cardHost, {key: 'accelerated', field: () => $('#acPrompt'),
    own: () => [$('#acFirst')._file, $('#acRef2')._file].filter(Boolean).length, max: 9, tags: true,
    onChange: () => { if (cardRefs) paint(); },
    hint: 'Фото персонажей из карточек. Всего до 9 изображений с учётом загруженных вручную. В промпте пишите @имя. Голоса карточек не передаются.'});
  if (!RMODE.loaded) RMODE.load().catch(() => {});
  root._promptReferenceImages = () => isReference()
    ? [$('#acFirst')._file, $('#acRef2')._file].filter(Boolean).concat(cardRefs.files())
    : [$('#acFirst')._file, $('#acLast')._file].filter(Boolean);
  root._promptReferenceCards = () => isReference() ? cardRefs.cards() : [];
  cardHost.insertAdjacentHTML('afterend', '<div class="hint" id="acReferenceSummary" role="status" style="margin-top:8px"></div>');
  const promptCard = $('#acPrompt').closest('.card');
  $('.card-h h3', promptCard).insertAdjacentHTML('afterend', `<button type="button" class="btn pri ac-agent" id="acAgent">${navIcon('agent')}<span>Агент MiniMax H3</span></button>`);
  $('#acPrompt').insertAdjacentHTML('beforebegin', '<div class="hint" style="margin-bottom:10px">Напишите идею или вставьте готовый текст. Нажмите «Агент MiniMax H3» — он оформит промпт под эту видеомодель, учтёт изображения и выбранных персонажей.</div>');
  promptCard.insertAdjacentHTML('beforeend', '<div class="hint" id="acAgentStatus" role="status" aria-live="polite" style="margin-top:10px"></div><div id="acAgentProgress" hidden style="display:flex;gap:10px;align-items:center;margin-top:8px"><progress max="1" value="0" style="flex:1;accent-color:var(--accent)"></progress><button type="button" class="btn mini" id="acAgentStop">■ Остановить</button></div><button type="button" class="btn mini" id="acAgentUndo" hidden style="margin-top:8px">↶ Вернуть мой текст</button><button type="button" class="btn mini" id="acAgentSetup" hidden style="margin-top:8px">Настроить агента в LLM</button>');
  let activeAgent = null;
  const editBox = document.createElement('div');
  editBox.className = 'ag-edit-box';
  editBox.style.cssText = 'margin:10px 0 0;padding-top:10px;border-top:1px dashed var(--line)';
  editBox.innerHTML = '<div class="hint" style="margin:0 0 6px">Внести изменения в промпт: напишите или скажите, что изменить или добавить. Агент обновит промпт выше, не запуская видео.</div>'
    + '<textarea class="ag-edit-in" id="acEditWish" rows="2" aria-label="Что изменить в промпте" style="width:100%;box-sizing:border-box" placeholder="Например: во втором шоте сделай крупный план и добавь дождь за окном"></textarea>'
    + '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px"><button type="button" class="btn" id="acEditApply"><span>✨ Внести изменения</span></button>'
    + '<button type="button" class="btn" id="acEditUndo" disabled>↶ Отменить</button><button type="button" class="btn" id="acEditRedo" disabled>↷ Вернуть</button></div>';
  $('#acAgentUndo').replaceWith(editBox);
  const acText = $('#acPrompt'), acWish = $('#acEditWish');
  const acUndo = [], acRedo = [];
  const paintHistory = () => {
    $('#acEditUndo').disabled = agentBusy || !acUndo.length;
    $('#acEditRedo').disabled = agentBusy || !acRedo.length;
  };
  const setAcPrompt = text => { acText.value = text; acText.dispatchEvent(new Event('input', {bubbles:true})); };
  function moveAcHistory(from, to, status) {
    if (agentBusy || !from.length) return;
    to.push(acText.value); setAcPrompt(from.pop()); paintHistory();
    $('#acAgentStatus').textContent = status;
  }
  $('#acEditUndo').onclick = () => moveAcHistory(acUndo, acRedo, 'Предыдущий промпт восстановлен.');
  $('#acEditRedo').onclick = () => moveAcHistory(acRedo, acUndo, 'Правка возвращена.');

  $('#acAgentSetup').onclick = () => $('.nav[data-view="agent"]').click();
  $('#acAgentStop').onclick = () => activeAgent?.stop?.();
  const runAcAgent = async (wish = '') => {
    if (agentBusy) return;
    const editing = Boolean(wish), status = $('#acAgentStatus');
    const button = $(editing ? '#acEditApply' : '#acAgent');
    const before = acText.value, wasReadOnly = acText.readOnly;
    if (!$('#acPrompt').value.trim()) { status.textContent = 'Сначала напишите, что должно происходить в видео, или вставьте текст для доработки.'; $('#acPrompt').focus(); return; }
    const error = isReference() ? cardRefs.check() : '';
    if (error) { status.textContent = error; return; }
    agentBusy = true; acText.readOnly = true; paintHistory();
    $('#acAgent').disabled = $('#acEditApply').disabled = true;
    $('#acAgentSetup').hidden = true;
    try {
      status.textContent = 'Подключаю агента MiniMax H3…';
      const response = await fetch('/api/agent/status');
      if (!response.ok) throw new Error('Не удалось проверить агента. Откройте раздел LLM и проверьте его настройку.');
      AG.status = await response.json();
      if (!AG.status.installed) { $('#acAgentSetup').hidden = false; throw new Error('Агент ещё не настроен. Откройте LLM, скачайте и подключите модель агента. После этого вернитесь сюда — ваш текст сохранён.'); }
      const manual = (isReference() ? [$('#acFirst')._file, $('#acRef2')._file] : [$('#acFirst')._file, $('#acLast')._file]).filter(Boolean);
      const cards = isReference() ? cardRefs.cards() : [];
      const files = isReference() ? manual.concat(cardRefs.files()) : manual;
      const ctx = {accelerated: true, duration: S.dur, steps: S.steps, model: S.model, aspect: S.aspect, manual_reference_count: manual.length,
        image_refmodes: cards.map(c => ({name: RMODE.tok(c.name), type: c.type, what: c.what, features: c.features, photo_count: c.images.filter(i => i.on).length})),
        image_refmode_photos: files.length - manual.length};
      $('#acAgentProgress').hidden = false;
      activeAgent = assistKit({target: isReference() ? 'refs' : 'video', field: () => $('#acPrompt'), dur: () => S.dur,
        ctx: () => ctx, images: () => Promise.all(files.slice(0, 5).map(file => fileToDataURL(file))),
        referenceWish: () => wish,
        extra: () => wish ? '\n\n[ПРАВКА ГОТОВОГО ВИДЕО-ПРОМПТА. Внеси только изменение из пожелания пользователя ниже. Сохрани остальные шоты, таймкоды, реплики дословно, и привязки к тем же референсам и карточкам. Верни весь обновлённый промпт, не пояснения и не только исправленный фрагмент.]\nПожелание пользователя: ' + wish : '',
        validateReply: text => {
          const invalid = [...text.matchAll(/<Picture\s+(\d+)>/gi)].some(m => +m[1] < 1 || +m[1] > manual.length);
          if (invalid) return `Ручных изображений ${manual.length}. Не используй несуществующие <Picture N> и не добавляй привязку фото к секундам или Shot. Для выбранных карточек используй ${cards.map(c => '@' + RMODE.tok(c.name)).join(', ') || 'описание из запроса'}.`;
          if (/<(?:Video|Audio)\s+\d+>/i.test(text)) return 'В этой задаче нет загруженных видео- и аудиореференсов. Убери ссылки на них; сохрани реплики.';
          return '';
        },
        progress: value => { $('#acAgentProgress progress').value = value; }}, button, status);
      const ok = await activeAgent.run();
      if (ok) {
        if (acText.value !== before) { acUndo.push(before); acRedo.length = 0; }
        if (editing) acWish.value = '';
        status.textContent = editing ? 'Промпт обновлён. Проверьте изменения перед новой генерацией.' : 'Промпт готов. Проверьте текст и нажмите «Сгенерировать видео».';
      }
    } catch (error) { status.textContent = error.message; }
    finally {
      agentBusy = false; activeAgent = null; acText.readOnly = wasReadOnly;
      $('#acAgent').disabled = $('#acEditApply').disabled = false;
      $('span', button).textContent = editing ? '✨ Внести изменения' : 'Агент MiniMax H3';
      $('#acAgentProgress').hidden = true; paintHistory();
    }
  };
  $('#acAgent').onclick = () => runAcAgent();
  $('#acEditApply').onclick = () => {
    const wish = acWish.value.trim();
    if (!wish) { $('#acAgentStatus').textContent = 'Напишите, что изменить в промпте.'; acWish.focus(); return; }
    return runAcAgent(wish);
  };
  $('#acParams [data-q="HD+"]').innerHTML = '1 МП<small>1344×768 · рекомендуемый</small>';
  const duration = $('#acParams .dur'); duration.max = String(MAX_DURATION);
  duration.insertAdjacentHTML('beforebegin', '<div class="note warn" id="acLongDurationHint" style="margin:6px 0 8px"><strong aria-hidden="true">⚠</strong><span><strong>Свыше 15 секунд — экспериментальный режим.</strong> Используйте на свой риск: генерация может занять значительно больше времени или прерваться из-за нехватки видеопамяти. Качество и стабильность результата не гарантируются: возможны артефакты. Для более предсказуемого результата выбирайте до 15 секунд.</span></div>');
  duration.setAttribute('aria-describedby', 'acLongDurationHint');
  mountLoras($('#acLoras'), S, ['realism']);
  const postRow = document.createElement('div'); postRow.className = 'row'; postRow.id = 'acPost';
  postRow.innerHTML = '<div class="row-l">Плавность (fps)</div>'
    + `<div class="seg ac-sm" style="grid-template-columns:1fr 1fr 1fr">${[['', '24 fps', 'как делает модель'], ['x2', '48 fps', 'RIFE ×2 · плавно'], ['60', '60 fps', 'RIFE · дольше']].map(([v, t, sm]) => `<button type="button" data-sm="${v}">${t}<small>${sm}</small></button>`).join('')}</div>`
    + '<label class="cw-chk" style="margin-top:10px;cursor:pointer"><input type="checkbox" class="ac-up"> <span><b>Увеличить ×2 (RelayVSR)</b> — сразу в том же задании <small class="ac-upres" style="color:var(--muted)"></small></span></label>'
    + '<label class="cw-chk ac-4kl" style="margin-top:8px;cursor:pointer"><input type="checkbox" class="ac-4k"> <span><b>и сразу до 4K</b> — 3840 по длинной стороне</span></label>'
    + '<label class="ac-det" style="display:block;font-size:13px;margin-top:8px"><b>Детали: <span class="ac-detv"></span>%</b> <span class="hint">меньше — мягче, без пересвета лиц; больше — чётче</span><input type="range" class="ac-detr" min="0" max="100" step="5" style="width:100%"></label>'
    + '<div class="hint ac-posth" style="margin-top:6px"></div>';
  $('#acAdvanced').before(postRow);
  function paintPost() {
    const p = S.post, [w, h] = S.cw && S.ch ? [r32(+S.cw), r32(+S.ch)] : resFor(S.aspect, S.q), k = p.smooth === '60' ? 2.5 : p.smooth ? 2 : 1;
    const maxS = Math.floor(16 * 1376 * 768 / (w * h * k));   // the whole clip is enlarged in memory at once (the server has the same limit)
    $$('.ac-sm button', postRow).forEach(b => b.classList.toggle('on', b.dataset.sm === p.smooth));
    $('.ac-up', postRow).checked = p.up; $('.ac-4k', postRow).checked = p.k4;
    $('.ac-4kl', postRow).hidden = $('.ac-det', postRow).hidden = !p.up;
    $('.ac-detr', postRow).value = p.det; $('.ac-detv', postRow).textContent = p.det; $('.ac-detr', postRow).style.setProperty('--p', p.det + '%');
    $('.ac-upres', postRow).textContent = `· ${w * 2}×${h * 2}`;
    $('.ac-posth', postRow).innerHTML = (p.smooth ? 'Промежуточные кадры дорисует RIFE, скорость движения та же. ' : 'Модель делает 24 кадра в секунду. ')
      + (!p.up ? '' : S.dur > maxS ? `<b style="color:var(--pink)">С ×2 при ${w}×${h}${k > 1 ? ' и ' + (k === 2 ? 48 : 60) + ' fps' : ''} ролик может быть до ${maxS} с.</b> Сократите длительность${k > 1 ? ' или выберите 24 fps' : ''}.` : `С ×2 ролик до ${maxS} с при этом размере.`);
  }
  postRow.addEventListener('click', e => { const b = e.target.closest('.ac-sm button'); if (b) { S.post.smooth = b.dataset.sm; paint(); } });
  postRow.addEventListener('change', e => {
    if (e.target.matches('.ac-up')) { S.post.up = e.target.checked; paint(); }
    if (e.target.matches('.ac-4k')) { S.post.k4 = e.target.checked; paint(); }
  });
  postRow.addEventListener('input', e => { if (e.target.matches('.ac-detr')) { S.post.det = +e.target.value; paintPost(); persist(); } });
  function paint() {
    if (S.q === 'HD+' && !S.manualSize) {
      const aspect = ASPECTS.find(x => x.id === S.aspect);
      S.cw = r32(Math.sqrt(1344 * 768 * aspect.w / aspect.h));
      S.ch = r32(Math.sqrt(1344 * 768 * aspect.h / aspect.w));
      $('#acParams .resv').textContent = `${S.cw}×${S.ch} · 1 МП`;
      $$('#acParams [data-q]').forEach(b => b.style.opacity = '');
      $('#acParams .cw-reset').hidden = true;
    }
    S._paintLoras?.();
    $('#acMode').textContent = `${S.steps} шага · один проход`;
    $('#acRecipeHint').textContent = `Ускоряющая LoRA: ${S.steps} шага · сила ${S.steps === 2 ? '0,9' : '1,0'}. Нужные настройки применяются автоматически. ${S.sampler === 'custom' ? 'Выбран основной метод расчёта.' : 'Выбран альтернативный метод расчёта.'}`;
    $('#acStylesHint').textContent = `${S.styles ? 'Сейчас включена.' : 'Сейчас выключена.'} Две дополнительные LoRA помогают подчеркнуть детали и добавляют тёплое художественное освещение. Они могут менять цвет и стиль исходного изображения. Отключите, если хотите сравнить результат без этих эффектов.`;
    $('#acAttentionHint').textContent = S.attention === 'dense' ? 'Сейчас выключено. Видео рассчитывается без дополнительного ускорения. Включение может сократить время, но изменить мелкие детали. Это отдельная настройка: выбранные 2 или 4 шага сохраняются.' : 'Сейчас включено. Используется дополнительное ускорение Sol-Attn: расчёт может стать быстрее, но мелкие детали могут измениться. Для первого теста можно оставить выключенным.';
    if (report && !report.sol) $('#acAttentionHint').textContent += ' На этом компьютере компонент ускорения не установлен, поэтому включение недоступно. Для обычной генерации он не нужен.';
    for (const field of ['sampler', 'styles']) $$(`[data-${field}]`, root).forEach(b => b.classList.toggle('on', field === 'styles' ? (b.dataset.styles === '1') === S.styles : b.dataset.sampler === S.sampler));
    const reference = isReference();
    const summary = $('#acReferenceSummary');
    if (summary) {
      summary.hidden = !reference;
      const manualCount = [$('#acFirst')._file, $('#acRef2')._file].filter(Boolean).length;
      let number = manualCount;
      const parts = (cardRefs?.cards() || []).map(c => { const count = c.images.filter(i => i.on).length; const from = number + 1; number += count; return `@${RMODE.tok(c.name)} — ${count} фото (Picture ${from}${count > 1 ? '–' + number : ''})`; });
      summary.textContent = parts.length ? 'В генерацию будут переданы: ' + parts.join('; ') + '. Фотографии берутся из карточек автоматически; в промпте используйте @имена.' : 'Фото из карточек появятся здесь после выбора персонажа.';
    }
    $('#acRef2').hidden = !reference;
    $('#acReferenceCards').hidden = !reference;
    $('#acRef2').classList.toggle('disabled', !$('#acFirst')._file);
    $('#acLast').hidden = reference;
    $('#acFirst').parentElement.querySelector('.arrow').style.display = reference ? 'none' : '';
    $('#acFirst').parentElement.style.gridTemplateColumns = reference ? '1fr 1fr' : '';
    $('#acFirst .ph b').textContent = reference ? 'Референс 1' : 'Первый кадр';
    $('#acFirst').closest('.card').querySelector('.card-h h3').innerHTML = '<span class="n">1</span>' + (reference ? 'Референс' : 'Кадры');
    $('#acFrameHint').textContent = reference ? 'Можно загрузить два изображения вручную и добавить фото из карточек персонажей. Ручные изображения идут первыми: <Picture 1>, <Picture 2>. В промпте укажите, кто на каком фото и что он делает.' : 'Без кадров — видео по тексту. С двумя изображениями — переход между первым и последним кадром.';
    $('.ac-loop', root).closest('.row').hidden = reference;
    $('#acModel').value = S.model;
    $$('.ac-steps button', root).forEach(b => b.classList.toggle('on', +b.dataset.steps === S.steps));
    $$('.ac-attention button', root).forEach(b => b.classList.toggle('on', b.dataset.attention === S.attention));
    $$('.ac-loop button', root).forEach(b => { b.classList.toggle('on', (b.dataset.loop === '1') === S.loop); b.disabled = b.dataset.loop === '1' && !$('#acFirst')._file; });
    $('#acLast').classList.toggle('disabled', !$('#acFirst')._file || S.loop);
    $('#acLast .ph span').textContent = S.loop ? 'используется первый кадр' : $('#acFirst')._file ? 'необязательно' : 'сначала загрузите первый';
    $('#acCount').textContent = $('#acPrompt').value.length + ' символов';
    paintPost(); persist(); preview();
    if (S.cw && S.ch) {
      $('#acPreview .s-res').textContent = `${S.cw}×${S.ch}`;
      $('#acPreview .frame').style.aspectRatio = `${S.cw}/${S.ch}`;
      $('#acPreview .res').innerHTML = `<b>${S.cw} × ${S.ch}</b>Свой размер`;
    }
  }
  const last = wireDrop($('#acLast'), () => paint());
  const ref2 = wireDrop($('#acRef2'), () => paint());
  wireDrop($('#acFirst'), (on, img) => { if (!on) { S.loop = false; last.clear(); ref2.clear(); } paint(); if (on && !restoring) fitAspect(S, img, update, true); });
  $('#acPrompt').addEventListener('input', paint);
  root.addEventListener('click', e => {
    if (!e.target.closest('#acParams [data-q]')) return;
    S.manualSize = false; S.cw = S.ch = 0;
  }, true);
  root.addEventListener('change', e => {
    if (e.target.matches('#acParams .cw-w, #acParams .cw-h')) S.manualSize = true;
  }, true);
  root.addEventListener('click', e => {
    const steps = e.target.closest('[data-steps]'), loop = e.target.closest('[data-loop]');
    const attention = e.target.closest('[data-attention]');
    const sampler = e.target.closest('[data-sampler]'), styles = e.target.closest('[data-styles]');
    if (sampler) { S.sampler = sampler.dataset.sampler; paint(); check(); }
    if (styles) { S.styles = styles.dataset.styles === '1'; paint(); check(); }
    if (attention) { S.attention = attention.dataset.attention; paint(); }
    if (steps) { S.steps = +steps.dataset.steps; paint(); check(); }
    if (loop) { S.loop = loop.dataset.loop === '1'; paint(); }
    if (e.target.closest('#acLoras .lora-t')) { paint(); check(); }
  });
  $('#acLoras').addEventListener('input', () => paint());
  $('#acParams').addEventListener('input', persist);
  function checkState() { return JSON.stringify(query()); }
  async function check() {
    const request = ++checking, selection = checkState(); ready = false;
    $('#acReadyLabel').textContent = '· проверяю…';
    try {
      const r = await fetch('/api/accelerated/status?' + new URLSearchParams(query())), txt = await r.text();
      let d; try { d = JSON.parse(txt); } catch { throw new Error(txt); }
      if (!r.ok) throw new Error(d.error || txt);
      if (request !== checking || selection !== checkState()) return;
      report = d; ready = !!d.ready;
      if (!componentsManual) modelCard.open = !ready;
      const models = d.models || [];
      const sameModel = models.find(m => m.id.replaceAll('\\', '/') === S.model.replaceAll('\\', '/'));
      if (sameModel) { S.model = sameModel.id; persist(); }
      if (!models.some(m => m.id === S.model)) models.push({id: S.model, title: S.model});
      $('#acModel').innerHTML = models.map(m => `<option value="${esc(m.id)}">${esc(m.title)}</option>`).join(''); $('#acModel').value = S.model;
      const base = (d.files || []).find(f => f.role === 'base');
      $('#acModelHint').textContent = base ? (base.have ? '✓ Модель найдена: ' : 'Ожидается файл: ') + base.file : '';
      paint();
      $('[data-attention="auto"]', root).disabled = !d.sol;
      if (!d.sol && S.attention === 'auto') { S.attention = 'dense'; paint(); }
      $('#acReadyLabel').textContent = ready ? '· всё готово' : '· нужна подготовка';
      $('#acReadyLabel').style.color = ready ? '#4ac991' : 'var(--text)';
      const missing = d.missing_nodes || [], old = missing;
      const fileRow = f => `<div class="ac-file" data-role="${esc(f.role)}"><div class="ac-file-head"><b>${esc(f.title)}</b><span class="hint" style="color:${f.have ? 'var(--accent)' : 'var(--text)'}">${f.have ? '✓ Установлено' : '○ Нужно скачать · ' + GB(f.size)}</span></div><div class="hint ac-filename">${esc(f.selected || f.file)}</div><div class="ac-file-actions">${!f.have && f.downloadable !== false ? `<button type="button" class="btn mini pri" data-ac-download="${esc(f.role)}">Скачать</button>` : ''}<button type="button" class="btn mini" data-ac-replace="${esc(f.role)}">Заменить</button><button type="button" class="btn mini" data-ac-import="${esc(f.role)}">Выбрать файл с компьютера</button><button type="button" class="btn mini" data-ac-folder="${esc(f.role)}">Открыть папку</button>${f.downloadable !== false ? `<button type="button" class="btn mini" data-ac-page="${esc(f.role)}">Страница модели</button>` : ''}</div><div class="ac-replace" hidden><select data-ac-pick="${esc(f.role)}"><option value="">Рекомендуемый файл</option>${(f.options || []).map(n => `<option value="${esc(n)}" ${n === f.selected ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select><div class="hint" style="margin-top:6px">Показаны совместимые файлы, которые видит ComfyUI. Другой скачанный файл добавьте кнопкой выше.</div></div></div>`;
      const section = (title, list) => `<h4 class="ac-group-title">${title}</h4>` + list.map(fileRow).join('');
      const nodes = (d.nodes || []).map(n => `<div class="ac-file"><div class="ac-file-head"><b>${esc(n.title)}</b><span class="hint" style="color:${n.have ? 'var(--accent)' : 'var(--text)'}">${n.have ? '✓ Всё установлено' : '○ Требуется обновление'}</span></div><p class="hint">${esc(n.description)}</p>${n.have ? '' : `<div class="hint ac-filename">Не найдены: ${esc(n.missing.join(', '))}</div><button class="btn mini" type="button" data-ac-update>Обновить ComfyUI</button>`}</div>`).join('');
      $('#acRequirements').innerHTML = !d.local ? '<div class="hint">Этот режим работает через встроенный или свой ComfyUI. В режиме RunningHub он недоступен.</div>' :
        section('Модели и обработка видео / звука', (d.files || []).filter(f => f.category !== 'loras'))
        + section('LoRA выбранного режима', (d.files || []).filter(f => f.category === 'loras'))
        + '<h4 class="ac-group-title">Ноды и компоненты</h4>' + nodes
        + '<p class="hint">Показан комплект для выбранных шагов и включённых LoRA. При смене режима список обновится. Уже установленные файлы повторно не скачиваются.</p>';
      for (const f of d.files || []) {
        if (f.have) continue;
        const row = $$('.ac-file[data-role]', $('#acRequirements')).find(el => el.dataset.role === f.role);
        if (!row) continue;
        row.querySelector('.ac-file-head .hint').style.color = 'var(--warn, #e5b35f)';
        const help = document.createElement('div'); help.className = 'hint'; help.style.overflowWrap = 'anywhere';
        const folder = d.models_folder ? `${d.models_folder.replaceAll('\\', '/')}/${f.category}/MinimaxH3` : '';
        help.textContent = folder ? `Нажмите «Скачать» — программа положит файл автоматически. Для ручной установки папка: ${folder}. Затем нажмите «Обновить список». Если файл не появился, перезапустите ComfyUI и проверьте снова.` : 'Нажмите «Скачать» и укажите папку ComfyUI, если программа попросит. Файл будет помещён в нужную папку автоматически. Если он уже скачан, нажмите «Выбрать файл с компьютера».';
        row.querySelector('.ac-filename').after(help);
      }
      $$('.ac-file-head .hint', $('#acRequirements')).forEach(el => { if (el.textContent.startsWith('✓')) el.style.color = '#4ac991'; });
      $('#acPrepare').hidden = ready || !d.local || !!old.length;
      $('#acPrepare').disabled = busy;
      if (!ready && !componentsManual) modelCard.open = true;
    } catch (err) {
      if (request !== checking) return;
      ready = false; report = null; $('#acReadyLabel').textContent = '· нет подключения';
      $('#acRequirements').textContent = err.message; $('#acPrepare').hidden = true;
      modelCard.open = true;
      const help = document.createElement('p'); help.className = 'hint'; help.textContent = 'Сначала запустите ComfyUI, подключите его в настройках программы и нажмите «Проверить снова». Пока подключения нет, наличие файлов проверить нельзя.';
      $('#acRequirements').append(help);
    }
  }
  $('#acCheck').onclick = check;
  $('#acRequirements').addEventListener('change', e => {
    const role = e.target.dataset.acPick;
    if (!role) return;
    if (role === 'base') { S.model = e.target.value || 'singularity'; S.loop = false; }
    else if (e.target.value) S.picks[role === 'adapter' ? `adapter${S.steps}` : role] = e.target.value;
    else delete S.picks[role === 'adapter' ? `adapter${S.steps}` : role];
    paint(); check();
  });
  $('#acRequirements').addEventListener('click', async e => {
    const b = e.target.closest('button'); if (!b || busy) return;
    const role = b.dataset.acReplace;
    if (role) {
      if (role === 'base') { $('#acModel').focus(); try { $('#acModel').showPicker(); } catch {} }
      else { const box = b.closest('.ac-file').querySelector('.ac-replace'); box.hidden = !box.hidden; }
      return;
    }
    if (b.dataset.acDownload) { await download(b.dataset.acDownload); return; }
    const msg = $('#acDownload');
    try {
      if (b.hasAttribute('data-ac-update')) {
        msg.textContent = 'Проверяю возможность обновления ComfyUI…';
        const r = await postJSON('/api/comfy/update-own', {dir: $('#acDir').value.trim()});
        if (r.error) throw new Error(r.error);
        msg.textContent = r.message || 'Обновление ComfyUI запущено. После завершения перезапустите его и нажмите «Проверить снова».';
        return;
      }
      const action = b.dataset.acFolder ? 'folder' : b.dataset.acPage ? 'page' : b.dataset.acImport ? 'import' : '';
      if (!action) return;
      const body = {...query(), role: b.dataset.acFolder || b.dataset.acPage || b.dataset.acImport, action, dir: $('#acDir').value.trim()};
      if (action === 'import') {
        if (!window.pywebview?.api?.pick_model_file) throw new Error('Выбор файла доступен в окне программы. В браузере положите файл в папку модели и обновите список.');
        body.path = await window.pywebview.api.pick_model_file(); if (!body.path) return;
      }
      const r = await postJSON('/api/accelerated/file', body);
      if (r.error) throw new Error(r.error);
      if (action === 'import') {
        msg.textContent = r.message;
        if (body.role === 'base' && r.pick) { S.model = r.pick; S.loop = false; paint(); }
        await check();
      }
    } catch (err) {
      if (err.data?.need_dir) { $('#acDirRow').hidden = false; $('#acDir').focus(); }
      msg.textContent = err.data?.error || err.message;
    }
  });
  $('#acDeps').addEventListener('toggle', () => { if ($('#acDeps').open && !report) check(); });
  async function download(role = '') {
    if (busy) return;
    for (const f of report?.files || []) if (!f.have && (!role || role === f.role)) delete S.picks[f.role === 'adapter' ? `adapter${S.steps}` : f.role];
    persist();
    busy = true; ready = false; $('#acPrepare').disabled = true;
    $('#acReadyLabel').textContent = '· идёт подготовка…';
    const msg = $('#acDownload'); msg.textContent = 'Подготавливаю установку…';
    try {
      const body = { ...query(), role, dir: $('#acDir').value.trim() };
      const r = await postJSON('/api/accelerated/prepare', body);
      if (r.error) throw new Error(r.error);
      if (r.ready) { busy = false; msg.textContent = 'Всё готово.'; await check(); }
      else { msg.textContent = 'Установка запущена. Можно продолжить работу в других разделах.'; return; }
    } catch (err) {
      if (err.data?.need_dir) { $('#acDirRow').hidden = false; $('#acDir').focus(); }
      msg.textContent = err.data?.error || err.message;
    }
    busy = false; $('#acPrepare').disabled = false;
  }
  $('#acPrepare').onclick = () => download();
  $('#acPickDir').onclick = async () => {
    if (!window.pywebview?.api?.pick_folder) { $('#acDir').focus(); return; }
    const path = await window.pywebview.api.pick_folder($('#acDir').value);
    if (path) $('#acDir').value = path;
  };
  document.addEventListener('accelerated-download', e => {
    const m = e.detail;
    $('#acDownload').textContent = m.label + (m.total ? ` · ${Math.round(100 * (m.done || 0) / m.total)}%` : '');
    if (m.state === 'done' || m.state === 'error') {
      busy = false; $('#acPrepare').disabled = false; check();
    }
  });
  $('.nav[data-view="accelerated"]').addEventListener('click', () => { check(); });
  function queueDraft(settings) {
    const revision = ++saveRevision;
    const media = Object.fromEntries(['acFirst', 'acRef2', 'acLast'].map(id => [id, $('#' + id)._file || null]));
    const project = root._studioProject ? {...root._studioProject} : null;
    const cards = cardRefs.snapshot().then(value => ({value}), error => ({error}));
    saveChain = saveChain.catch(() => {}).then(async () => {
      const result = await cards;
      if (revision !== saveRevision) return;
      if (result.error) throw result.error;
      const rows = result.value;
      const snap = {app: 'h3accelerated', v: 1, settings, media, cards: rows, project, updatedAt: settings.updatedAt};
      await WIP.update('accelerated/active', () => snap);
      if (project?.id) await WIP.update('accelerated/project/' + project.id, () => snap);
      const status = $('#acSaveState'); if (status) status.textContent = '✓ Рабочее состояние сохранено';
    }).catch(error => { const status = $('#acSaveState'); if (status) status.textContent = 'Не удалось сохранить автоматически: ' + error.message + '. Сохраните проект в файл.'; });
  }
  async function snapshot() {
    const settings = JSON.parse(localStorage.getItem(key) || '{}');
    return {app: 'h3accelerated', v: 1, settings, project: root._studioProject,
      media: Object.fromEntries(['acFirst', 'acRef2', 'acLast'].map(id => [id, $('#' + id)._file || null])), cards: await cardRefs.snapshot(), updatedAt: Date.now()};
  }
  async function restore(snap) {
    restoring = true;
    try {
      const settings = snap.settings || {};
      for (const field of fields) if (settings[field] != null) S[field] = settings[field];
      S.post = fixPost(S.post);
      S.steps = +S.steps === 4 ? 4 : 2; S.dur = Math.max(3, Math.min(MAX_DURATION, +S.dur || 10));
      if (!ASPECTS.some(a => a.id === S.aspect)) S.aspect = '16:9';
      if (!QUALITY_ALL.some(q => q.id === S.q)) S.q = 'HD+';
      S.model = typeof S.model === 'string' ? S.model : 'singularity';
      S.loras.realism = settings.realism ? {...settings.realism} : {on: false, v: .65};
      $('#acPrompt').value = settings.prompt || '';
      root._studioProject = snap.project || null;
      last.clear(); ref2.clear(); $('#acFirst .x').click();
      for (const id of ['acFirst', 'acRef2', 'acLast']) if (snap.media?.[id]) fileInto($('#' + id), snap.media[id]);
      cardRefs.restore(snap.cards || []);
      root._updateStudioProjectName?.(); update(); paint();
    } finally { restoring = false; }
    persist(); check();
  }
  const projectInput = document.createElement('input'); projectInput.type = 'file'; projectInput.accept = '.h3fast'; projectInput.hidden = true; root.append(projectInput);
  const openProject = async (file, handle) => {
    if (!file) return;
    if (agentBusy || !$('.stop', $('#acPreview')).hidden) { toast('Сначала дождитесь завершения работы или остановите её.'); return; }
    try {
      const entries = await zipRead(file);
      if (!entries['project.json']) throw new Error('В файле нет проекта.');
      const snap = JSON.parse(await entries['project.json'].text(), (_, value) => {
        if (!value?.acceleratedFile) return value;
        const blob = entries[value.acceleratedFile]; if (!blob) throw new Error('В проекте отсутствует изображение.');
        return new File([blob], value.name, {type: value.type, lastModified: value.modified});
      });
      if (snap.app !== 'h3accelerated' || snap.v !== 1 || !snap.settings || !Array.isArray(snap.cards)) throw new Error('Выберите проект ускоренной генерации .h3fast.');
      if (snap.project && !/^[a-zA-Z0-9]{1,32}$/.test(snap.project.id || '')) throw new Error('Повреждено описание проекта.');
      if (!await askYes('Текущая страница будет заменена содержимым проекта. Открыть?', 'Загрузить проект')) return;
      await saveChain; await restore(snap); root._showStudioEditor();
      await rememberRecentProject('accelerated', file, handle, snap.project?.id || '');
      toast('Проект ускоренной генерации открыт');
    } catch (error) { toast(error.message); }
  };
  projectInput.onchange = () => { openProject(projectInput.files[0]); projectInput.value = ''; };
  const createProject = async quick => {
    if (agentBusy || !$('.stop', $('#acPreview')).hidden) { toast('Сначала дождитесь завершения работы или остановите её.'); return; }
    if (($('#acPrompt').value.trim() || $('#acFirst')._file || cardRefs.cards().length) && !await askYes('Начать новую работу? Текущий черновик будет заменён. При необходимости сначала сохраните проект в файл.', 'Новая работа')) return;
    const project = quick ? null : await newWorkspaceProject(); if (!quick && !project) return;
    await saveChain;
    await restore({project, settings: {prompt: '', model: S.model, picks: S.picks, steps: 2, dur: 10, aspect: '16:9', q: 'HD+', cw: 0, ch: 0, manualSize: false, sampler: 'custom', styles: true, attention: 'dense', loop: false, seedFixed: false}, media: {}, cards: []});
    root._showStudioEditor();
  };
  mountStudioHome(root, createProject, () => projectInput.click(), openProject, 'accelerated');
  const toolbar = $('.studio-project-toolbar', root);
  toolbar.insertAdjacentHTML('beforeend', '<button type="button" class="btn mini" id="acSaveProject">Сохранить проект</button><span class="hint" id="acSaveState" role="status">Восстанавливаю рабочее состояние…</span>');
  $('#acSaveProject').onclick = async () => {
    const button = $('#acSaveProject'); button.disabled = true;
    try {
      const snap = await snapshot();
      const destination = await chooseProjectDestination('accelerated', pjSafe(root._studioProject?.name || 'Быстрое видео') + '.h3fast', 'Проект ускоренной генерации', '.h3fast');
      if (!destination) return;
      if (!snap.project) snap.project = {id: crypto.randomUUID().replace(/-/g, ''), name: recentProjectName(destination.name), folder: recentProjectName(destination.name)};
      const entries = [];
      const text = JSON.stringify(snap, (_, value) => { if (!(value instanceof Blob)) return value; const path = 'files/' + entries.length; entries.push({name: path, blob: value}); return {acceleratedFile: path, name: value.name || 'image.png', type: value.type, modified: value.lastModified}; });
      const zip = await zipMake([{name: 'project.json', blob: new Blob([text])}, ...entries]);
      await saveRecentProject('accelerated', zip, destination, snap.project.id);
      root._studioProject = snap.project; root._updateStudioProjectName(); persist(); toast('Проект сохранён вместе с изображениями и карточками');
    } catch (error) { toast(error.message); }
    finally { button.disabled = false; }
  };
  (async () => {
    try {
      const draft = await WIP.get('accelerated/active');
      if (draft) { if ((saved.updatedAt || 0) > (draft.updatedAt || 0)) { draft.settings = saved; draft.project = saved.project || null; } await restore(draft); }
    } catch (error) { $('#acSaveState').textContent = 'Не удалось восстановить черновик: ' + error.message; }
    finally { draftReady = true; persist(); }
  })();
  update(); paint();
})();
