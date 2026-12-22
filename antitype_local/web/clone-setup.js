(() => {
  const $ = id => document.getElementById(id), dialog = $('clone-setup');
  const token = document.querySelector('meta[name="local-token"]').content, recorder = window.cloneCapture;
  const passages = [
    "Every morning I take a moment to think about what matters most. I enjoy learning new things, meeting people, and finding better ways to solve everyday problems.",
    "A few clouds floated above the quiet town. As the sun came out, we walked down to the river, talked about our plans, and watched the water.",
    "Hello there, it's great to meet you. I hope you're having a wonderful day. Let's take our time, ask good questions, and see what we can discover together."
  ];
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
    transcript.disabled=mode==='recording'||mode==='mic-opening'||saving;
    $('clone-open-camera').disabled=!idle||!loaded;
    $('clone-take-photo').disabled=mode!=='camera'||!video.videoWidth;
    $('clone-close-camera').disabled=mode!=='camera'&&mode!=='camera-opening';
    $('clone-photo-file').disabled=!idle||!loaded;
    $('clone-save-voice').disabled=!idle||!loaded||!voice||!transcript.value.trim()||!$('clone-voice-consent').checked;
    $('clone-save-photo').disabled=!idle||!loaded||!photo||!$('clone-photo-consent').checked;
    $('clone-close').disabled=saving;
    playback.inert=!idle;
  }
  function showStored(data){
    for(const kind of ['voice','photo']){
      const chip=$('clone-'+kind+'-saved'), saved=data[kind+'_saved'];
      chip.textContent=saved?'Saved on PC':'Not set up';chip.classList.toggle('saved',saved);
    }
  }
  async function api(route,body){
    const response=await fetch(route,{signal:AbortSignal.timeout(15000),headers:{'X-Local-Token':token,...(body?{'Content-Type':'application/json'}:{})},...(body?{method:'POST',body:JSON.stringify(body)}:{})});
    const data=await response.json();if(!response.ok)throw new Error(data.error||'Local setup request failed.');return data;
  }
  function clearVoice(){
    voice='';playback.pause();playback.removeAttribute('src');playback.load();playback.hidden=true;
    if(audioURL)URL.revokeObjectURL(audioURL);audioURL='';
    $('clone-level').value=0;$('clone-duration').textContent='0.0 s / 15 s';$('clone-voice-consent').checked=false;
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
    generation++;stopCapture();stopCamera();clearVoice();clearPhoto();mode='';loaded=false;
    $('clone-passage').value='0';transcript.value=passages[0];$('clone-voice-saved').textContent='Checking…';$('clone-photo-saved').textContent='Checking…';
    $('clone-photo-file').value='';note('voice','');note('photo','');controls();
  }
  $('clone-setup-open').addEventListener('click',async()=>{
    if(!recorder.available()||dialog.open)return;
    discard();const id=generation;dialog.showModal();
    try{const data=await api('/api/clone/status');if(id!==generation)return;showStored(data);loaded=true;}
    catch(err){if(id===generation){note('voice',err.message,true);note('photo',err.message,true);}}
    finally{if(id===generation)controls();}
  });
  $('clone-close').addEventListener('click',()=>{if(!saving)dialog.close();});
  dialog.addEventListener('cancel',event=>{if(saving)event.preventDefault();});
  dialog.addEventListener('close',discard);
  window.addEventListener('pagehide',discard);
  $('clone-passage').addEventListener('change',()=>{transcript.value=passages[Number($('clone-passage').value)];controls();});
  transcript.value=passages[0];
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
      const wav=await recorder.encode({rate:rec.rate,maxSeconds:15},samples);
      if(capture!==rec)return;
      voice=wav;
      const bytes=Uint8Array.from(atob(wav),c=>c.charCodeAt(0));
      audioURL=URL.createObjectURL(new Blob([bytes],{type:'audio/wav'}));playback.src=audioURL;playback.hidden=false;
      $('clone-duration').textContent=(rec.frames/rec.rate).toFixed(1)+' s / 15 s';
      note('voice','Listen to your sample. Confirm the exact words and save, or record again.');
    }catch(err){if(capture===rec)note('voice',err.message,true);}
    finally{if(capture===rec){stopCapture();mode='';$('clone-level').value=0;controls();}}
  }
  $('clone-record').addEventListener('click',async()=>{
    if(mode||saving||!recorder.available())return;
    clearVoice();mode='mic-opening';controls();note('voice','Allow microphone access to begin.');
    const rec={chunks:[],frames:0,rate:0,input:null,stopping:false,timer:0};capture=rec;
    try{
      const input=await recorder.open(samples=>{
        if(capture!==rec||!rec.rate)return;
        const remaining=rec.rate*15-rec.frames, part=samples.subarray(0,remaining);
        if(part.length){rec.chunks.push(part);rec.frames+=part.length;}
        let sum=0;for(const x of part)sum+=x*x;
        $('clone-level').value=Math.min(1,Math.sqrt(sum/Math.max(part.length,1))*4);
        $('clone-duration').textContent=(rec.frames/rec.rate).toFixed(1)+' s / 15 s';
        if(rec.frames>=rec.rate*15)void finishRecording();
      },message=>{if(capture===rec){stopCapture();mode='';note('voice',message,true);controls();}});
      if(capture!==rec){if(input)recorder.release(input);return;}
      if(!input)throw new Error('Microphone is unavailable.');
      rec.input=input;rec.rate=input.rate;mode='recording';rec.timer=setTimeout(finishRecording,15500);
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
    if(mode||saving)return;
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
    const file=event.target.files[0];event.target.value='';if(!file||mode||saving)return;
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
    }catch(err){note(kind,err.message,true);}
    finally{saving=false;controls();}
  }
  $('clone-save-voice').addEventListener('click',()=>save('voice'));
  $('clone-save-photo').addEventListener('click',()=>save('photo'));
  controls();
})();
