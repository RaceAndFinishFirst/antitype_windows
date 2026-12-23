(() => {
  const $ = id => document.getElementById(id), dialog = $('clone-setup');
  const token = document.querySelector('meta[name="local-token"]').content, recorder = window.cloneCapture;
  const remote = document.body.classList.contains('phone'), remoteStatus = '/api/clone/remote/status';
  let session=0, permissionTimer=0, permission=null, permissionBusy=false, polling=false;
  const passages = [
    "Every morning I take a moment to think about what matters most. I enjoy learning new things, meeting people, and finding better ways to solve everyday problems.",
    "A few clouds floated above the quiet town. As the sun came out, we walked down to the river, talked about our plans, and watched the water.",
    "Hello there, it's great to meet you. I hope you're having a wonderful day. Let's take our time, ask good questions, and see what we can discover together."
  ];
  const extended = [
    "Every morning I take a moment to think about what matters most. I enjoy learning new things, meeting people, and finding better ways to solve everyday problems. Sometimes the best ideas come from a simple conversation. When things get busy, I try to slow down, stay curious, and take the next step.",
    "A few clouds floated above the quiet town. As the sun came out, we walked down to the river, talked about our plans, and watched the water. A little farther along, we stopped for coffee and waved to a friend. It was a peaceful morning, and a lovely way to start the day.",
    "Hello there, it's great to meet you. I hope you're having a wonderful day. Let's take our time, ask good questions, and see what we can discover together. If something is confusing, we can talk through it one step at a time. I'm happy to explore new ideas and hear what you think."
  ];
  const length=()=>Number($('clone-length').value)===25?25:15;
  const passage=()=> (length()===25?extended:passages)[Number($('clone-passage').value)];
  const duration=(seconds,max=length())=>{$('clone-duration').textContent=seconds.toFixed(1)+' s / '+max+' s';};
  let previousVoice=false, confirmingRestore=false;
  let generation=0, mode='', capture=null, camera=null, cameraTimer=0, voice='', photo='', audioURL='', saving=false, loaded=false;
  const transcript=$('clone-transcript'), playback=$('clone-playback'), video=$('clone-camera');
  function note(kind,message,error=false){
    const node=$('clone-'+kind+'-status');node.textContent=message;node.classList.toggle('error',error);
  }
  function controls(){
    const idle=!mode&&!saving;
    $('clone-record').disabled=!idle||!loaded;
    $('clone-stop').disabled=mode!=='recording'||!!capture?.stopping;
    $('clone-passage').disabled=!idle||!!voice;
    $('clone-length').disabled=!idle||!!voice;
    $('clone-restore-voice').hidden=!previousVoice;
    $('clone-restore-voice').disabled=!idle||!loaded||!!voice||!previousVoice;
    transcript.disabled=mode==='recording'||mode==='mic-opening'||saving;
    $('clone-open-camera').disabled=!idle||!loaded;
    $('clone-take-photo').disabled=mode!=='camera'||!video.videoWidth;
    $('clone-close-camera').disabled=mode!=='camera'&&mode!=='camera-opening';
    $('clone-photo-file').disabled=!idle||!loaded;
    $('clone-save-voice').disabled=!idle||!loaded||!voice||!transcript.value.trim()||!$('clone-voice-consent').checked;
    $('clone-save-photo').disabled=!idle||!loaded||!photo||!$('clone-photo-consent').checked;
    $('clone-close').disabled=saving;
    playback.inert=!idle;
    $('clone-grid').hidden=remote&&!loaded;
    $('clone-remote-grant').disabled=permissionBusy||polling||!permission?.connected;
    $('clone-remote-revoke').disabled=permissionBusy||polling||!permission?.remaining_seconds;
    $('clone-remote-unlock').disabled=permissionBusy||polling||!permission?.available||!/^\d{6}$/.test($('clone-training-code').value);
    $('clone-remote-end').hidden=!permission?.unlocked;
    $('clone-remote-end').disabled=permissionBusy||polling||saving;
    $('clone-remote-unlock').hidden=!!permission?.unlocked;
    $('clone-training-code').hidden=!!permission?.unlocked;
    $('clone-remote-device').hidden=!remote;
    $('clone-remote-host').hidden=remote;
  }
  function showStored(data){
    previousVoice=data.voice_previous===true;confirmingRestore=false;$('clone-restore-voice').textContent='Restore previous voice sample';
    for(const kind of ['voice','photo']){
      const chip=$('clone-'+kind+'-saved'), saved=data[kind+'_saved'];
      chip.textContent=saved?'Saved on PC':'Not set up';chip.classList.toggle('saved',saved);
    }
  }
  async function api(route,body){
    const response=await fetch(route,{signal:AbortSignal.timeout(15000),headers:{'X-Local-Token':token,...(body?{'Content-Type':'application/json'}:{})},...(body?{method:'POST',body:JSON.stringify(body)}:{})});
    const data=await response.json();if(!response.ok){const err=new Error(data.error||'Local setup request failed.');err.status=response.status;throw err;}return data;
  }
  function clearVoice(){
    voice='';playback.pause();playback.removeAttribute('src');playback.load();playback.hidden=true;
    if(audioURL)URL.revokeObjectURL(audioURL);audioURL='';
    $('clone-level').value=0;duration(0);$('clone-voice-consent').checked=false;
  }
  function clearPhoto(){
    photo='';$('clone-photo-preview').removeAttribute('src');$('clone-photo-preview').hidden=true;
    $('clone-photo-empty').hidden=false;$('clone-photo-consent').checked=false;
  }
  function stopCamera(){
    clearTimeout(cameraTimer);camera?.getTracks().forEach(t=>t.stop());camera=null;
    video.srcObject=null;video.hidden=true;$('clone-photo-empty').hidden=!!photo;
    if(photo)$('clone-photo-preview').hidden=false;
    if(mode==='camera'||mode==='camera-opening')mode='';
  }
  function stopCapture(){
    if(capture){clearTimeout(capture.timer);if(capture.input)recorder.release(capture.input);capture=null;}
  }
  function discard(){
    session++;clearTimeout(permissionTimer);permission=null;permissionBusy=false;polling=false;
    $('clone-training-code').value='';$('clone-remote-code').textContent='';$('clone-remote-code').hidden=true;
    $('clone-remote-host-status').textContent='';$('clone-remote-device-status').textContent='';
    $('clone-length').value='15';previousVoice=false;confirmingRestore=false;
    generation++;stopCapture();stopCamera();clearVoice();clearPhoto();mode='';loaded=false;
    $('clone-passage').value='0';transcript.value=passage();$('clone-voice-saved').textContent='Checking…';$('clone-photo-saved').textContent='Checking…';
    $('clone-photo-file').value='';note('voice','');note('photo','');controls();
  }
  function endCaptures(){
    generation++;stopCapture();stopCamera();clearVoice();clearPhoto();loaded=false;mode='';controls();
  }
  function renderPermission(data){
    permission=data;
    const seconds=data.remaining_seconds||0, minutes=Math.ceil(seconds/60);
    if(remote){
      const wasUnlocked=loaded;
      if(wasUnlocked&&!data.unlocked)endCaptures();
      $('clone-remote-device-status').textContent=data.unlocked
        ? 'Training unlocked on this device for up to '+minutes+' min. Saves replace the host’s references.'
        : data.available?'Enter the training code from the PC.':'Training is locked. Generate a new training code on the Windows PC.';
    }else{
      $('clone-remote-code').textContent=data.code||'';$('clone-remote-code').hidden=!data.code;
      $('clone-remote-host-status').textContent=!data.connected?'Enable Global Connect in the Windows tray first.':
        data.claimed?'Training unlocked on one paired device for up to '+minutes+' min. Revoke access when done.':
        seconds?'Code expires in about '+minutes+' min. Enter it on the paired phone.':'Remote training is off.';
    }
    controls();
  }
  async function refreshPermission(id,load=true){
    if(id!==session||permissionBusy||polling||!dialog.open)return;
    polling=true;controls();
    try{
      const data=await api(remoteStatus);
      if(id!==session||!dialog.open)return;
      renderPermission(data);
      if(remote&&data.unlocked&&!loaded&&load){
        const refs=await api('/api/clone/status');
        if(id!==session||!dialog.open)return;
        showStored(refs);loaded=true;controls();
      }
    }catch(err){if(id===session){
      if(remote){endCaptures();permission=null;$('clone-remote-device-status').textContent=err.message;}
      else $('clone-remote-host-status').textContent=err.message;
      controls();
    }}
    finally{if(id===session){polling=false;controls();clearTimeout(permissionTimer);if(dialog.open)permissionTimer=setTimeout(()=>refreshPermission(id),5000);}}
  }
  async function permissionAction(route,body){
    if(permissionBusy||saving||polling)return;
    const id=session;permissionBusy=true;controls();
    const status=$(remote?'clone-remote-device-status':'clone-remote-host-status');
    try{
      const data=await api(route,body);
      if(id!==session||!dialog.open)return;
      $('clone-training-code').value='';
      renderPermission(data);
      if(remote&&data.unlocked){
        const refs=await api('/api/clone/status');
        if(id!==session||!dialog.open)return;
        showStored(refs);loaded=true;
      }
    }catch(err){if(id===session){status.textContent=err.message;}}
    finally{if(id===session){permissionBusy=false;controls();clearTimeout(permissionTimer);permissionTimer=setTimeout(()=>refreshPermission(id),5000);}}
  }
  $('clone-remote-grant').addEventListener('click',()=>permissionAction('/api/clone/remote/grant',{}));
  $('clone-remote-revoke').addEventListener('click',()=>permissionAction('/api/clone/remote/revoke',{}));
  $('clone-remote-unlock').addEventListener('click',()=>permissionAction('/api/clone/remote/unlock',{code:$('clone-training-code').value}));
  $('clone-remote-end').addEventListener('click',()=>permissionAction('/api/clone/remote/end',{}));
  $('clone-training-code').addEventListener('input',controls);
  $('clone-setup-open').addEventListener('click',async()=>{
    if(!recorder.available()||dialog.open)return;
    discard();const id=session;dialog.showModal();
    if(!remote){
      try{const data=await api('/api/clone/status');if(id!==session)return;showStored(data);loaded=true;}
      catch(err){if(id===session){note('voice',err.message,true);note('photo',err.message,true);}}
      finally{if(id===session)controls();}
    }
    void refreshPermission(id);
  });
  $('clone-close').addEventListener('click',()=>{if(!saving)dialog.close();});
  dialog.addEventListener('cancel',event=>{if(saving)event.preventDefault();});
  dialog.addEventListener('close',discard);
  window.addEventListener('pagehide',discard);
  document.addEventListener('visibilitychange',()=>{if(remote&&document.hidden&&dialog.open&&!saving)dialog.close();});
  $('clone-passage').addEventListener('change',()=>{transcript.value=passage();controls();});
  $('clone-length').addEventListener('change',()=>{transcript.value=passage();duration(0);controls();});
  transcript.value=passage();
  for(const id of ['clone-transcript','clone-voice-consent','clone-photo-consent'])$(id).addEventListener('input',controls);

  async function finishRecording(){
    const rec=capture;if(!rec||!rec.input||rec.stopping)return;
    rec.stopping=true;clearTimeout(rec.timer);controls();
    try{
      await recorder.flush(rec.input);recorder.release(rec.input);
      if(capture!==rec)return;
      if(rec.frames<rec.rate*3)throw new Error('Record at least 3 seconds. Aim for 8–12 seconds.');
      const samples=new Float32Array(rec.frames);let pos=0;
      for(const chunk of rec.chunks){samples.set(chunk,pos);pos+=chunk.length;}
      const wav=await recorder.encode({rate:rec.rate,maxSeconds:rec.maxSeconds},samples);
      if(capture!==rec)return;
      voice=wav;
      const bytes=Uint8Array.from(atob(wav),c=>c.charCodeAt(0));
      audioURL=URL.createObjectURL(new Blob([bytes],{type:'audio/wav'}));playback.src=audioURL;playback.hidden=false;
      duration(rec.frames/rec.rate,rec.maxSeconds);
      note('voice','Listen to your sample. Confirm the exact words and save, or record again.');
    }catch(err){if(capture===rec)note('voice',err.message,true);}
    finally{if(capture===rec){stopCapture();mode='';$('clone-level').value=0;controls();}}
  }
  $('clone-record').addEventListener('click',async()=>{
    if(mode||saving||!loaded||!recorder.available())return;
    clearVoice();mode='mic-opening';controls();note('voice','Allow microphone access to begin.');
    const rec={chunks:[],frames:0,rate:0,input:null,stopping:false,timer:0,maxSeconds:length()};capture=rec;
    try{
      const input=await recorder.open(samples=>{
        if(capture!==rec||!rec.rate)return;
        const remaining=rec.rate*rec.maxSeconds-rec.frames, part=samples.subarray(0,remaining);
        if(part.length){rec.chunks.push(part);rec.frames+=part.length;}
        let sum=0;for(const x of part)sum+=x*x;
        $('clone-level').value=Math.min(1,Math.sqrt(sum/Math.max(part.length,1))*4);
        duration(rec.frames/rec.rate,rec.maxSeconds);
        if(rec.frames>=rec.rate*rec.maxSeconds)void finishRecording();
      },message=>{if(capture===rec){stopCapture();mode='';note('voice',message,true);controls();}});
      if(capture!==rec){if(input)recorder.release(input);return;}
      if(!input)throw new Error('Microphone is unavailable.');
      rec.input=input;rec.rate=input.rate;mode='recording';rec.timer=setTimeout(finishRecording,rec.maxSeconds*1000+500);
      note('voice','Recording. Read the passage, then press Stop.');controls();
    }catch(err){if(capture===rec){stopCapture();mode='';note('voice','Microphone: '+err.message,true);controls();}}
  });
  $('clone-stop').addEventListener('click',finishRecording);

  function portrait(source,w,h){
    if(Math.min(w,h)<256)throw new Error('Choose a clear picture at least 256 pixels across.');
    const scale=Math.min(1,1024/Math.max(w,h)),canvas=document.createElement('canvas');
    canvas.width=Math.round(w*scale);canvas.height=Math.round(h*scale);
    if(Math.min(canvas.width,canvas.height)<256)throw new Error('Choose a less narrow portrait.');
    const ctx=canvas.getContext('2d');ctx.fillStyle='#ffffff';ctx.fillRect(0,0,canvas.width,canvas.height);ctx.drawImage(source,0,0,canvas.width,canvas.height);
    let url=canvas.toDataURL('image/jpeg',.85);
    if(url.length>750000)url=canvas.toDataURL('image/jpeg',.68);
    if(!url.startsWith('data:image/jpeg;base64,'))throw new Error('Could not create a JPEG picture.');
    photo=url.split(',')[1];$('clone-photo-preview').src=url;$('clone-photo-preview').hidden=false;
    $('clone-photo-empty').hidden=true;$('clone-photo-consent').checked=false;
    note('photo','Check the portrait before saving. You can take another or choose a different picture.');
  }
  $('clone-open-camera').addEventListener('click',async()=>{
    if(mode||saving||!loaded)return;
    mode='camera-opening';controls();note('photo','Allow camera access to begin.');
    playback.pause();const id=++generation;
    try{
      if(!navigator.mediaDevices?.getUserMedia)throw new Error('Open the local page in Chrome or Edge, or choose an existing picture.');
      const stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:'user',width:{ideal:1024},height:{ideal:1024}},audio:false});
      if(id!==generation||!dialog.open){stream.getTracks().forEach(t=>t.stop());return;}
      camera=stream;video.srcObject=stream;video.hidden=false;$('clone-photo-preview').hidden=true;$('clone-photo-empty').hidden=true;
      mode='camera';note('photo','Look into the camera and click Take selfie.');
      cameraTimer=setTimeout(()=>{stopCamera();note('photo','Camera stopped after 2 minutes. Open it again to retake.');controls();},120000);
      stream.getTracks().forEach(track=>track.addEventListener('ended',()=>{if(camera===stream){stopCamera();note('photo','Camera disconnected.',true);controls();}}));
    }catch(err){if(id===generation){stopCamera();note('photo','Camera: '+err.message,true);}}
    finally{if(id===generation)controls();}
  });
  video.addEventListener('loadedmetadata',controls);
  $('clone-close-camera').addEventListener('click',()=>{generation++;stopCamera();note('photo','Camera stopped.');controls();});
  $('clone-take-photo').addEventListener('click',()=>{
    if(mode!=='camera'||!video.videoWidth)return;
    try{portrait(video,video.videoWidth,video.videoHeight);}catch(err){note('photo',err.message,true);}
    stopCamera();controls();
  });
  $('clone-photo-file').addEventListener('change',async event=>{
    const file=event.target.files[0];event.target.value='';if(!file||mode||saving||!loaded)return;
    mode='photo-loading';controls();playback.pause();const id=++generation;let bitmap;
    try{
      if(file.size>20_000_000)throw new Error('Choose a picture smaller than 20 MB.');
      bitmap=await createImageBitmap(file);if(id!==generation)return;
      portrait(bitmap,bitmap.width,bitmap.height);
    }catch(err){if(id===generation)note('photo','Picture: '+err.message,true);}
    finally{bitmap?.close();if(id===generation){mode='';controls();}}
  });
  async function save(kind){
    if(mode||saving||!loaded)return;
    const body=kind==='voice'?{recording:voice,transcript:transcript.value,authorized:$('clone-voice-consent').checked}:{photo,authorized:$('clone-photo-consent').checked};
    if(!body.authorized||!(kind==='voice'?voice&&transcript.value.trim():photo))return;
    saving=true;controls();playback.pause();note(kind,'Saving privately on this PC…');
    try{
      const data=await api('/api/clone/'+kind,body);showStored(data);
      if(kind==='voice'){clearVoice();note(kind,'Voice saved. Select Qwen in the tray or restart if already selected.');}
      else{clearPhoto();note(kind,'Portrait saved. Enable Lifelike face in Extras or restart if already enabled.');}
    }catch(err){note(kind,err.message,true);if(remote&&err.status===403){endCaptures();$('clone-remote-device-status').textContent=err.message;}}
    finally{saving=false;controls();}
  }
  $('clone-restore-voice').addEventListener('click',async()=>{
    if(mode||saving||!loaded||!previousVoice||voice)return;
    if(!confirmingRestore){confirmingRestore=true;$('clone-restore-voice').textContent='Confirm restore';note('voice','This replaces the current voice reference with the previous saved sample.');return;}
    saving=true;controls();
    try{showStored(await api('/api/clone/voice/restore',{authorized:true}));note('voice','Previous voice restored. Restart Antitype to use it.');}
    catch(err){note('voice',err.message,true);if(remote&&err.status===403)endCaptures();}
    finally{saving=false;controls();}
  });
  $('clone-save-voice').addEventListener('click',()=>save('voice'));
  $('clone-save-photo').addEventListener('click',()=>save('photo'));
  controls();
})();
