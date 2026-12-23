(() => {
  const $=id=>document.getElementById(id), dialog=$('model-settings'), form=$('settings-form');
  const remote=document.body.classList.contains('phone'),remoteStatus='/api/settings/remote/status';
  let permission=null,permissionBusy=false,polling=false,permissionTimer=0;
  const token=document.querySelector('meta[name="local-token"]').content;
  const inputs=[...form.querySelectorAll('[data-field]')];
  const numberFields=new Set(inputs.filter(el=>el.type==='range').map(el=>el.dataset.field));
  const boolFields=new Set(['face_enabled','release_after_turn','preload_brain']);
  // These are editable starting points, not measured performance promises.
  // Never choose a provider or turn on an engine, cloud profile, or desktop access.
  const presets={
    speed:{context_tokens:1536,max_reply_tokens:80,max_chunk_chars:84,keep_alive:120,face_motion:'half'},
    balanced:{context_tokens:2048,max_reply_tokens:128,max_chunk_chars:140,keep_alive:120,face_motion:'auto'},
    quality:{context_tokens:3072,max_reply_tokens:192,max_chunk_chars:180,keep_alive:120,face_motion:'auto'}
  };
  const units={face_size:' px',context_tokens:' tokens',max_reply_tokens:' tokens',keep_alive:' s',end_silence_ms:' ms',max_recording_seconds:' s',max_chunk_chars:' chars',whisper_threads:' threads'};
  const voiceNames={system:'Windows voice',kokoro:'Kokoro',qwen:'Qwen clone',flite:'Flite',off:'Text only'};
  let snapshot=null, saving=false, generation=0, confirmingReset=false;
  const say=(message,error=false)=>{$('settings-status').textContent=message;$('settings-status').classList.toggle('error',error);};
  function getField(el){
    const key=el.dataset.field;
    return numberFields.has(key)?Number(el.value):boolFields.has(key)?(el.type==='checkbox'?el.checked:el.value==='true'):el.value;
  }
  function setField(el,value){if(el.type==='checkbox')el.checked=value;else el.value=String(value);}
  function changes(){
    if(!snapshot)return {};
    return Object.fromEntries(inputs.map(el=>[el.dataset.field,getField(el)]).filter(([key,value])=>snapshot.pending[key]!==value));
  }
  function controls(){
    const locked=!snapshot||saving||snapshot.damaged||(remote&&!permission?.unlocked);
    for(const el of inputs)el.disabled=locked;
    $('settings-preset').disabled=locked;$('settings-preset-apply').disabled=locked||!Object.hasOwn(presets,$('settings-preset').value);
    for(const el of form.querySelectorAll('output[data-value]')){
      const field=el.dataset.value;const value=getField($('setting-'+field));el.textContent=field==='whisper_threads'&&value===0?'Auto':value+(units[field]||'');
    }
    if(snapshot){
      $('setting-kokoro_speaker').disabled=locked||getField($('setting-voice_provider'))!=='kokoro';
      $('setting-release_after_turn').disabled=locked||getField($('setting-voice_provider'))!=='qwen';
      for(const key of ['face_size','face_motion','face_renderer'])$('setting-'+key).disabled=locked||!getField($('setting-face_enabled'));
    }
    const dirty=Object.keys(changes()).length>0;
    if(snapshot)$('settings-pending').textContent=dirty?'Unsaved changes':snapshot.restart_required?'Restart needed':'Current settings';
    $('settings-save').disabled=locked||!dirty;
    $('settings-enroll').disabled=saving||dirty;
    $('settings-personal').disabled=saving||dirty||snapshot?.memory_enabled==null;
    $('settings-reset').disabled=!snapshot||saving||!snapshot.overrides.length&&!snapshot.damaged;
    $('settings-close').disabled=saving;$('settings-view-photo').disabled=remote||!snapshot?.photo||saving;
    $('settings-content').hidden=remote&&!permission?.unlocked;
    $('settings-remote-host').hidden=remote;$('settings-remote-device').hidden=!remote;
    $('settings-remote-grant').disabled=permissionBusy||polling||saving||!permission?.connected;
    $('settings-remote-revoke').disabled=permissionBusy||polling||saving||!permission?.remaining_seconds;
    $('settings-remote-unlock').disabled=permissionBusy||polling||saving||!permission?.available||!/^\d{6}$/.test($('settings-device-code').value);
    $('settings-remote-end').hidden=!permission?.unlocked;$('settings-remote-end').disabled=permissionBusy||polling||saving;
    $('settings-remote-unlock').hidden=!!permission?.unlocked;$('settings-device-code').hidden=!!permission?.unlocked;
  }
  async function request(route,body){
    const response=await fetch(route,{signal:AbortSignal.timeout(15000),headers:{'X-Local-Token':token,...(body?{'Content-Type':'application/json'}:{})},...(body?{method:'POST',body:JSON.stringify(body)}:{})});
    const data=await response.json();if(!response.ok){const err=new Error(data.error||'Local settings request failed.');err.status=response.status;throw err;}return data;
  }
  function modelOptions(data){
    const select=$('setting-model');
    select.replaceChildren();
    const choices=[...new Set([data.pending.model,data.active.model,...data.models])];
    for(const name of choices){
      const option=document.createElement('option');option.value=name;option.textContent=name+(name===data.active.model?' · active':'');select.append(option);
    }
    $('settings-model-ready').textContent=data.models_reachable?'Only models installed locally are offered.':'Ollama model list not reachable; current selection kept.';
  }
  function setAvailability(id,ready,current,labels){
    for(const option of $(id).options){
      const name=option.value, ok=ready[name]||String(current)===name;
      option.disabled=!ok;
      if(!option.dataset.label)option.dataset.label=option.textContent;
      option.textContent=option.dataset.label+(ok?'':' · install first');
    }
    $(labels).textContent=Object.values(ready).some(v=>!v)?'Unavailable choices need installation or setup from the tray.':'Local components available.';
  }
  function show(data){
    snapshot=data;modelOptions(data);
    setAvailability('setting-voice_provider',Object.fromEntries(['system','off','flite','kokoro','qwen'].map(k=>[k,data.ready[k]])),data.pending.voice_provider,'settings-voice-ready');
    if(data.ready.qwen_installed&&!data.ready.voice_sample)$('settings-voice-ready').textContent='Qwen installed: record an authorized voice in Set up my clone.';
    setAvailability('setting-preview_provider',{whisper:true,sherpa:data.ready.sherpa},data.pending.preview_provider,'settings-preview-ready');
    setAvailability('setting-face_enabled',{false:true,true:data.ready.face},data.pending.face_enabled,'settings-face-ready');
    for(const el of inputs)setField(el,data.pending[el.dataset.field]);
    $('settings-active-model').textContent=data.active.model;
    $('settings-active-voice').textContent=voiceNames[data.active.voice_provider]||data.active.voice_provider;
    $('settings-active-face').textContent=data.active.face_enabled?'TalkingHead':'Animated robot';
    $('settings-active-speech').textContent=data.active.preview_provider==='sherpa'?'Whisper + Sherpa':'Whisper';
    $('settings-reference-status').textContent=(data.ready.voice_sample?'Voice sample saved':'Voice sample not saved')+' · '+(data.photo?'Portrait saved':'No personal portrait (stock sample if face enabled)');
    $('settings-connect-status').textContent=data.connect_enabled?'Enabled on the host':'Disabled on the host';
    $('settings-memory-status').textContent=data.memory_enabled==null?'Unavailable in this session':data.memory_enabled?'Saved memory enabled':'Saved memory disabled';
    if(data.damaged)say('Saved preferences could not be read. Restore launch defaults to recover.',true);
    controls();
  }
  function clearPhoto(){$('settings-photo').removeAttribute('src');$('settings-photo').hidden=true;$('settings-photo-status').textContent='';}
  const permissionStatus=()=>$(remote?'settings-remote-device-status':'settings-remote-host-status');
  function renderPermission(data){
    permission=data;const minutes=Math.ceil((data.remaining_seconds||0)/60);
    if(remote){
      if(!data.unlocked){snapshot=null;clearPhoto();}
      permissionStatus().textContent=data.unlocked?'Module editing unlocked for up to '+minutes+' min. Save changes for the next host restart.':
        data.available?'Enter the module settings code shown on the PC.':'Module editing is locked. Generate a code on the Windows dashboard.';
    }else{
      $('settings-remote-code').textContent=data.code||'';$('settings-remote-code').hidden=!data.code;
      permissionStatus().textContent=!data.connected?'Enable Global Connect in the Windows tray first.':
        data.claimed?'Module editing unlocked on one paired device for up to '+minutes+' min.':
        minutes?'Code expires in about '+minutes+' min.':'Remote module editing is off.';
    }
    controls();
  }
  function losePermission(err){
    if(remote&&err.status===403){permission=null;snapshot=null;permissionStatus().textContent=err.message;controls();}
  }
  async function loadSettings(id){
    say('Loading local model settings…');
    try{const data=await request('/api/settings');if(generation===id&&dialog.open&&(!remote||permission?.unlocked)){say('');show(data);}}
    catch(err){if(generation===id){say(err.message,true);losePermission(err);}}
  }
  async function refreshPermission(id){
    if(id!==generation||!dialog.open)return;
    if(!saving&&!permissionBusy&&!polling){
      polling=true;controls();
      try{
        const data=await request(remoteStatus);
        if(id!==generation||!dialog.open)return;
        renderPermission(data);
        if(remote&&data.unlocked&&!snapshot)await loadSettings(id);
      }catch(err){if(id===generation){permissionStatus().textContent=err.message;if(remote){permission=null;snapshot=null;}}}
      finally{if(id===generation){polling=false;controls();}}
    }
    if(id===generation&&dialog.open){clearTimeout(permissionTimer);permissionTimer=setTimeout(()=>refreshPermission(id),5000);}
  }
  async function permissionAction(action,body={}){
    if(permissionBusy||polling||saving||!dialog.open)return;
    const id=generation;permissionBusy=true;controls();
    try{
      const data=await request('/api/settings/remote/'+action,body);
      if(id!==generation||!dialog.open)return;
      $('settings-device-code').value='';renderPermission(data);
      if(remote&&data.unlocked&&!snapshot)await loadSettings(id);
    }catch(err){if(id===generation){permissionStatus().textContent=err.message;losePermission(err);}}
    finally{if(id===generation){permissionBusy=false;controls();}}
  }
  $('settings-preset').addEventListener('change',controls);
  $('settings-preset-apply').addEventListener('click',()=>{
    const value=$('settings-preset').value;
    if($('settings-preset-apply').disabled||!snapshot||!Object.hasOwn(presets,value))return;
    for(const [key,setting] of Object.entries(presets[value]))setField($('setting-'+key),setting);
    $('settings-preset-note').textContent='Preset staged in sliders. Review changes, then save for next start. Actual speed and quality depend on hardware and models.';
    confirmingReset=false;$('settings-reset').textContent='Restore launch defaults';controls();
  });
  $('settings-device-code').addEventListener('input',controls);
  $('settings-remote-grant').addEventListener('click',()=>permissionAction('grant'));
  $('settings-remote-revoke').addEventListener('click',()=>permissionAction('revoke'));
  $('settings-remote-unlock').addEventListener('click',()=>permissionAction('unlock',{code:$('settings-device-code').value}));
  $('settings-remote-end').addEventListener('click',()=>permissionAction('end'));
  $('settings-open').addEventListener('click',async()=>{
    if(dialog.open||!window.cloneCapture?.available())return;
    const id=++generation;snapshot=null;permission=null;confirmingReset=false;$('settings-preset').value='';$('settings-preset-note').textContent='Nothing changes until you save and restart.';$('settings-reset').textContent='Restore launch defaults';clearPhoto();say('');dialog.showModal();controls();
    if(!remote)void loadSettings(id);
    void refreshPermission(id);
  });
  $('settings-enroll').addEventListener('click',()=>{if(saving||Object.keys(changes()).length)return;dialog.close();$('clone-setup-open').click();});
  $('settings-personal').addEventListener('click',()=>{if(remote||saving||Object.keys(changes()).length)return;dialog.close();$('personal').open=true;$('personal').scrollIntoView({block:'start'});});
  $('settings-close').addEventListener('click',()=>{if(!saving)dialog.close();});
  dialog.addEventListener('cancel',event=>{if(saving)event.preventDefault();});
  function closeSettings(){
    generation++;clearTimeout(permissionTimer);snapshot=null;permission=null;permissionBusy=polling=false;clearPhoto();
    $('settings-device-code').value='';$('settings-remote-code').textContent='';$('settings-remote-code').hidden=true;permissionStatus().textContent='';controls();
  }
  dialog.addEventListener('close',closeSettings);
  window.addEventListener('pagehide',closeSettings);
  document.addEventListener('visibilitychange',()=>{if(remote&&document.hidden&&dialog.open&&!saving)dialog.close();});
  form.addEventListener('input',()=>{confirmingReset=false;$('settings-reset').textContent='Restore launch defaults';controls();});
  form.addEventListener('submit',async event=>{
    event.preventDefault();if(saving||!snapshot||!Object.keys(changes()).length)return;
    saving=true;controls();say('Saving local preferences…');
    try{const data=await request('/api/settings/save',{revision:snapshot.revision,changes:changes()});show(data);say('Saved locally. Stop and Start Antitype from the tray, or restart your PowerShell launch, to apply the changes.');}
    catch(err){say(err.message,true);losePermission(err);}
    finally{saving=false;controls();}
  });
  $('settings-reset').addEventListener('click',async()=>{
    if(!snapshot||saving)return;
    if(!confirmingReset){confirmingReset=true;$('settings-reset').textContent='Confirm restore';return;}
    saving=true;controls();
    try{
      await request('/api/settings/reset',{revision:snapshot.revision});show(await request('/api/settings'));say('Browser preferences cleared. Restart to use original launch and tray settings.');
    }catch(err){say(err.message,true);losePermission(err);}
    finally{saving=false;confirmingReset=false;$('settings-reset').textContent='Restore launch defaults';controls();}
  });
  $('settings-view-photo').addEventListener('click',async()=>{
    if(remote)return;
    const id=generation;
    try{
      const response=await fetch('/api/settings/portrait',{headers:{'X-Local-Token':token},signal:AbortSignal.timeout(10000)});
      if(!response.ok)throw new Error('No preview available. Add a JPEG or PNG in Set up my clone.');
      const blob=await response.blob(),reader=new FileReader();
      reader.onload=()=>{if(generation!==id)return;$('settings-photo').src=reader.result;$('settings-photo').hidden=false;$('settings-photo-status').textContent='Original reference — not modified by the animation model.';};
      reader.readAsDataURL(blob);
    }catch(err){if(generation===id)$('settings-photo-status').textContent=err.message;}
  });
  controls();
})();
