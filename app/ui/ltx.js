/* Independent LTX-2.5 local video workflow: existing shared player, model dialog and media picker. */
(() => {
  const root = $('#view-ltx');
  if (!root) return;
  const q = s => $(s,root);
  root._promptReferenceCards=()=>[]; // current LTX I2V accepts exactly one loaded first frame
  const st = { variant:'i2v',refMethod:'msr',refBackground:0, aspect:'16:9', q:'0.9 МП', dur:5, fps:24, mp:0.9, profile:'q4', vae:'auto', tile:'auto',
    seedFixed:false, seed:'', enhance:false, enhanceSource:'gemma', enhanceImage:true, sage:false, kitchen:false, sound:true, first:false, loras:[],
    len:()=> (baseFrameCount()-1)/st.fps };
  const ratios={'16:9':[16,9],'9:16':[9,16],'1:1':[1,1],'4:3':[4,3],
    '3:4':[3,4],'3:2':[3,2],'2:3':[2,3],'21:9':[21,9]};
  const profileNames={q2:'Экономия памяти · GGUF Q2',q4:'Баланс · GGUF Q4_K_XL',
    int8:'Высокое качество · INT8',bf16:'Полные веса · BF16'};
  let status=null, rev=0, restoring=true, poll=null, modelManual=false,kitchenCheckBusy=false;
  let loraCatalog=null,loraRevision=0,loraLoading=false;
  function dimensions(mp=st.mp){if(st.variant==='ingredients'&&st.aspect==='16:9'&&mp===0.3)return [768,448];const [a,b]=ratios[st.aspect],r=v=>Math.max(128,Math.round(v/64)*64);
    return [r(Math.sqrt(mp*1e6*a/b)),r(Math.sqrt(mp*1e6*b/a))]}
  function baseFrameCount(){return Math.max(9,Math.round(st.dur*st.fps/8)*8+1)}
  function frameCount(){return baseFrameCount()}
  function fields(){
    return {variant:st.variant,ref_method:st.refMethod,ref_background:st.refBackground,profile:st.profile,vae:st.vae,aspect:st.aspect,megapixels:st.mp,
      duration:st.dur,fps:st.fps,enhance:st.enhance&&st.enhanceSource==='gemma'?'1':'0',enhance_enabled:st.enhance?'1':'0',enhance_source:st.enhanceSource,enhance_image:st.enhanceImage?'1':'0',sage:st.sage?'1':'0',kitchen:st.kitchen?'1':'0',sound:st.sound?'1':'0',tile:st.tile,own_loras:JSON.stringify(st.loras)};
  }
  function save(){
    if(restoring)return;
    const snapshot=capture();WIP.save('ltx',()=>snapshot);WIP.save('ltx-mode-'+st.variant,()=>snapshot);
  }
  let enhanceBusy=false,preparedKey='',localSource=null,apiSource=null,sourceRevision=0,enhanceController=null;
  function externalEnhancer(){return st.enhance&&st.enhanceSource!=='gemma'}
  // Display-only anchors follow an explicit reference to the source, including older drafts.
  const frameReference=/(?<![\p{L}\p{N}_])(?:(?:opening|first|initial|starting|reference|source|input|provided|uploaded|original|given)\s+(?:frame|image|picture|photo)|(?:the|this)\s+(?:image|picture|photo)|(?:перв(?:ый|ого|ому|ым|ом)|начальн(?:ый|ого|ому|ым|ом)|исходн(?:ый|ого|ому|ым|ом)|стартов(?:ый|ого|ому|ым|ом))\s+кадр(?:а|у|ом|е)?|(?:исходн(?:ое|ого|ому|ым|ом)|загруженн(?:ое|ого|ому|ым|ом)|референсн(?:ое|ого|ому|ым|ом)|данн(?:ое|ого|ому|ым|ом))\s+изображени(?:е|я|ю|ем|и)|(?:референсн(?:ая|ой|ую)|исходн(?:ая|ой|ую)|загруженн(?:ая|ой|ую))\s+(?:картинк(?:а|и|у|ой)|фотографи(?:я|и|ю|ей)))(?![\p{L}\p{N}_])/iu;
  const leadingAnchor=/^\s*(?:@image1|<Picture\s*1>)[ \t]*\r?\n/i;
  const anchoredFrame=new RegExp('('+frameReference.source+')'+String.raw`[ \t]+(?:@image1|<Picture\s*1>)(?![\p{L}\p{N}_])`,'iu');
  const finalReference=/(?<![\p{L}\p{N}_])(?:(?:last|final|ending|end|target|destination)\s+(?:frame|image|picture|photo)|(?:последн(?:ий|его|ему|им|ем)|финальн(?:ый|ого|ому|ым|ом)|конечн(?:ый|ого|ому|ым|ом))\s+кадр(?:а|у|ом|е)?|(?:финальн(?:ое|ого|ому|ым|ом)|конечн(?:ое|ого|ому|ым|ом))\s+изображени(?:е|я|ю|ем|и))(?![\p{L}\p{N}_])/iu;
  const leadingLast=/^\s*(?:@image2|<Picture\s*2>)[ \t]*\r?\n/i;
  const anchoredLast=new RegExp('('+finalReference.source+')'+String.raw`[ \t]+(?:@image2|<Picture\s*2>)(?![\p{L}\p{N}_])`,'iu');
  const plainIdea=text=>text.trim().replace(leadingAnchor,'').replace(leadingLast,'').replace(anchoredFrame,'$1').replace(anchoredLast,'$1').replace(/[ \t]*\((?:@image[12]|<Picture\s*[12]>)\)/gi,'').replace(/^@image[12]$/i,'').trim();
  const isFLF=()=>st.variant==='flf',isIngredients=()=>st.variant==='ingredients',isMSR=()=>isIngredients()&&st.refMethod==='msr',singlePass=()=>isFLF()||(isIngredients()&&!isMSR());
  let sheetFile=null,sheetUrl='',sheetRevision=0,sheetSources=[],sheetSize='',sheetError='';
  const ingredientFiles=()=>[1,2,3,4].map(i=>q('#ltxIngredient'+i)._file||null);
  const ingredientNames=()=>[1,2,3,4].map(i=>q('#ltxIngredientName'+i).value.trim());
  const activeIngredients=()=>ingredientFiles().map((file,i)=>({file,index:i+1,name:ingredientNames()[i]})).filter(x=>x.file);
  const firstFile=()=>isMSR()?activeIngredients()[0]?.file:isIngredients()?sheetFile:q('#ltxFirst')._file,lastFile=()=>isFLF()?q('#ltxLast')._file:null;
  function layoutPanels(n,w,h){
    const cols=n===1?1:n===2?(w>=h?2:1):2,rows=Math.ceil(n/cols);
    return Array.from({length:n},(_,k)=>({x:Math.floor((k%cols)*w/cols),y:Math.floor(Math.floor(k/cols)*h/rows),w:Math.floor(w/cols),h:Math.floor(h/rows),position:rows===1?(cols===1?'center':k===0?'left':'right'):cols===1?(k===0?'top':'bottom'):(k<cols?'upper':'lower')+' '+(k%cols===0?'left':'right')}));
  }
  async function composeSheet(files,w,h){
    const canvas=document.createElement('canvas');canvas.width=w;canvas.height=h;
    const ctx=canvas.getContext('2d');ctx.fillStyle='#000';ctx.fillRect(0,0,w,h);
    const panels=layoutPanels(files.length,w,h);
    for(let i=0;i<files.length;i++){
      const img=await createImageBitmap(files[i]),p=panels[i],pad=Math.max(2,Math.round(Math.min(p.w,p.h)*0.015));
      const scale=Math.min((p.w-2*pad)/img.width,(p.h-2*pad)/img.height);
      try{ctx.drawImage(img,p.x+(p.w-img.width*scale)/2,p.y+(p.h-img.height*scale)/2,img.width*scale,img.height*scale)}finally{img.close()}
    }
    const blob=await new Promise((resolve,reject)=>canvas.toBlob(b=>b?resolve(b):reject(Error('Не удалось собрать лист')),'image/png'));
    return new File([blob],'ingredients-reference-sheet.png',{type:'image/png'});
  }
  function ingredientDescription(){const refs=activeIngredients(),panels=layoutPanels(refs.length,...dimensions());if(isMSR())return refs.map(r=>'@image'+r.index+': '+(r.name||(r.index===st.refBackground?'the supplied location / background':'the supplied reference image'))+'.').join('\n');return refs.map((r,i)=>'Panel '+r.index+' ('+panels[i].position+') @image'+r.index+': '+(r.name||'the supplied reference image')+'.').join(' ');}
  function ingredientPrompt(text){
    const description=ingredientDescription();
    const clean=text.trim();
    if(isMSR()){if(/\nGenerated video\s*:/i.test(clean))return clean.replace(/^Reference sheet\s*:\s*/i,'').replace(/\b(?:reference\s+)?panel\s*#?(\d+)(?:[ \t]*\([^\r\n)]{1,48}\))?/gi,'Image $1');return description+'\nGenerated video: '+clean;}
    if(/^Reference sheet\s*:/i.test(clean)&&/\nGenerated video\s*:/i.test(clean))return clean;
    return 'Reference sheet: '+description+'\nGenerated video: '+clean;
  }
  // The displayed anchors are attached to explicit panel references, maintaining stable source IDs.
  function ingredientAnchors(text){
    let out=ingredientPrompt(text);
    const refs=activeIngredients(),panels=layoutPanels(refs.length,...dimensions());
    for(let k=0;k<refs.length;k++){
      const r=refs[k],n=r.index;
      const alias='(?:@(?:image|picture|photo)[\\s_#-]*\\d+|<(?:image|picture|photo)\\s*\\d+>)';
      const named=new RegExp('((?<![@<\\p{L}\\p{N}_])(?:reference\\s+)?(?:panel|image|picture|photo)\\s*#?'+n+'(?!\\d)(?:[ \\t]*\\([^\\r\\n)]{1,48}\\))?)(?:[ \\t]+'+alias+')?','giu');
      out=out.replace(named,(_,mark)=>isMSR()?'@image'+n:mark+' @image'+n);
      if(!promptRefNumbers(out).has(n)){
        const line=isMSR()?'\n@image'+n+': '+(r.name||'the supplied reference image')+'.':' Panel '+n+' ('+panels[k].position+') @image'+n+': '+(r.name||'the supplied reference image')+'.';
        out=out.replace(/\nGenerated video\s*:/i,m=>line+m);
      }
    }
    return out;
  }
  function ingredientAction(text){const m=/\nGenerated video\s*:\s*([\s\S]*)$/i.exec(text);return (m?m[1]:text).trim();}
  function refreshSheet(){
    if(!isIngredients())return;
    if(isMSR()){sheetRevision++;sheetFile=null;sheetSources=[];sheetSize='';if(sheetUrl){URL.revokeObjectURL(sheetUrl);sheetUrl=''}q('#ltxSheetPreview').hidden=true;q('#ltxSheetPreviewBox').hidden=true;const n=activeIngredients().length;q('#ltxSheetStatus').textContent=n?'Готово · '+n+' отдельных изображений':'Добавьте хотя бы один референс.';return;}
    const refs=activeIngredients(),files=refs.map(r=>r.file),[w,h]=dimensions(),size=w+'x'+h;
    if(size===sheetSize&&files.length===sheetSources.length&&files.every((f,i)=>f===sheetSources[i]))return;
    sheetSources=files;sheetSize=size;sheetError='';sheetFile=null;const mine=++sheetRevision;
    if(sheetUrl){URL.revokeObjectURL(sheetUrl);sheetUrl=''}q('#ltxSheetPreview').hidden=true;q('#ltxSheetPreviewBox').hidden=true;
    if(!files.length){q('#ltxSheetStatus').textContent='Добавьте хотя бы один референс.';return}
    q('#ltxSheetStatus').textContent='Собираю лист референсов…';
    composeSheet(files,w,h).then(file=>{
      if(mine!==sheetRevision||!isIngredients())return;
      sheetFile=file;sheetUrl=URL.createObjectURL(file);q('#ltxSheetPreview').src=sheetUrl;q('#ltxSheetPreview').hidden=false;q('#ltxSheetPreviewBox').hidden=false;
      q('#ltxSheetStatus').textContent='Лист готов · '+w+'×'+h+' · '+files.length+' референсов';
      paintEnhancer();preview();
    }).catch(error=>{if(mine===sheetRevision){sheetError=error.message;q('#ltxSheetStatus').textContent=sheetError;paintEnhancer();preview()}});
  }
  function preparedContext(){
    if(isIngredients())return JSON.stringify(['ingredients',promptRefNormalize(q('#ltxPrompt').value).trim(),ingredientFiles().map(f=>f?[f.name,f.size,f.lastModified]:null),ingredientNames(),st.enhanceImage,st.refMethod,st.refBackground]);
    const f=q('#ltxFirst')._file;
    const base=['v2',plainIdea(q('#ltxPrompt').value),f?[f.name,f.size]:null,st.enhanceImage];
    if(isFLF()){const l=lastFile();base.push('flf',l?[l.name,l.size]:null);}
    return JSON.stringify(base);
  }
  function migratePreparedKey(key){
    try{
      const parts=JSON.parse(key);
      if(Array.isArray(parts)&&parts.length===6&&['gemma','local','api'].includes(parts[0]))
        return JSON.stringify(['v2',plainIdea(parts[2]),parts[3],parts[1]]);
      if(Array.isArray(parts)&&parts[0]==='ingredients'&&typeof parts[1]==='string'){parts[1]=promptRefNormalize(parts[1]).trim();return JSON.stringify(parts);}
      if(Array.isArray(parts)&&parts[0]==='v2'&&typeof parts[1]==='string')
        return JSON.stringify(['v2',plainIdea(parts[1]),parts[2],parts[3],...parts.slice(4)]);
    }catch{}
    return key||'';
  }
  const staleWarning='Исходный текст или кадр изменился. Выберите готовый промпт или улучшите его снова.';
  const missingWarning='Подготовьте промпт кнопкой «Улучшить промпт» или выключите Prompt Enhancer.';
  const oldWarning='Нажмите «Улучшить промпт» и проверьте подготовленный текст или выключите Prompt Enhancer.';
  function referenceError(text){
    const has=!!q('#ltxFirst')._file;
    const numbers=promptRefNumbers(text);
    if(/@(?:video|audio)(?:[\s_]*\d+)?\b|<(?:Video|Audio)\s*\d+>/iu.test(text))return 'В этом режиме LTX нет загруженного видео или аудио. Уберите ссылку на него.';
    if(isIngredients()){
      const refs=ingredientFiles();if(!refs.some(Boolean))return 'Добавьте хотя бы один референс.';
      if([...numbers].some(n=>!refs[n-1]))return 'Уберите ссылку на отсутствующий референс.';
      if(isMSR()){if(st.refBackground&&(!refs[st.refBackground-1]||refs.filter(Boolean).length<2))return 'Добавьте хотя бы одного персонажа или предмет либо снимите отметку «Место действия».';}else if(!sheetFile)return sheetError||'Дождитесь сборки листа референсов.';
    }else if(isFLF()){
      if(!has||!lastFile())return 'Загрузите первый и последний кадр.';
      if([...numbers].some(n=>n!==1&&n!==2))return 'В этом режиме доступны только @image1 и @image2.';
    }else if([...numbers].some(n=>n!==1)||(!has&&(numbers.size||/@(?:image|picture|photo)\b/iu.test(text))))return 'Загрузите первый кадр или уберите ссылку на отсутствующее изображение.';
    return '';
  }
  function annotatePrepared(text){
    if(!text.trim())return text;
    if(isIngredients())return ingredientAnchors(text);
    // Legacy auto-inserted standalone tags are relocated whenever prose exists.
    // A manually placed inline mention is never moved or duplicated.
    let clean=text;
    while(true){
      let next=clean;
      if(firstFile())next=next.replace(leadingAnchor,'');
      if(lastFile())next=next.replace(leadingLast,'');
      if(next===clean||!next.trim())break;
      clean=next;
    }
    text=clean;
    function fallbackPosition(t,n){
      if(n===2){const end=t.trimEnd().length;return /[.!?。！？]$/.test(t.slice(0,end))?end-1:end;}
      // In a descriptive shot, place the visual anchor after the subject noun
      // phrase when the phrase can be identified without an LLM.
      const subject=/\b(?:footage|shot|view|portrait|image|video|close-up)\s+of\s+(?:(?:an?|the)\s+)?[^.,;:\n!?]{1,72}?(?=\s+(?:standing|sitting|lying|walking|running|resting|looking|moving|floating|flying|perched|drifting|holding|wearing|breathing|slowly|gently|in|on|at|beside|against|under|near|amid|among)\b|[.,;:\n!?]|$)/iu.exec(t);
      if(subject)return subject.index+subject[0].length;
      // Otherwise attach to the first complete descriptive clause (not a
      // detached first line); if there is no punctuation, append to the text.
      const chunk=/^[^\r\n.!?。！？]+/u.exec(t.trimStart());
      const start=t.length-t.trimStart().length;
      return chunk?start+chunk[0].trimEnd().length:t.trimEnd().length;
    }
    function bind(t,n,ref){
      if(!t.trim())return t;
      if(promptRefNumbers(t).has(n)||(n===1&&/@(?:image|picture|photo)(?![\p{L}\p{N}_])/iu.test(t)))return t;
      const match=ref.exec(t);
      if(match){const pos=match.index+match[0].length;return t.slice(0,pos)+' @image'+n+t.slice(pos);}
      const pos=fallbackPosition(t,n);
      // Parenthesized inline markers are presentation-only and are stripped
      // by model_prompt; they do not change the user's authored scene.
      return t.slice(0,pos)+' (@image'+n+')'+t.slice(pos);
    }
    if(firstFile())text=bind(text,1,frameReference);
    if(lastFile())text=bind(text,2,finalReference);
    return text;
  }
  function ensureInlineReference(ta=q('#ltxPrompt')){
    if(isIngredients())return false;
    if(!ta.value.trim()||(!firstFile()&&!lastFile()))return false;
    const before=ta.value,next=annotatePrepared(before);
    if(next===before)return false;
    // Preserve the unaffected parts, scroll/caret and normal editing behaviour.
    let a=0,b=before.length,c=next.length;
    while(a<b&&a<c&&before[a]===next[a])a++;
    while(b>a&&c>a&&before[b-1]===next[c-1]){b--;c--;}
    ta.setRangeText(next.slice(a,c),a,b,'preserve');
    return true;
  }
  function preparedReady(){return !!q('#ltxPreparedPrompt').value.trim()&&preparedKey===preparedContext()}
  function promptForGeneration(){const text=externalEnhancer()&&preparedReady()?q('#ltxPreparedPrompt').value.trim():q('#ltxPrompt').value.trim();return isIngredients()?ingredientPrompt(text):text}
  function paintEnhancer(){
    q('#ltxEnhanceOptions').hidden=!st.enhance;
    const external=externalEnhancer();q('#ltxExternalEnhance').hidden=!external;
    const select=q('#ltxEnhanceSource');
    const labels={gemma:'Gemma E2B · встроенный LTX',local:'Локальная LLM · '+(localSource?.title||'из раздела LLM'),api:'Через API · '+(apiSource?.model||'из раздела LLM')};
    for(const o of select.options)if(o.text!==labels[o.value])o.text=labels[o.value];
    if(select.value!==st.enhanceSource){select.value=st.enhanceSource;select._studioDrop?.sync();}
    const f=firstFile();
    q('#ltxEnhanceImage').disabled=!f||enhanceBusy||(st.enhanceSource==='local'&&!!localSource&&!localSource.vision);
    q('#ltxEnhanceSourceInfo').textContent=st.enhanceSource==='gemma'?(isFLF()?'Gemma видит первый кадр (официальный граф); переход к последнему опишите в тексте.':'Улучшает текст внутри графа LTX; нужен Gemma E2B.'):
      st.enhanceSource==='local'?(localSource?.installed?'Локально · '+localSource.title+(localSource.vision?' · поддерживает изображения':' · только текст'):'Выберите и установите локальную модель в разделе LLM.'):
      apiSource?.has_key&&apiSource?.model?'API · '+apiSource.name+' · '+apiSource.model+' · запрос только после подтверждения.':'Настройте и сохраните API-профиль в разделе LLM.';
    q('#ltxEnhanceNow').disabled=enhanceBusy;
    q('#ltxEnhanceProgress').hidden=!enhanceBusy;
    select.disabled=enhanceBusy;select._studioDrop?.sync();
    const exists=!!q('#ltxPreparedPrompt').value.trim();
    const ready=preparedReady();
    q('#ltxPreparedBox').hidden=!exists;
    q('#ltxPreparedState').textContent=ready?'готов к генерации':'исходник изменился — проверьте готовый текст';
    q('#ltxUsePrepared').hidden=!exists||ready;
    q('#ltxUsePrepared').disabled=enhanceBusy;
    q('#ltxPreparedPrompt').readOnly=enhanceBusy;
    const preparedClear=q('#ltxPreparedPrompt').closest('.ta-wrap')?.querySelector('.ta-x');if(preparedClear)preparedClear.disabled=enhanceBusy;
    q('#ltxPreparedNote').textContent=ready?'Готовый текст используется без повторного обращения к LLM.':staleWarning;
    const warning=q('#ltxPreview .status');
    if(warning&&(!external||ready)&&[staleWarning,missingWarning,oldWarning].includes(warning.textContent))warning.textContent='';
  }
  async function refreshSources(){
    if(!externalEnhancer())return;
    const mine=++sourceRevision;
    const read=async url=>{try{const r=await fetch(url);return r.ok?await r.json():null}catch{return null}};
    const [loc,api]=await Promise.all([read('/api/agent/status'),read('/api/llmapi')]);
    if(mine!==sourceRevision)return;
    localSource=loc;
    apiSource=api?.profiles?.find(p=>p.id===api.current)||null;
    paintEnhancer();
  }
  async function preparePrompt(){
    if(enhanceBusy||!externalEnhancer())return;
    const idea=isIngredients()?ingredientPrompt(q('#ltxPrompt').value):q('#ltxPrompt').value.trim(),key=preparedContext(),source=st.enhanceSource,duration=st.len(),sound=st.sound;
    const unchanged=()=>preparedContext()===key&&externalEnhancer()&&st.enhanceSource===source;
    if(!(isIngredients()?ingredientAction(idea):plainIdea(idea))){q('#ltxEnhanceStatus').textContent='Напишите сцену в поле промпта.';return}
    const refError=referenceError(idea);if(refError){q('#ltxEnhanceStatus').textContent=refError;return}
    enhanceBusy=true;enhanceController=new AbortController();q('#ltxEnhanceStatus').textContent='Проверяю настройки LLM…';paintEnhancer();
    const signal=enhanceController.signal;
    try{
      await refreshSources();
      if(signal.aborted)throw new DOMException('Stopped','AbortError');
      if(!unchanged())throw Error('Исходник изменился. Повторите запрос.');
      if(source==='local'&&!localSource?.installed)throw Error('Выбранная локальная LLM не установлена. Откройте Настройки LLM.');
      if(source==='api'&&!(apiSource?.has_key&&apiSource?.model))throw Error('Сохраните API-профиль и модель в Настройках LLM.');
      const f=firstFile(),l=lastFile();
      const useImage=!!f&&st.enhanceImage&&(source==='api'||!!localSource?.vision);
      const selected=source==='api'?{...apiSource}:null;
      if(source==='api'){
        const ok=await askYes('Отправить описание'+(useImage?(isMSR()?' и уменьшенные JPEG-превью '+activeIngredients().length+' референсов':isIngredients()?' и уменьшенное JPEG-превью листа референсов':isFLF()?' и два уменьшенных JPEG-превью первого и последнего кадров':' и уменьшенное JPEG-превью первого кадра'):' (без изображения)')+
          ' в '+selected.name+' · '+selected.model+'? Запрос выполняется через выбранный API и может быть платным.','Улучшить промпт','Prompt Enhancer · API');
        if(!ok){q('#ltxEnhanceStatus').textContent='Запрос отменён. Текст сохранён.';return}
        if(!unchanged())throw Error('Исходник изменился. Повторите запрос.');
      }
      if(signal.aborted)throw new DOMException('Stopped','AbortError');
      q('#ltxEnhanceStatus').textContent=source==='local'&&f&&!useImage?'Локальная LLM улучшает текст без изображения…':'Подготавливаю промпт LTX…';
      const image=useImage&&!isMSR()?await fileToDataURL(f,1280):'';
      const ref_images=useImage&&isMSR()?await Promise.all(activeIngredients().map(r=>fileToDataURL(r.file,1024))):[];
      const last_image=useImage&&l?await fileToDataURL(l,1280):'';
      if(signal.aborted)throw new DOMException('Stopped','AbortError');
      if(!unchanged())throw Error('Исходник изменился. Запрос не отправлен.');
      const body={source,prompt:idea,duration,first_frame:!!f,image,sound,last_frame:isFLF(),last_image,variant:st.variant,ref_method:st.refMethod,ref_background:st.refBackground,ref_indexes:isMSR()?activeIngredients().map(r=>r.index):[],ref_images};
      if(selected)Object.assign(body,{confirmed_api:true,api_profile:selected.id,api_model:selected.model,
        api_service:selected.svc||'',api_url:selected.url||''});
      const response=await fetch('/api/ltx/enhance',{method:'POST',headers:{'Content-Type':'application/json'},signal,body:JSON.stringify(body)});
      let out='';
      await readAgentEvents(response,event=>{
        if(event.type==='status')q('#ltxEnhanceStatus').textContent=event.text;
        if(event.type==='delta'){out+=event.text;q('#ltxEnhanceStatus').textContent='Модель пишет промпт… '+out.length+' симв.';}
      });
      if(signal.aborted)throw new DOMException('Stopped','AbortError');
      if(!unchanged())throw Error('Исходник изменился при подготовке. Ответ не применён.');
      out=out.trim().replace(/^```(?:text|prompt)?[ \t]*\r?\n/i,'').replace(/\r?\n```$/,'').trim();
      if(!out)throw Error('Модель не вернула готовый промпт.');
      q('#ltxPreparedPrompt').value=annotatePrepared(out);preparedKey=key;q('#ltxPreparedBox').open=true;
      q('#ltxEnhanceStatus').textContent='Промпт готов. Можно отредактировать и сгенерировать видео.';
      save();
    }catch(e){q('#ltxEnhanceStatus').textContent=e.name==='AbortError'?'Подготовка остановлена. Исходный текст сохранён.':e.message;}
    finally{enhanceBusy=false;enhanceController=null;paintEnhancer();}
  }
  const preview=previewPanel(q('#ltxPreview'),st,{
    dimensions,frameCount,history:true,compactPreview:true,compactPreviewKey:'h3-ltx-preview-height',
    extraLabel:'Модель',extra:()=>st.profile.toUpperCase()+(singlePass()?' · 8 шагов':' · 8+3'),get twoPass(){return !singlePass()},
    historyVariant:()=>st.variant,historyMatch:it=>(it.ltx?.variant||(it.sub?.includes('Первый и последний кадр')?'flf':'i2v'))===st.variant,
    validate:()=>{
      if(!(isIngredients()?ingredientAction(q('#ltxPrompt').value):plainIdea(q('#ltxPrompt').value)))return 'Напишите промпт.';
      const refError=referenceError(promptForGeneration());if(refError)return refError;
      if(enhanceBusy)return 'Дождитесь завершения подготовки промпта.';
      if(externalEnhancer()&&!preparedReady())return q('#ltxPreparedPrompt').value.trim()?staleWarning:missingWarning;
      if(!Number.isFinite(st.dur)||st.dur<1||st.dur>15)return 'Укажите длительность от 1 до 15 секунд.';
      if(st.seedFixed && (!/^\d{1,16}$/.test(st.seed)||!Number.isSafeInteger(Number(st.seed))))return 'Укажите целый Seed от 0 до 9007199254740991.';
      if(!status?.ready){q('#ltxModelCard').open=true;q('#ltxFiles').open=true;refresh();return 'Проверьте «Модели и файлы». После проверки нажмите «Сгенерировать» снова.'}
      return '';
    },
    target:()=>isMSR()?q('#ltxIngredient'+activeIngredients()[0]?.index+' img'):isIngredients()?q('#ltxSheetPreview'):q('#ltxFirst img'),passes:()=>singlePass()?[8]:[8,3],
    real:{url:'/api/generate/ltx',form:()=>{
      const fd=new FormData();
      for(const [k,v] of Object.entries(fields()))fd.append(k,String(v));
      fd.append('prompt',promptForGeneration());
      if(st.seedFixed)fd.append('seed',st.seed);
      projectFields(fd,root._studioProject);
      if(isMSR()){for(const r of activeIngredients())fd.append('ref'+r.index,r.file);}else if(firstFile())fd.append('first',firstFile());
      if(lastFile())fd.append('last',lastFile());
      return fd;
    }},
    meta:()=>({mode:'ltx',prompt:promptForGeneration(),sub:isMSR()?'MSR V2 · Референсы':isIngredients()?'Ingredients · Референсы':isFLF()?'Первый и последний кадр':st.first?'Изображение → видео':'Текст → видео'}),
    onDone:item=>addToLib(item)
  });
  const lk=f=>String(f||'').replaceAll('\\','/').toLowerCase();
  function paintLoraPicker(){
    const select=q('#ltxLoraFile'),previous=select.value,term=q('#ltxLoraSearch').value.toLowerCase().trim(),used=new Set(st.loras.map(x=>lk(x.file)));
    const list=(loraCatalog?.files||[]).filter(x=>!used.has(lk(x.file))&&x.file.toLowerCase().includes(term)&&(x.kind==='ltx'||q('#ltxLoraAll').checked&&x.kind==='unknown'));
    select.replaceChildren(...list.map(f=>new Option(f.file+(f.kind==='unknown'?' · совместимость неизвестна':''),f.file)));
    if(list.some(f=>f.file===previous))select.value=previous;
    select.disabled=!list.length||loraLoading||!!loraCatalog?.locked;select._studioDrop?.sync();
    q('#ltxLoraChoose').disabled=select.disabled||st.loras.length>=3;
    q('#ltxLoraPickerHint').textContent=loraLoading?'Проверяю ComfyUI…':list.length?'Выбирайте обычную LoRA, совместимую с вашим вариантом LTX.':'Нет подходящих свободных LoRA. Проверьте папку loras, поиск или «Показать LoRA неизвестного семейства».';
  }
  function paintLoras(){
    const n=st.loras.filter(x=>x.on&&Number(x.strength)!==0).length;
    q('#ltxLoraCount').textContent=n+' включено · '+st.loras.length+'/3';
    q('#ltxLoraAdd').disabled=st.loras.length>=3||!!loraCatalog?.locked||loraLoading;
    q('#ltxLoraDisk').disabled=!!loraCatalog?.locked||loraCatalog?.local===false;
    q('#ltxLoraRefresh').disabled=loraLoading;
    q('#ltxLoraNotice').textContent=loraCatalog?.locked?'Свои LoRA доступны в расширенном режиме.':loraCatalog?.message||'Настройки сохраняются только в этом проекте LTX.';
    const checked=new Map((status?.own_loras||[]).map(x=>[lk(x.file),x]));
    const h=q('#ltxLoraItems');
    // Avoid replacing slider DOM while the user is dragging: actual rows are updated separately.
    const sig=JSON.stringify(st.loras.map(x=>[x.file,x.on,x.strength]))+'|'+JSON.stringify(status?.own_loras||[]);
    if(h._sig!==sig&&!h._drag){
      h._sig=sig;
      h.innerHTML=st.loras.map((x,i)=>{
        const c=checked.get(lk(x.file)),disabled='',label=!x.on||!Number(x.strength)?'Выключено':c?(c.have?'Доступна в ComfyUI':c.error):'Проверяю…';
        return '<article class="ltx-own-row" data-lora-index="'+i+'"><b>'+esc(x.file)+'</b><div class="hint" style="user-select:text">'+esc(c?.path||'models/loras/'+x.file)+'</div><div class="hint">'+esc(label)+'</div>'
          +'<div class="ltx-own-controls"><label class="hint"><input type="checkbox" data-lora-on '+(x.on?'checked':'')+disabled+'> Включить</label><span class="hint">Сила</span><input aria-label="Сила LoRA" data-lora-slider type="range" min="-2" max="2" step="0.05" value="'+x.strength+'"'+disabled+'><input aria-label="Точное значение силы LoRA" class="dl-in" data-lora-strength type="number" min="-2" max="2" step="0.05" value="'+x.strength+'"'+disabled+'><button class="btn mini" type="button" data-lora-remove>Убрать</button></div></article>';
      }).join('')||'<div class="hint" style="margin:8px 0">Ни одна пользовательская LoRA не подключена.</div>';
    }
    q('#ltxLoraFolders').replaceChildren(...(loraCatalog?.dirs||[]).map(folder=>{
      const b=document.createElement('button');b.type='button';b.className='btn mini';b.textContent='Открыть папку LoRA';b.title=folder;b.onclick=async()=>{try{await postJSON('/api/ltx/loras/open-folder',{folder})}catch(e){toast(e.message)}};return b;
    }));
    if(!q('#ltxLoraPicker').hidden)paintLoraPicker();
  }
  async function refreshLoras(){
    const mine=++loraRevision;loraLoading=true;paintLoras();
    try{
      const r=await fetch('/api/ltx/loras');if(!r.ok)throw Error(await r.text());
      const v=await r.json();if(mine===loraRevision)loraCatalog=v;
    }catch(e){if(mine===loraRevision)loraCatalog={files:null,dirs:[],message:e.message};}
    finally{if(mine===loraRevision){loraLoading=false;paintLoras();}}
  }
  function paint(){
    st.q=String(st.mp)+' МП';
    const [w,h]=dimensions();
    q('#ltxActual').textContent=w+' × '+h+' · '+(w*h/1e6).toFixed(2).replace('.',',')+' МП';
    q('#ltxDurationValue').textContent=st.dur+' с · '+frameCount()+' кадров';
    q('#ltxVae').value=st.vae;q('#ltxVae').disabled=false;q('#ltxVae')._studioDrop?.sync();
    q('#ltxSage').checked=st.sage;q('#ltxSage').disabled=(!status?.sage_available&&!st.sage);
    q('#ltxKitchen').checked=st.kitchen;q('#ltxKitchen').disabled=kitchenCheckBusy;
    for(const b of $$('[data-ltx-aspect]',root)){const on=b.dataset.ltxAspect===st.aspect;b.classList.toggle('on',on);b.setAttribute('aria-pressed',String(on))}
    for(const b of $$('[data-ltx-mp]',root)){const mp=Number(b.dataset.ltxMp),[bw,bh]=dimensions(mp),on=mp===st.mp;
      b.querySelector('span').textContent=bw+'×'+bh;
      b.querySelector('small').textContent=String(mp).replace('.',',')+' МП'+(mp===0.3?' · быстро':mp===0.9?' · баланс':mp===2.1?' · максимум':'');
      b.classList.toggle('on',on);b.setAttribute('aria-pressed',String(on))}
    const previousVariant=root._ltxVariant;root._ltxVariant=st.variant;root.classList.toggle('ltx-flf',isFLF());
    if(root._ltxTabsReady&&previousVariant!==st.variant)window._paintWorkspaceTabs?.();
    q('#ltxFrameInputs').hidden=isIngredients();q('#ltxIngredients').hidden=!isIngredients();
    q('#ltxLast').hidden=!isFLF();
    const duration=q('#ltxDuration');duration.min=isIngredients()?'5':'1';
    if(isIngredients()&&st.dur<5){st.dur=5;duration.value=5;}
    Array.from(duration.nextElementSibling.children).forEach((c,i)=>c.textContent=(isIngredients()?['5 с','7','10','12','15 с']:['1 с','4','8','12','15 с'])[i]);
    const gemma=q('#ltxEnhanceSource').querySelector('option[value=gemma]');gemma.disabled=isIngredients();
    if(isIngredients()&&st.enhanceSource==='gemma')st.enhanceSource='local';
    const ingredientSlots=ingredientFiles(),nextSlot=ingredientSlots.findIndex(f=>!f);
    for(let i=1;i<=4;i++){
      const has=!!ingredientSlots[i-1];q('#ltxIngredientSlot'+i).hidden=!has&&i-1!==nextSlot;q('#ltxIngredientName'+i).hidden=!has;
    }
    q('#ltxIngredientCount').textContent=ingredientSlots.filter(Boolean).length+' из 4';
    q('#ltxRefMethod').value=st.refMethod;q('#ltxRefMethod')._studioDrop?.sync();
    if(!restoring&&st.refBackground&&!ingredientSlots[st.refBackground-1])st.refBackground=0;
    for(let i=1;i<=4;i++){
      const control=q('#ltxRefRole'+i);control.hidden=!isMSR()||!ingredientSlots[i-1];
      for(const b of control.querySelectorAll('button')){const on=(b.dataset.role==='background')===(st.refBackground===i);b.classList.toggle('on',on);b.setAttribute('aria-pressed',String(on));}
    }
    q('#ltxIngredientCard').disabled=nextSlot<0;
    refreshSheet();
    q('#ltxMode').textContent=isMSR()?'MSR V2 · Референсы':isIngredients()?'Ingredients · Референсы':isFLF()?'Первый и последний кадр':st.first?'Изображение → видео':'Текст → видео';
    q('#ltxSubtitle').textContent=isMSR()?'Генерация по референсам · 2 прохода · 8 + 3 шага':isIngredients()?'Генерация по референсам · один проход · 8 шагов':isFLF()?'Первый и последний кадр · локальная генерация · 8 шагов':'Видео по тексту и изображению · локальная генерация · 8 + 3 шага';
    q('#ltxSourceRequired').textContent=isIngredients()?'от 1 до 4 референсов':isFLF()?'обязательны оба кадра':'необязательно';
    q('#ltxSourceHint').textContent=isMSR()?'Загрузите персонажей и предметы. Если есть фото локации, отметьте под ним «Место действия». В остальных карточках оставьте «Персонаж / предмет». Затем опишите, что должно происходить в видео.':isIngredients()?'Добавьте персонажа, локацию или предмет. Программа сама соберёт лист и подставит ссылки в промпт.':isFLF()?'Загрузите оба изображения. Они будут кадрированы по выбранному формату; промпт описывает движение между ними.':'Оставьте пустым для генерации по тексту.';
    q('#ltxPrompt').placeholder=isIngredients()?'Опишите действие, например: персонаж с @image1 идёт по локации с @image2…':isFLF()?'Опишите переход от первого кадра к последнему: движение, путь камеры, свет и звук…':'Опишите действие, движение камеры, свет, обстановку и звук…';
    q('#ltxEnhanceImageLabel').textContent=isMSR()?'Учитывать изображения референсов':isIngredients()?'Учитывать лист референсов':isFLF()?'Учитывать оба кадра':'Учитывать первый кадр';
    q('#ltxSizeHint').textContent=isMSR()?'MSR V2: сначала видео в половинном разрешении, затем увеличение и уточнение деталей. Итоговый размер не меняется.':isIngredients()?'Лист и видео одного размера; один проход. Рекомендуется около 768×448, 5 секунд.':isFLF()?'Однопроходная генерация непосредственно в выбранном размере, без апскейлера.':'Размеры указаны для выбранного формата, с округлением до кратности 64 для двух проходов LTX.';
    for(const button of $$('[data-ltx-variant]',root)){const on=button.dataset.ltxVariant===st.variant;button.classList.toggle('on',on);button.setAttribute('aria-pressed',String(on));}
    q('#ltxSeedRow').hidden=!st.seedFixed;
    q('#ltxSeed').disabled=!st.seedFixed;
    for(const b of $$('[data-ltx-seed]',root)){const on=(b.dataset.ltxSeed==='1')===st.seedFixed;b.classList.toggle('on',on);b.setAttribute('aria-pressed',String(on))}
    const selectedVae=st.vae==='auto'?(st.profile==='q2'?'Conv VAE':'DiffVAE'):(st.vae==='conv'?'Conv VAE':'DiffVAE');
    q('#ltxModelSummary').textContent='LTX 2.5 · '+profileNames[st.profile]+' · '+selectedVae;
    q('#ltxVaeHint').textContent='Выбран: '+selectedVae+(selectedVae==='DiffVAE'?' · выше детализация, больше памяти':' · быстрее, возможна потеря мелких деталей');
    q('#ltxProfileHint').textContent=st.profile==='q2'?'Минимум памяти; качество может быть ниже.':st.profile==='q4'?'Экономит память, хороший вариант для менее мощных видеокарт.':st.profile==='int8'?'Хорошее качество и скорость на совместимой видеокарте; требуется больше памяти, чем GGUF.':'Максимальная точность весов, высокая потребность в памяти.';
    q('#ltxLoadHint').textContent=(st.mp>=1.5||st.dur>6||['int8','bf16'].includes(st.profile))?'Высокая нагрузка: при нехватке VRAM уменьшите разрешение/длительность или выберите более лёгкие веса.':(singlePass()?'Один проход в выбранном разрешении. При слабой видеокарте начните с 0,3–0,9 МП.':'Финальное разрешение: первый проход в половинном размере, затем ×2 и детализация.');
    paintEnhancer();paintLoras();preview();
  }
  function invalidate(){status=null;q('#ltxReady').textContent='Проверяю…';q('#ltxModelStatus').textContent='Проверяю…';q('#ltxKitchenNotice').textContent='Проверяем поддержку движком…';q('#ltxKitchenHelp').hidden=true;refresh();}
  async function refresh(){
    clearTimeout(poll);const mine=++rev;const params=new URLSearchParams({...fields(),image:st.first?'1':'0'});
    q('#ltxCheck').disabled=true;
    try{
      const response=await fetch('/api/ltx/status?'+params);
      if(!response.ok)throw Error(await response.text());
      const data=await response.json();
      if(mine!==rev)return;
      status=data;
      const rows=Array.isArray(data.files)?data.files:[];
      const have=rows.filter(f=>f.have).length, count=rows.length;
      const blocked=data.engine_online===false?'Запустите ComfyUI и проверьте снова':data.quant_runtime?.state==='incompatible'?'Исправьте библиотеки INT8':data.missing_nodes?.length?'Не хватает компонентов ComfyUI':data.own_loras?.some(x=>!x.have)?'Проверьте LoRA':'';
      q('#ltxReady').textContent=blocked||(data.ready?(have+' из '+count+' готовы'):data.message||('Готово '+have+' из '+count));
      q('#ltxModelStatus').textContent=blocked||(data.ready?'✓ Готово':count?have+' из '+count+' готовы':'Не удалось проверить');
      const quant=q('#ltxQuantRuntime');quant.hidden=!data.quant_runtime&&st.profile!=='int8';if(!quant.hidden){const h=q('#ltxQuantBody'), key=JSON.stringify(data.quant_runtime||{});if(h._last!==key){h._last=key;renderQuantRuntime(h,data.quant_runtime,async()=>{await fetch('/api/quant-runtime/status?force=1');h._last=null;await refresh()},true)}if(data.quant_runtime?.state==='incompatible')quant.open=true;}
      q('#ltxSageNotice').textContent=data.sage_available?'Доступен.':'Нода SageAttention не обнаружена. Опция не обязательна; можно генерировать без неё.';q('#ltxSageHelp').hidden=!!data.sage_available||!data.local;
      q('#ltxKitchenNotice').textContent=data.kitchen_hint||(data.kitchen_available?'Доступен: ничего устанавливать не нужно. Не совмещать с Sage.':'Kitchen Attention недоступен в этой копии ComfyUI. Не обязателен.');
      q('#ltxKitchenHelp').hidden=!!data.kitchen_available||!data.local;
      q('#ltxSage').disabled=(!data.sage_available&&!st.sage);
      q('#ltxKitchen').disabled=kitchenCheckBusy;
      const host=q('#ltxFileRows');
      const markup=rows.map(f=>{
        const label=f.have?'✓ Установлено':f.error&&f.checked?'Неполный комплект':f.checked?'Нужно скачать':'Не удалось проверить';
        return '<article class="ltx-file"><div><b>'+esc(f.title)+'</b> <span class="ltx-file-status '+(f.have?'ready':f.checked?'missing':'')+'">'+esc(label)+(f.optional?' · для Prompt Enhancer':'')+'</span></div>'
          +'<div class="hint" style="user-select:text">'+esc(f.selected||f.file)+' · '+(f.size?GB(f.size):'размер неизвестен')+'</div>'
          +'<div class="hint" style="user-select:text">'+esc(f.path||f.target||('models/'+f.category+'/'+f.name))+'</div>'
          +(f.error?'<div class="hint" style="color:var(--warn)">'+esc(f.error)+'</div>':'')
          +'<div class="ltx-actions"><a href="'+esc(f.page)+'" target="_blank" rel="noopener noreferrer">Страница модели</a>'
          +'<button type="button" class="btn mini" data-ltx-copy="'+esc(f.page)+'">Копировать ссылку</button>'
          +(data.local?'<button class="btn mini" type="button" data-local-models="catalog" data-model-role="'+esc(f.role)+'">Выбрать файл</button>'
          +'<button type="button" class="btn mini" data-ltx-folder="'+esc(f.role)+'">Открыть папку</button>':'')
          +(data.local&&!f.have&&f.checked&&!f.gated&&!f.error?'<button type="button" class="btn mini pri" data-ltx-download="'+esc(f.role)+'">Скачать</button>':'')
          +(f.role.startsWith('ltx_dit_')||f.role.startsWith('ltx_vae_')?'<button class="btn mini" type="button" data-ltx-replace="'+(f.role.startsWith('ltx_dit_')?'ltxProfile':'ltxVae')+'">Заменить</button>':'')
          +'</div>'+(f.gated&&!f.have?'<p class="hint">1. Откройте «Страница модели», войдите в Hugging Face и примите условия автора. 2. Скачайте указанный файл. 3. Нажмите «Выбрать файл» или поместите файл в указанный путь. 4. Нажмите «Проверить снова».</p>':'')+(!data.local&&!f.have?'<p class="hint">Поместите модель в соответствующую папку на подключённом сервере ComfyUI.</p>':'')+'</article>';
      }).join('');
      if(host._last!==markup){host.innerHTML=markup||'<p class="hint">Нет сведений о файлах.</p>';host._last=markup;}
      q('#ltxNodes').textContent=data.engine_online===false?'Не удалось подключиться к ComfyUI. Запустите именно используемую копию и нажмите «Проверить снова».':(data.missing_nodes||[]).length?'Компоненты, необходимые для выбранных настроек:':'';
      const nh=q('#ltxNodeActions'), cards=(data.node_help||[]).map(n=>'<article class="ltx-file"><b>'+esc(n.name)+'</b><div class="hint">'+esc(n.hint)+'</div><div class="hint" style="user-select:text">'+esc(n.classes.join(', '))+'</div><div class="ltx-actions"><a href="'+esc(n.url)+'" target="_blank" rel="noopener noreferrer">Инструкция автора</a><button type="button" class="btn mini" data-ltx-copy="'+esc(n.url)+'">Копировать ссылку</button>'+(n.key==='native'?'<button type="button" class="btn mini" data-ltx-node-settings>Настройки движка</button>':data.local?'<button type="button" class="btn mini" data-ltx-node="'+esc(n.key)+'" data-action="open">Открыть папку нод</button>'+(n.auto?'<button type="button" class="btn mini pri" data-ltx-node="'+esc(n.key)+'" data-action="install">Установить ноды</button>':''):'<span class="hint">Установите на подключённом сервере.</span>')+'</div></article>').join('');
      if(nh._last!==cards){nh.innerHTML=cards;nh._last=cards;}

      const missing=rows.filter(f=>!f.have&&f.checked&&!f.gated&&!f.error);
      q('#ltxDownloadAll').hidden=!data.local||!missing.length;
      q('#ltxDownloadAll')._roles=missing.map(f=>f.role);
      if(!data.ready&&mine===rev&&!modelManual){q('#ltxModelCard').open=true;q('#ltxFiles').open=true;}
      paintLoras();if(data.downloading&&root.classList.contains('active'))poll=setTimeout(refresh,8000);
    }catch(e){
      if(mine!==rev)return;status=null;q('#ltxReady').textContent='Не удалось проверить: '+e.message;q('#ltxModelStatus').textContent='Не удалось проверить';q('#ltxKitchenNotice').textContent='Не удалось проверить Kitchen. Запустите ComfyUI и нажмите «Проверить снова».';
    }finally{if(mine===rev)q('#ltxCheck').disabled=false;}
  }
  studioDropdown(q('#ltxRefMethod'),'Как использовать фото');
  q('#ltxRefMethod').onchange=()=>{st.refMethod=q('#ltxRefMethod').value;preparedKey='';if(q('#ltxPreparedPrompt').value.trim())q('#ltxPreparedPrompt').value=annotatePrepared(q('#ltxPreparedPrompt').value);paint();save();invalidate();};
  for(const button of $$('[data-ltx-ref-role]',root))button.onclick=()=>{
    const n=Number(button.dataset.ltxRefRole);
    if(!isMSR()||!ingredientFiles()[n-1])return;
    const next=button.dataset.role==='background'?n:(st.refBackground===n?0:st.refBackground);
    if(next===st.refBackground)return;st.refBackground=next;preparedKey='';paint();save();
  };
  const selectors={ltxProfile:'profile',ltxVae:'vae',ltxAspect:'aspect',ltxMp:'mp',ltxFps:'fps',ltxTile:'tile'};
  for(const [id,key] of Object.entries(selectors)){
    const sel=q('#'+id);
    if(!['aspect','mp'].includes(key))studioDropdown(sel,sel.getAttribute('aria-label')||'Выбрать');
    sel.addEventListener('change',()=>{st[key]=['mp','fps'].includes(key)?Number(sel.value):sel.value;paint();save();
      if(['profile','vae','fps'].includes(key))invalidate();});
  }
  const aspectNames={'16:9':'Горизонт','9:16':'Вертикаль','1:1':'Квадрат','21:9':'Кино'};
  q('#ltxAspectChips').innerHTML=Object.entries(ratios).map(([id,[w,h]])=>{
    const k=18/Math.max(w,h),name=aspectNames[id]||id;
    return '<button type="button" class="chip" data-ltx-aspect="'+id+'" aria-pressed="false"><i class="ar" style="width:'+w*k+'px;height:'+h*k+'px"></i>'+name+(name!==id?' <small>'+id+'</small>':'')+'</button>';
  }).join('');
  q('#ltxSizeChips').innerHTML=[...q('#ltxMp').options].map(o=>'<button type="button" data-ltx-mp="'+o.value+'" aria-pressed="false"><span></span><small></small></button>').join('');
  for(const [host,select,key] of [['#ltxAspectChips','#ltxAspect','ltxAspect'],['#ltxSizeChips','#ltxMp','ltxMp']]){
    q(host).onclick=e=>{const button=e.target.closest('button');if(button){q(select).value=button.dataset[key];q(select).dispatchEvent(new Event('change',{bubbles:true}))}};
  }
  const modelCard=q('#ltxModelCard');
  modelCard.querySelector('summary').addEventListener('click',()=>{modelManual=true});
  modelCard.addEventListener('toggle',()=>{
    modelCard.querySelector('.ltx-fold').firstChild.textContent=modelCard.open?'Свернуть ':'Развернуть ';
    modelCard.querySelector('summary').setAttribute('aria-expanded',String(modelCard.open));
  });
  studioDropdown(q('#ltxLoraFile'),'Выбрать LoRA');
  q('#ltxOwnLoras').addEventListener('toggle',()=>{if(q('#ltxOwnLoras').open&&!loraCatalog&&!loraLoading)refreshLoras()});
  q('#ltxLoraAdd').onclick=async()=>{q('#ltxLoraPicker').hidden=false;q('#ltxLoraSearch').value='';await refreshLoras();paintLoraPicker()};
  q('#ltxLoraRefresh').onclick=()=>{refreshLoras();invalidate()};
  q('#ltxLoraCancel').onclick=()=>{q('#ltxLoraPicker').hidden=true};
  q('#ltxLoraSearch').oninput=paintLoraPicker;q('#ltxLoraAll').onchange=paintLoraPicker;
  q('#ltxLoraChoose').onclick=async()=>{
    const file=q('#ltxLoraFile').value,entry=loraCatalog?.files?.find(x=>x.file===file);
    if(!entry||!['ltx','unknown'].includes(entry.kind)||st.loras.length>=3)return;
    const ok=await askYes('Подтвердите, что это обычная LoRA для вашей LTX 2.5/совместимой LTX 2.3, а не IC-LoRA. Проверьте карточку автора, базовую модель и рекомендуемую силу. Имя: '+file,'Подключить','Своя LoRA');
    if(!ok||st.loras.some(x=>lk(x.file)===lk(file)))return;
    st.loras.push({file,strength:0.8,on:true,confirmed:true});q('#ltxLoraPicker').hidden=true;paintLoras();save();invalidate();
  };
  const lr=q('#ltxLoraItems');
  lr.addEventListener('pointerdown',e=>{if(e.target.matches('[data-lora-slider]'))lr._drag=true});
  window.addEventListener('pointerup',()=>{if(lr._drag){lr._drag=false;paintLoras()}});
  window.addEventListener('pointercancel',()=>{if(lr._drag){lr._drag=false;paintLoras()}});
  lr.addEventListener('input',e=>{
    const row=e.target.closest('[data-lora-index]'),x=row&&st.loras[Number(row.dataset.loraIndex)];if(!x)return;
    if(e.target.matches('[data-lora-slider]')){x.strength=Number(e.target.value);row.querySelector('[data-lora-strength]').value=x.strength;save();}
  });
  lr.addEventListener('change',e=>{
    const row=e.target.closest('[data-lora-index]'),x=row&&st.loras[Number(row.dataset.loraIndex)];if(!x)return;
    if(e.target.matches('[data-lora-on]'))x.on=e.target.checked;
    else if(e.target.matches('[data-lora-strength]')){const v=Number(e.target.value);x.strength=Number.isFinite(v)?Math.max(-2,Math.min(2,v)):0.8;}
    else if(!e.target.matches('[data-lora-slider]'))return;
    paintLoras();save();invalidate();
  });
  lr.addEventListener('click',e=>{const b=e.target.closest('[data-lora-remove]');if(!b)return;st.loras.splice(Number(b.closest('[data-lora-index]').dataset.loraIndex),1);paintLoras();save();invalidate()});
  q('#ltxDuration').oninput=e=>{st.dur=Number(e.target.value)||5;paint();save()};
  q('#ltxSound').onchange=e=>{st.sound=e.target.checked;paint();save();invalidate()};
  q('#ltxEnhance').onchange=e=>{st.enhance=e.target.checked;paint();save();invalidate();refreshSources()};
  studioDropdown(q('#ltxEnhanceSource'),'Источник Prompt Enhancer');
  q('#ltxEnhanceSource').onchange=e=>{st.enhanceSource=e.target.value;paint();save();invalidate();refreshSources()};
  q('#ltxEnhanceImage').onchange=e=>{st.enhanceImage=e.target.checked;paintEnhancer();save()};
  q('#ltxEnhanceNow').onclick=preparePrompt;q('#ltxEnhanceStop').onclick=()=>enhanceController?.abort();
  q('#ltxLlmSettings').onclick=()=>goTo('agent');
  q('#ltxPreparedPrompt').oninput=()=>{paintEnhancer();save()};
  q('#ltxUsePrepared').onclick=()=>{
    if(enhanceBusy||!q('#ltxPreparedPrompt').value.trim())return;
    preparedKey=preparedContext();q('#ltxEnhanceStatus').textContent='Используем готовый текст без повторного запроса.';
    paintEnhancer();save();
  };
  q('#ltxCopyPrepared').onclick=async()=>{try{await navigator.clipboard.writeText(q('#ltxPreparedPrompt').value);toast('Промпт скопирован')}catch(e){toast(e.message)}};
  q('#ltxSage').onchange=e=>{st.sage=e.target.checked;if(st.sage)st.kitchen=false;paint();save();invalidate()};
  q('#ltxKitchenSettings').onclick=()=>goTo('models');
  q('#ltxKitchen').onchange=async e=>{
    if(!e.target.checked){st.kitchen=false;paint();save();invalidate();return;}
    if(!status?.kitchen_available){
      kitchenCheckBusy=true;st.kitchen=false;paint();q('#ltxKitchenNotice').textContent='Проверяем поддержку движком…';
      try{await refresh();}finally{kitchenCheckBusy=false;paint();}
      if(!status?.kitchen_available){
        toast(status?.kitchen_hint||'Kitchen недоступен. Запустите ComfyUI и нажмите «Проверить снова».');
        return;
      }
    }
    st.kitchen=true;st.sage=false;paint();save();invalidate();
  };
  const voice=q('#ltxPrompt').closest('.ta-wrap')?.nextElementSibling;
  if(voice?.classList.contains('mic-ta'))q('#ltxPromptVoice').append(voice);
  const ideaField=q('#ltxPrompt');
  ideaField.oninput=e=>{
    // Paste, dictation and programmatic insertions get an anchor without an extra click.
    // Normal typing is left alone until blur so that manual @ mentions can be edited naturally.
    if(!e.inputType||e.inputType==='insertFromPaste'||e.inputType==='insertReplacementText')ensureInlineReference();
    paintEnhancer();save();
  };
  ideaField.addEventListener('paste',()=>setTimeout(()=>{if(ensureInlineReference()){paintEnhancer();save()}},0));
  ideaField.addEventListener('blur',()=>{if(ensureInlineReference()){paintEnhancer();save()}});
  q('#ltxSeed').oninput=e=>{st.seed=e.target.value.replace(/\D/g,'').slice(0,16);e.target.value=st.seed;save()};
  st._upd=()=>{q('#ltxSeed').value=String(st.seed??'');paint();save();};
  st._applyResultSeed=seed=>{st.seedFixed=true;st.seed=seed;st._upd();revealSeedField(q('#ltxSeed'));};

  root.addEventListener('click',async e=>{
    if(e.target.closest('[data-ltx-node-settings]')){goTo('models');return}
    const n=e.target.closest('[data-ltx-node]');
    if(n){
      const info=q('#ltxNodeInstallStatus');if(info._busy)return;info._busy=true;n.disabled=true;
      try{
        const key=n.dataset.ltxNode, action=n.dataset.action;let plan=await postJSON('/api/ltx/nodes',{key,action:'plan'});
        if(!plan.local)throw Error('Установите расширение на подключённом сервере ComfyUI.');
        if(!plan.nodes_dir){
          const msg='Выберите папку вашего ComfyUI, содержащую main.py и custom_nodes (не папку моделей).';
          const folder=window.pywebview?.api?.pick_folder?await window.pywebview.api.pick_folder(''):await askText(msg,'','Папка ComfyUI');if(!folder)return;
          plan=await postJSON('/api/ltx/nodes',{key,action:'plan',folder:folder.trim()});
        }
        if(!plan.nodes_dir)throw Error('В выбранной папке не найден ComfyUI. Укажите папку с main.py и custom_nodes.');
        if(action==='open'){await postJSON('/api/ltx/nodes',{key,action,folder:plan.nodes_dir});return}
        if(!await askYes('Установить '+plan.name+' в '+plan.target+'? Существующие ноды, модели и PyTorch не заменяются. '+(plan.managed?'Встроенный ComfyUI будет перезапущен.':'После установки перезапустите свой ComfyUI.'),'Установить','Установка нод LTX'))return;
        info.textContent='Устанавливаю '+plan.name+'…';
        const result=await postJSON('/api/ltx/nodes',{key,action,folder:plan.nodes_dir,confirmed_dir:plan.nodes_dir,confirmed:true});
        info.textContent=result.message||'Готово. Нажмите «Проверить снова».';
      }catch(error){info.textContent=error.message;toast(error.message)}
      finally{info._busy=false;n.disabled=false;await refresh()}
      return
    }
    const r=e.target.closest('[data-ltx-replace]');if(r){const button=q('#'+r.dataset.ltxReplace)._studioDrop?.button;if(button){button.scrollIntoView({block:'nearest'});button.focus();button.click()}return}
    const b=e.target.closest('[data-ltx-seed]');if(b){st.seedFixed=b.dataset.ltxSeed==='1';paint();save();return}
    const d=e.target.closest('[data-ltx-download]');if(d){await mdStart([d.dataset.ltxDownload]);refresh();return}
    const f=e.target.closest('[data-ltx-folder]');if(f){try{await postJSON('/api/models/location',{role:f.dataset.ltxFolder,open:true})}catch(e){toast(e.message)}return}
    const c=e.target.closest('[data-ltx-copy]');if(c){try{await navigator.clipboard.writeText(c.dataset.ltxCopy);toast('Ссылка скопирована')}catch(e){toast('Не удалось скопировать: '+e.message)}}
  });
  q('#ltxDownloadAll').onclick=async()=>{const roles=q('#ltxDownloadAll')._roles||[];if(roles.length){await mdStart(roles);refresh()}};
  q('#ltxCheck').onclick=refresh;
  const drop=wireDrop(q('#ltxFirst'),on=>{st.first=on;if(!restoring){preparedKey='';if(on)ensureInlineReference();}paint();save();if(!restoring)invalidate()});
  const lastDrop=wireDrop(q('#ltxLast'),on=>{if(!restoring){preparedKey='';if(on)ensureInlineReference();}paint();save();if(!restoring)invalidate()});
  const ingredientDrops=[1,2,3,4].map(i=>wireDrop(q('#ltxIngredient'+i),on=>{if(restoring)return;preparedKey='';if(!on)q('#ltxIngredientName'+i).value='';paint();save();invalidate()}));
  for(let i=1;i<=4;i++){
    q('#ltxIngredientName'+i).oninput=()=>{preparedKey='';paint();save()};
  }
  q('#ltxIngredientCard').onclick=async()=>{
    if(!RMODE.loaded)await RMODE.load();
    rmPickCards(new Set(),async id=>{
      const index=ingredientFiles().findIndex(f=>!f)+1;
      if(!index)throw Error('Все четыре места заняты. Уберите один референс.');
      const card=RMODE.get(id),images=card?.images.filter(i=>i.on)||[];
      if(!images.length)throw Error('Нет отмеченных изображений в карточке.');
      const files=await Promise.all(images.map(async im=>{const r=await fetch(im.url);if(!r.ok)throw Error('Не удалось открыть фото карточки.');const b=await r.blob();return new File([b],im.file||'reference.png',{type:b.type||'image/png'})}));
      const file=files.length===1?files[0]:await composeSheet(files,1024,768);
      if(!isIngredients()||q('#ltxIngredient'+index)._file)throw Error('Рабочий процесс изменился. Выберите карточку снова.');
      q('#ltxIngredientName'+index).value=[card.name,card.what,card.features].filter(Boolean).join(' · ').slice(0,240);
      fileInto(q('#ltxIngredient'+index),file);
      paint();save();
    },{imagesOnly:true});
  };
  q('#ltxFiles').addEventListener('toggle',()=>{if(q('#ltxFiles').open&&!status&&!q('#ltxCheck').disabled)refresh()});
  document.addEventListener('model-download-progress',e=>{
    if(root.classList.contains('active')){
      const p=e.detail;q('#ltxDownloadStatus').textContent=(p.label||'')+(p.total?' · '+Math.round(100*(p.done||0)/p.total)+'%':'')+(MD_EXTDIR?' · '+MD_EXTDIR:'');
      if(p.state==='done'||p.state==='error')refresh();
    }
  });
  document.addEventListener('model-download-location',e=>{if(root.classList.contains('active'))q('#ltxDownloadStatus').textContent='Сохранение в: '+e.detail});
  root.addEventListener('models-linked',refresh);
  new MutationObserver(()=>{if(root.classList.contains('active')&&!root.classList.contains('studio-starting')){refresh();refreshSources();preview()}}).observe(root,{attributes:true,attributeFilter:['class']});
  // Shared picker closes after linking; refresh the current LTX screen, not other sections.
  $('#localModels')?.addEventListener('close',()=>{if(root.classList.contains('active')){refresh();if(q('#ltxOwnLoras').open)refreshLoras()}});
  function capture(){
    return {settings:fields(),prompt:q('#ltxPrompt').value,seed:st.seed,seedFixed:st.seedFixed,
      first:isIngredients()?null:firstFile()||null,last:lastFile()||null,ingredientFiles:isIngredients()?ingredientFiles():[],ingredientNames:isIngredients()?ingredientNames():[],project:root._studioProject||null,prepared:q('#ltxPreparedPrompt').value,preparedKey,previewResult:root._captureLtxPreview?.()||null};
  }
  function restoreDraft(project,old={}){
    restoring=true;
    try{
      const s=old.settings||{};st.variant=['flf','ingredients'].includes(s.variant)?s.variant:'i2v';st.refMethod=s.ref_method==='ingredients'?'ingredients':'msr';st.refBackground=Number(s.ref_background)||0;try{const a=JSON.parse(s.own_loras||'[]');st.loras=Array.isArray(a)?a.filter(x=>x&&typeof x.file==='string'&&x.confirmed===true&&Number.isFinite(Number(x.strength))).slice(0,3).map(x=>({...x,strength:Math.min(2,Math.max(-2,Number(x.strength))),on:x.on===true})):[]}catch{st.loras=[]}const fallback={profile:'q4',vae:'auto',aspect:'16:9',mp:isIngredients()?0.3:0.9,fps:24,tile:'auto'};
      for(const [id,key] of Object.entries(selectors)){
        const raw=s[key==='mp'?'megapixels':key],sel=q('#'+id);
        const val=[...sel.options].some(o=>o.value===String(raw))?raw:fallback[key];
        sel.value=String(val);st[key]=['mp','fps'].includes(key)?Number(val):String(val);sel._studioDrop?.sync();
      }
      st.dur=Number(s.duration)>=1&&Number(s.duration)<=15?Number(s.duration):5;
      q('#ltxDuration').value=st.dur;
      st.enhance=(s.enhance_enabled??s.enhance)==='1';st.enhanceSource=['gemma','local','api'].includes(s.enhance_source)?s.enhance_source:'gemma';st.enhanceImage=s.enhance_image!=='0';st.sage=s.sage==='1';st.kitchen=s.kitchen==='1';if(st.kitchen)st.sage=false;st.sound=s.sound!=='0';
      q('#ltxEnhanceSource').value=st.enhanceSource;q('#ltxEnhanceSource')._studioDrop?.sync();q('#ltxEnhanceImage').checked=st.enhanceImage;
      q('#ltxEnhance').checked=st.enhance;q('#ltxSage').checked=st.sage;q('#ltxSound').checked=st.sound;
      st.seedFixed=!!old.seedFixed;st.seed=String(old.seed??'');q('#ltxSeed').value=st.seed;
      q('#ltxPrompt').value=old.prompt||'';
      sheetRevision++;sheetFile=null;sheetSources=[];sheetSize='';drop.clear();lastDrop.clear();for(let i=1;i<=4;i++){ingredientDrops[i-1].clear();q('#ltxIngredientName'+i).value=isIngredients()?old.ingredientNames?.[i-1]||'':'';if(isIngredients()&&old.ingredientFiles?.[i-1] instanceof File)fileInto(q('#ltxIngredient'+i),old.ingredientFiles[i-1]);}if(old.first instanceof File&&!isIngredients())fileInto(q('#ltxFirst'),old.first);
      if(isFLF()&&old.last instanceof File)fileInto(q('#ltxLast'),old.last);
      ensureInlineReference();
      q('#ltxPreparedPrompt').value=old.prepared||'';preparedKey=migratePreparedKey(old.preparedKey);
      if((isIngredients()&&activeIngredients().length&&q('#ltxPreparedPrompt').value.trim())||(preparedReady()&&q('#ltxFirst')._file))q('#ltxPreparedPrompt').value=annotatePrepared(q('#ltxPreparedPrompt').value);
      setVideoProject(root,project||null);root._ltxPendingPreview=old.previewResult||null;
    }finally{restoring=false;paint();save();}
  }
  const busy=()=>restoring||enhanceBusy||projectHomeBusy(root);
  installProjectDraftStore(root,'ltx',async()=>capture(),async(project,draft)=>{
    restoreDraft(project,draft);root._showStudioEditor();invalidate();
  },busy);
  async function create(quick){
    if(busy()){toast('Дождитесь завершения генерации или восстановления черновика.');return;}
    const reset=async()=>{
      try{await root._studioHomeStash();}catch(e){toast(e.message);return;}
      const project=quick?null:await newWorkspaceProject();if(!quick&&!project)return;
      restoreDraft(project,{settings:{variant:st.variant}});root._showStudioEditor();invalidate();
    };
    if(root._studioProject||q('#ltxPrompt').value.trim()||q('#ltxFirst')._file||ingredientFiles().some(Boolean))
      confirmBox('Начать новую работу?',root._studioProject?'Текущий именованный черновик останется в списке проектов.':'Текущий неназванный черновик будет заменён.','Продолжить',reset);
    else await reset();
  }
  async function importProject(file,handle){
    if(!file||busy()){if(file)toast('Дождитесь завершения операции.');return;}
    confirmBox('Загрузить проект?','Текущий редактор будет заменён проектом LTX из файла. Именованный черновик сохраняется.','Загрузить',async()=>{
      try{
        const files=await zipRead(file);
        if(!files['project.json'])throw Error('В файле нет project.json.');
        const meta=JSON.parse(await files['project.json'].text());
        if(meta.app!=='h3ltx')throw Error('Это проект другого раздела.');
        await root._studioHomeStash();
        const existing=meta.project;
        const name=recentProjectName(file.name);
        const project=existing&&/^[A-Za-z0-9]{1,32}$/.test(existing.id||'')?
          {...existing,name}:{id:crypto.randomUUID().replace(/-/g,''),name,folder:name};
        const source=meta.source&&files[meta.source];
        const first=source?new File([source],meta.source.split('/').pop(),{type:mimeByName(meta.source)}):null;
        const end=meta.lastSource&&files[meta.lastSource];const last=end?new File([end],meta.lastSource.split('/').pop(),{type:mimeByName(meta.lastSource)}):null;
        const refFiles=(meta.ingredientSources||[]).slice(0,4).map(path=>path&&files[path]?new File([files[path]],path.split('/').pop(),{type:mimeByName(path)}):null);
        restoreDraft(project,{settings:meta.settings,prompt:meta.prompt,seed:meta.seed,seedFixed:meta.seedFixed,first,last,ingredientFiles:refFiles,ingredientNames:meta.ingredientNames||[],prepared:meta.prepared,preparedKey:meta.preparedKey});
        await rememberRecentProject('ltx',file,handle,project.id);
        root._showStudioEditor();invalidate();toast('Проект LTX открыт');
      }catch(e){toast('Не получилось загрузить: '+e.message)}
    });
  }
  q('#ltxLoadProject').onchange=e=>{const file=e.target.files[0];e.target.value='';if(file)importProject(file)};
  q('#ltxSaveProject').onclick=async e=>{
    if(busy()){toast('Дождитесь завершения генерации.');return;}
    const btn=e.currentTarget;btn.disabled=true;
    try{
      const name=(root._studioProject?.name||'LTX 2.5').replace(/[\\/:*?"<>|]+/g,'_');
      const dest=await chooseProjectDestination('ltx',name+'.h3ltx','Проект LTX 2.5','.h3ltx');
      if(!dest)return;
      const d=capture(),title=recentProjectName(dest.name);
      const project=root._studioProject?{...root._studioProject,name:title}:{id:crypto.randomUUID().replace(/-/g,''),name:title,folder:title};
      const meta={app:'h3ltx',project,settings:d.settings,prompt:d.prompt,seed:d.seed,seedFixed:d.seedFixed,source:'',lastSource:'',prepared:d.prepared,preparedKey:d.preparedKey};
      const entries=[];
      if(d.first){meta.source='files/'+d.first.name.replace(/[\\/:*?"<>|]+/g,'_');entries.push({name:meta.source,blob:d.first});}
      if(d.last){meta.lastSource='last/'+d.last.name.replace(/[\\/:*?"<>|]+/g,'_');entries.push({name:meta.lastSource,blob:d.last});}
      if(isIngredients()){meta.ingredientNames=d.ingredientNames;meta.ingredientSources=d.ingredientFiles.map((file,i)=>{if(!file)return null;const path='ingredients/'+(i+1)+'/'+file.name.replace(/[\\/:*?"<>|]+/g,'_');entries.push({name:path,blob:file});return path});}
      entries.push({name:'project.json',blob:new Blob([JSON.stringify(meta)],{type:'application/json'})},{name:'prompt.txt',blob:new Blob([d.prompt],{type:'text/plain;charset=utf-8'})});
      const zip=await zipMake(entries);await saveRecentProject('ltx',zip,dest,project.id);
      setVideoProject(root,project);await root._studioHomeStash();save();toast('Проект LTX сохранён: '+dest.name);
    }catch(e){toast('Не получилось сохранить: '+e.message)}finally{btn.disabled=false;}
  };
  q('#ltxSaveProject').classList.add('studio-project-save');
  mountStudioHome(root,create,()=>q('#ltxLoadProject').click(),importProject);
  const home=q('.studio-home');
  home.insertAdjacentHTML('afterbegin','<div class="ltx-home-modes" aria-label="Режимы LTX"><button type="button" data-ltx-variant="i2v" aria-pressed="true" class="ltx-home-mode on"><b>Image / Text-to-Video</b><small>Изображение → видео или генерация по тексту</small><span class="hint">Рабочий режим</span></button><button type="button" data-ltx-variant="ingredients" aria-pressed="false" class="ltx-home-mode"><b>Референсы · MSR V2</b><small>Персонажи, предметы и локации</small><span class="hint">Рабочий режим</span></button><button type="button" data-ltx-variant="flf" aria-pressed="false" class="ltx-home-mode"><b>Первый и последний кадр</b><small>Движение между двумя изображениями</small><span class="hint">Рабочий режим</span></button></div>');
  let switching=false;
  root._ltxBusy=()=>busy()||switching;
  async function navigationAvailable(){
    // Guard active generation/Enhancer, but recover missed terminal events.
    // Never clear queue state based on the ComfyUI queue alone: saving may still be going.
    for(let i=0;restoring&&i<50;i++)await new Promise(resolve=>setTimeout(resolve,100));
    if(restoring||enhanceBusy){toast('Дождитесь восстановления черновика или завершения Prompt Enhancer.');return false;}
    const controls=[...generationControls.entries()].filter(([button])=>root.contains(button));
    if(controls.some(([,c])=>c.sending)){toast('Дождитесь отправки задания LTX.');return false;}
    const ids=new Set(QUEUE.filter(j=>j.mode==='ltx'&&['queued','running'].includes(j.state)).map(j=>j.id));
    for(const [,c] of controls)for(const id of c.jobs)ids.add(id);
    const previewId=root._ltxPreviewRun?.();if(previewId)ids.add(previewId);
    if(!ids.size&&!projectHomeBusy(root))return true;
    try{
      const info=await postJSON('/api/ltx/navigation-status',{ids:[...ids]});
      if(!Array.isArray(info.active))throw Error('Не удалось проверить состояние генерации.');
      const active=new Set(info.active);
      if(active.size){toast('Дождитесь завершения генерации и сохранения видео LTX.');return false;}
      for(const id of ids){
        const item=info.results?.[id], event=item?{type:'done',prompt_id:id,item,items:[item]}:{type:'error',prompt_id:id,message:'Задание больше не выполняется. Проверьте библиотеку.'};
        const job=QUEUE.find(j=>j.id===id&&j.mode==='ltx');
        if(job&&['queued','running'].includes(job.state)){
          try{qHandle(event)}catch(e){job.state=item?'done':'error';if(item)job.itemId=item.id;else job.msg=event.message}
        }
        if(item&&!byId(item.id))addToLib(normItem(item),new Date(item.date));
        root._ltxFinishLostEvent?.(id,item);
      }
      renderGenerationControls();
      if(projectHomeBusy(root)){toast('Дождитесь восстановления черновика LTX.');return false;}
      return true;
    }catch(e){toast('Не удалось проверить состояние LTX: '+e.message);return false}
  }
  async function switchMode(next,openEditor=false){
    if(!['i2v','flf','ingredients'].includes(next)||switching)return false;
    if(next===st.variant){
      if(openEditor){goTo('ltx');root._showStudioEditor();}
      return true;
    }
    switching=true;
    try{
      if(!await navigationAvailable())return false;
      // WIP restores independently of the shared project store; wait for the latter
      // during app startup rather than rejecting an immediate tab click.
      if(root._studioProject?.id){
        for(let i=0;!MEM.ready&&i<40;i++)await new Promise(resolve=>setTimeout(resolve,100));
        await root._studioHomeStash();
      }
      const old=capture();await WIP.update('ltx-mode-'+st.variant,()=>old);
      const draft=await WIP.get('ltx-mode-'+next);
      restoreDraft(draft?.project||null,draft||{settings:{variant:next}});
      if(openEditor){goTo('ltx');root._showStudioEditor();}
      else {invalidate();root._refreshOrganizedHome?.();}
      window._paintWorkspaceTabs?.();return true;
    }catch(e){toast('Не удалось переключить режим: '+e.message);return false}
    finally{switching=false;}
  }
  root._activateLtxTab=next=>switchMode(next,true);
  for(const btn of $$('[data-ltx-variant]',root))btn.onclick=()=>switchMode(btn.dataset.ltxVariant);

  // Explicit selection in the video menu returns to the mode/project screen.
  // Keep programmatic/library/history navigation in the editor as before.
  root._openLtxWelcome=async()=>{
    if(!home.hidden){root._refreshOrganizedHome?.();return;}
    if(switching)return;
    switching=true;
    try{
      if(await navigationAvailable()){await q('.studio-projects-back').onclick();return;}
      // Only show the chooser; don't reset/stash the editor while busy.
      if(!restoring){root.classList.add('studio-starting');home.hidden=false;q('.studio-project-toolbar').hidden=true;root._refreshOrganizedHome?.();q('.studio-home-status').textContent='Текущий процесс сохранён на своей вкладке. Для перехода в другой режим дождитесь окончания операции.';}
    }
    catch(e){toast('Не удалось открыть режимы LTX: '+e.message)}
    finally{switching=false;}
  };
  const showEditor=root._showStudioEditor;
  root._showStudioEditor=()=>{showEditor();if(root._ltxPendingPreview){root._restoreLtxPreview?.(root._ltxPendingPreview);root._ltxPendingPreview=null;}invalidate();refreshSources();window._paintWorkspaceTabs?.();};
  WIP.get('ltx').then(old=>{
    if(old){
      let project=old.project||null;
      // The previous build did not contain project metadata, so its existing draft is unnamed.
      if(project&&!/^[A-Za-z0-9]{1,32}$/.test(project.id||''))project=null;
      restoreDraft(project,old);
    }else{restoring=false;paint();}
  }).finally(()=>{restoring=false;root._ltxTabsReady=true;root._refreshOrganizedHome?.();paint();window._paintWorkspaceTabs?.();});
  paint();
})();
