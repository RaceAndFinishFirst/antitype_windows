(() => {
  const $ = id => document.getElementById(id), token = document.querySelector('meta[name="local-token"]').content;
  const state = $('state'), messages = $('messages'), mic = $('mic'), send = $('send'), clear = $('clear'), input = $('message'), warning = $('warning');
  let busy=false, startingMic=false, recording=null, maxSeconds=25, voiceType='off', audioContext=null, playing=null, mouthFrame=0;
  let active=null, pendingInterrupt=Promise.resolve(), handsFree=null, startingLive=null, endSilenceMs=700;
  let busySince=0, progressTimer=0, elapsedTimer=0, trackingStopped=false;
  const PREVIEW_INTERVAL_MS=3000, PREVIEW_START_MS=1800, PREVIEW_TIMEOUT_MS=30000;
  let pageLeaving=false, partialSupported=true, previewProvider='whisper', settingsReady=false, retryRecording=null, retryTimer=0;
  function status(text){
    const mode=text==='Ready'?'idle':text==='Recording'||text==='Listening'?'listening':text==='Speaking'?'speaking':'thinking';
    state.textContent=text;window.localAvatar?.setState?.(mode);window.stageLink?.state(mode);
  }
  function idle(){status(handsFree?'Listening':'Ready');}
  function showActivity(phase){const panel=$('activity');if(!panel)return;panel.hidden=false;busySince=performance.now();$('activity-phase').textContent=phase;$('activity-elapsed').textContent='0 s';}
  function hideActivity(){if($('activity'))$('activity').hidden=true;busySince=0;}
  function showElapsed(){if(busySince&&$('activity-elapsed'))$('activity-elapsed').textContent=`${Math.floor((performance.now()-busySince)/1000)} s`;}
  function showTelemetry(data){
    const memory=$('gpu-memory');if(!memory)return;
    const gpu=data.gpu, model=data.model||{};
    if(gpu&&Number.isFinite(gpu.used_mib)&&Number.isFinite(gpu.total_mib)&&gpu.total_mib>0&&gpu.used_mib>=0&&gpu.used_mib<=gpu.total_mib){
      memory.hidden=false;memory.value=gpu.used_mib/gpu.total_mib*100;
      $('gpu-amount').textContent=`${(gpu.used_mib/1024).toFixed(2)} / ${(gpu.total_mib/1024).toFixed(2)} GiB`;
      $('gpu-name').textContent=`${gpu.name||'NVIDIA GPU 0'}${Number.isFinite(gpu.utilization_pct)?' · '+gpu.utilization_pct+'% compute':''}`;
    }else{memory.hidden=true;$('gpu-amount').textContent='Unavailable';$('gpu-name').textContent='GPU telemetry unavailable';}
    $('model-residency').textContent=model.state==='loaded'?`Model resident${Number.isFinite(model.vram_bytes)?' · '+(model.vram_bytes/1073741824).toFixed(2)+' GiB VRAM':''}`:model.state==='not_loaded'?'Model not resident':'Model status unavailable';
    const preload=data.preload, preloadLine=$('preload-status');
    if(preloadLine){
      const known=preload&&['loading','ready','skipped','failed'].includes(preload.state);
      preloadLine.hidden=!known;
      if(known){
        const duration=Number.isFinite(preload.load_ms)?preload.load_ms:preload.elapsed_ms;
        const time=Number.isFinite(duration)?' ('+(duration/1000).toFixed(1)+' s)':'';
        preloadLine.textContent=preload.state==='loading'?'Startup model preload in progress'+time:
          preload.state==='ready'?'Startup preload completed'+time:
          preload.state==='skipped'?'Startup preload skipped'+(preload.reason?': '+preload.reason:''):
          'Startup preload failed; the first turn can try again'+(preload.reason?': '+preload.reason:'');
      }
    }
    if(!busy&&!recording&&!startingMic&&!playing&&!retryRecording){
      if(preload?.state==='loading')status('Preparing local model');
      else if(state.textContent==='Preparing local model')idle();
    }
    if(busy&&busySince&&data.phase&&data.phase!=='idle'){
      const phase=data.phase==='loading_model'?'Waiting for model preload':data.phase==='transcribing'?'Transcribing speech':data.phase==='synthesizing'?'Generating voice':data.phase==='thinking'?(model.state==='not_loaded'?'Model loading / preparing':model.state==='loaded'?'Generating answer':'Loading / generating answer'):'Processing';
      $('activity-phase').textContent=phase;if(!playing&&!recording)status(phase);
    }
  }
  async function pollTelemetry(){
    if(trackingStopped)return;
    // The Windows dashboard already polls. A paired browser probes only while the panel is open.
    if(!$('gpu-memory')&&!window.localDiagnostics?.isOpen()){progressTimer=setTimeout(pollTelemetry,1000);return;}
    const controller=new AbortController(), timeout=setTimeout(()=>controller.abort(),5500);
    try{const response=await fetch('/api/progress',{headers:{'X-Local-Token':token},signal:controller.signal});if(!response.ok)throw new Error('telemetry unavailable');const data=await response.json();showTelemetry(data);window.localDiagnostics?.telemetry(data);}
    catch{showTelemetry({});window.localDiagnostics?.telemetry(null);}
    finally{clearTimeout(timeout);if(!trackingStopped)progressTimer=setTimeout(pollTelemetry,document.hidden?10000:2500);}
  }
  function warn(text){warning.hidden=!text;warning.textContent=text||'';}
  function controls(){
    // Until the server has accepted a turn, its recording could still be lost.
    const locked=busy&&!active?.accepted;
    send.disabled=locked||startingMic||!!recording||!!retryRecording;
    clear.disabled=send.disabled;input.disabled=send.disabled;
    mic.disabled=!handsFree&&(!settingsReady||locked||startingMic||!!recording?.stopping||!!retryRecording);
    $('hands-free').disabled=!settingsReady||startingMic||(!handsFree&&(!!recording||!!retryRecording));
    $('hands-free').checked=!!handsFree||startingMic==='hands-free';
    $('stop').disabled=!busy&&!playing;
    $('retry-voice').disabled=busy||!retryRecording;$('discard-voice').disabled=busy||!retryRecording;
    mic.classList.toggle('recording',!!recording);
    $('mic-label').textContent=handsFree?'Stop listening':recording?.stopping?'Finishing recording':recording?'Stop recording':'Record voice';
    for(const id of ['clone-setup-open','settings-open'])if($(id))$(id).disabled=!settingsReady||busy||!!playing||!!handsFree||!!startingMic||!!recording||!!retryRecording;
    window.phoneCall?.update?.();
  }
  function append(role,text){messages.querySelector('.intro')?.remove();const item=document.createElement('div');item.className='message '+role;item.textContent=text;messages.append(item);messages.scrollTop=messages.scrollHeight;return item;}
  async function api(route,body,signal){
    const response=await fetch(route,{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':token},body:JSON.stringify(body),signal});
    let data;try{data=await response.json();}catch(err){if(response.ok)throw err;data={};}
    if(!response.ok){const err=new Error(data.error||'Local request failed.');err.status=response.status;throw err;}
    return data;
  }
  function getAudioContext(){if(!audioContext||audioContext.state==='closed')audioContext=new AudioContext();return audioContext;}
  async function resumeAudio(context){
    if(context.state==='running')return context;
    let timeout;
    try{
      // A blocked browser resume may never settle. Leave the controls usable.
      await Promise.race([context.resume(),new Promise((_,reject)=>{timeout=setTimeout(()=>reject(new Error('Browser audio is paused. Tap Call or Record voice again.')),5000);})]);
      if(context.state!=='running')throw new Error('Browser audio is paused. Tap Call or Record voice again.');
      return context;
    }finally{clearTimeout(timeout);}
  }
  async function ensureAudio(){return resumeAudio(getAudioContext());}
  // The one place that silences a reply, whether it ended or was interrupted.
  function stopSpeech(){
    const playback=playing;playing=null;cancelAnimationFrame(mouthFrame);mouthFrame=0;
    if(playback){
      clearTimeout(playback.finishTimer);
      window.stageLink?.silence();
      for(const source of playback.sources){source.onended=null;try{source.stop();}catch{}try{source.disconnect();}catch{}}
      try{playback.analyser.disconnect();}catch{}
    }
    window.localAvatar?.setMouth?.(0);window.localFace?.stop?.();$('stop').disabled=!busy;
    if(!busy&&!recording)idle();controls();
  }
  function playbackClock(){return audioContext?audioContext.currentTime-(audioContext.outputLatency||0):0;}
  function reveal(turn,end){
    if(end<=turn.visibleEnd)return;
    turn.visibleEnd=end;
    turn.answer??=append('assistant','');
    turn.answer.textContent=turn.written.slice(0,end);messages.scrollTop=messages.scrollHeight;
  }
  function advanceTranscript(turn,now){
    if(!turn||turn.interrupted)return;
    let end=turn.visibleEnd;
    while(turn.cues.length&&turn.cues[0].at<=now)end=Math.max(end,turn.cues.shift().end);
    reveal(turn,end);
  }
  function startPlayback(context){
    const analyser=context.createAnalyser();
    analyser.fftSize=1024;analyser.smoothingTimeConstant=.22;analyser.connect(context.destination);
    const playback={analyser,sources:new Set(),until:0};playing=playback;
    const samples=new Float32Array(analyser.fftSize),spectrum=new Uint8Array(analyser.frequencyBinCount);let last=0;
    function animate(now){
      if(playing!==playback||pageLeaving)return;
      advanceTranscript(active,playbackClock());
      if(active)finishSpeech(active);
      if(playing!==playback)return;
      if(!document.hidden&&!window.localAvatar?.prefersReducedMotion?.()&&now-last>=30){
        last=now;
        try{analyser.getFloatTimeDomainData(samples);analyser.getByteFrequencyData(spectrum);window.localAvatar?.setSpeechSamples?.(samples,spectrum,context.sampleRate);}catch{}
      }
      mouthFrame=requestAnimationFrame(animate);
    }
    mouthFrame=requestAnimationFrame(animate);
    return playback;
  }
  // Queue one spoken piece of a reply directly after the previous one.
  async function playChunk(turn,event){
    const context=await ensureAudio(),bytes=Uint8Array.from(atob(event.audio_b64),c=>c.charCodeAt(0));
    const decoded=await context.decodeAudioData(bytes.buffer);
    if(pageLeaving||turn.interrupted||active!==turn)return;
    // The lifelike face is optional: prepare() settles quickly and audio plays with or without it.
    // Only a silent start waits for frames; later pieces render while earlier ones are heard.
    const face=event.face_job?await window.localFace?.prepare?.(event.face_job,!playing?.sources.size):null;
    if(pageLeaving||turn.interrupted||active!==turn)return;
    const playback=playing||startPlayback(context),source=context.createBufferSource();
    source.buffer=decoded;source.connect(playback.analyser);
    source.onended=()=>{playback.sources.delete(source);try{source.disconnect();}catch{}finishSpeech(turn);};
    // Offsets preserve formatting removed by TTS; do not reveal future chunks.
    let end=event.display_end;
    if(!Number.isInteger(end)){
      const found=turn.written.indexOf(event.text,turn.scheduledEnd);
      if(found>=0)end=found+event.text.length;
    }
    const valid=Number.isInteger(end)&&end>turn.scheduledEnd&&end<=turn.written.length;
    const cues=valid?window.wordClock?.wordCues(turn.written.slice(turn.scheduledEnd,end),decoded.getChannelData(0),decoded.sampleRate):null;
    const at=Math.max(context.currentTime+.02,playback.until);
    playback.sources.add(source);source.start(at);playback.until=at+decoded.duration;
    if(cues?.length){
      for(const cue of cues)turn.cues.push({at:at+cue.at,end:turn.scheduledEnd+cue.end});
      turn.scheduledEnd=end;
    }
    window.stageLink?.speech(decoded,at-context.currentTime+(context.outputLatency||0));
    face?.start(()=>context.currentTime-at-(context.outputLatency||0));
    turn.spoken.push({index:event.index,at});
    turn.soundMs??=performance.now()-turn.startedAt+Math.max(0,at-context.currentTime+(context.outputLatency||0))*1000;
    $('stop').disabled=false;status('Speaking');
  }
  function finishSpeech(turn){
    if(active!==turn||turn.interrupted||!turn.done||turn.decoding||playing?.sources.size)return;
    // onended can precede the physical audio output. Wait for that clock, also
    // in background tabs where requestAnimationFrame may be suspended.
    if(playing&&playbackClock()<playing.until){
      clearTimeout(playing.finishTimer);
      playing.finishTimer=setTimeout(()=>finishSpeech(turn),Math.max(20,(playing.until-playbackClock())*1000));
      return;
    }
    reveal(turn,turn.written.length); // punctuation, or a text/voice failure fallback
    if(playing)stopSpeech();
  }
  // How many pieces of the reply had started playing. The server keeps only those in history.
  function heardPieces(turn){
    const now=audioContext?audioContext.currentTime:0;
    return turn.spoken.reduce((count,piece)=>piece.at<=now?Math.max(count,piece.index+1):count,0);
  }
  // Stop the current reply at once, here and on the server. discard also drops
  // the question, for when the user was still talking.
  function interrupt({discard=false}={}){
    const turn=active;if(turn)advanceTranscript(turn,playbackClock());active=null;
    if(!turn||(turn.done&&!playing&&!turn.decoding))return;
    const body={turn_id:turn.id,discard};if(turn.speak)body.heard=heardPieces(turn);
    turn.interrupted=true;window.stageLink?.interrupted();
    if(busy){busy=false;hideActivity();}
    stopSpeech();
    if(discard){turn.question?.remove();turn.answer?.remove();}else{if(turn.written&&!turn.answer)turn.answer=append('assistant','');turn.answer?.classList.add('interrupted');}
    // The next turn waits for this, so that the server never sees them out of order.
    pendingInterrupt=api('/api/interrupt',body).catch(()=>{}).then(()=>turn.controller.abort());
    controls();
  }
  function clearRetry(){
    clearTimeout(retryTimer);retryRecording=null;$('voice-retry').hidden=true;controls();
  }
  function retainRejectedRecording(body){
    // All attempts were rejected before the turn was accepted. Keep one WAV only
    // in page memory, for an explicit retry or discard; expire after two minutes.
    clearTimeout(retryTimer);retryRecording=body.recording;$('voice-retry').hidden=false;
    retryTimer=setTimeout(()=>{clearRetry();warn('Unsaved recording expired. Please record again.');},120000);
    warn('Speech recognizer is still busy. Your recording was not submitted.');
  }
  $('retry-voice').addEventListener('click',()=>{if(busy||!retryRecording)return;const wav=retryRecording;clearRetry();return turn({recording:wav});});
  $('discard-voice').addEventListener('click',()=>{if(busy||!retryRecording)return;clearRetry();warn(null);});
  async function requestTurn(turn,body){
    // A failed preview connection may leave inference running locally. Retry only
    // explicit 409: the server guarantees that the turn was not accepted.
    for(let attempt=0;;attempt++){
      await pendingInterrupt;
      const response=await fetch('/api/turn/stream',{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':token},body:JSON.stringify({...body,turn_id:turn.id,speak:turn.speak}),signal:turn.controller.signal});
      if(response.ok)return response;
      const data=await response.json().catch(()=>({})),err=new Error(data.error||'Local request failed.');err.status=response.status;
      if(!body.recording||err.status!==409||attempt>=15||pageLeaving||turn.interrupted)throw err;
      status('Waiting for speech recognizer');setCaptionStatus('Speech recognizer busy; waiting to submit final audio...');
      await new Promise(resolve=>setTimeout(resolve,1000));
      if(pageLeaving||turn.interrupted)throw err;
    }
  }
  async function readEvents(response,handle){
    const reader=response.body.getReader(),decoder=new TextDecoder();let text='';
    for(;;){
      const {done,value}=await reader.read();
      text+=done?decoder.decode():decoder.decode(value,{stream:true});
      const lines=text.split('\n');text=lines.pop();
      for(const line of lines)if(line)handle(JSON.parse(line));
      if(done)return;
    }
  }
  function handleEvent(turn,body,event){
    if(turn.interrupted||pageLeaving)return;
    if(event.type==='transcript'){
      turn.accepted=true;controls();if(!recording)hideCaption();
      if(body.recording)turn.question=append('user',event.text);
    }else if(event.type==='text'){
      turn.written+=event.delta;if(!turn.speak)reveal(turn,turn.written.length);
    }else if(event.type==='audio'){
      turn.decoding++;
      turn.queue=turn.queue.then(()=>playChunk(turn,event))
        .catch(err=>{if(!turn.interrupted)warn('Reply ready; audio playback failed: '+err.message);})
        .then(()=>{turn.decoding--;finishSpeech(turn);});
    }else if(event.type==='warning'){
      warn(event.text);if(!turn.spoken.length&&!turn.decoding){turn.speak=false;reveal(turn,turn.written.length);}
    }else if(event.type==='error')throw new Error(event.error);
    else if(event.type==='done'){turn.done=true;turn.timing=event.timing;}
  }
  function showTiming(turn){
    const t=turn.timing;if(!t)return;
    const seconds=ms=>(ms/1000).toFixed(1)+' s',first=turn.soundMs??t.first_text_ms;
    $('timing').textContent=[first==null?null:`${turn.soundMs==null?'Reply':'Voice'} started after ${seconds(first)}`,
      `Speech recognition ${seconds(t.stt_ms)}`,`AI ${seconds(t.brain_ms)}`,`Voice ${seconds(t.voice_ms)}`].filter(Boolean).join(' · ');
  }
  // utterance is the hands-free audio behind this turn, kept until the reply
  // starts in case the user had only paused.
  async function turn(body,utterance=null){
    if(busy)return;
    interrupt();stopSpeech();
    const mine={id:createRecordingId()||'turn-'+Date.now(),controller:new AbortController(),speak:$('speak').checked,utterance,
      startedAt:performance.now(),queue:Promise.resolve(),decoding:0,spoken:[],written:'',visibleEnd:0,scheduledEnd:0,cues:[],accepted:false,done:false,interrupted:false};
    active=mine;busy=true;controls();warn(null);
    showActivity(body.recording?'Transcribing speech':'Preparing request');status(body.recording?'Transcribing / thinking':'Thinking');$('timing').textContent='';
    if(body.message)mine.question=append('user',body.message);
    try{
      await readEvents(await requestTurn(mine,body),event=>handleEvent(mine,body,event));
      if(!mine.interrupted&&!pageLeaving){
        if(!mine.done)throw new Error('The local server stopped before finishing the reply.');
        await mine.queue;
        if(!mine.interrupted){showTiming(mine);window.localDiagnostics?.record(mine.timing,body.recording?'voice':'text',mine.soundMs);}
      }
    }catch(err){
      if(!mine.interrupted&&!pageLeaving){
        // Let any speech that already arrived finish, and treat the turn as over.
        mine.done=true;
        if(body.recording&&err.status===409)retainRejectedRecording(body);
        // Hands-free mode sometimes hears a cough or a door; that needs no warning.
        else if(!(utterance&&err.status===400))warn(err.message);
        if(body.message&&!input.value)input.value=body.message;
      }
    }finally{
      if(!mine.interrupted){busy=false;hideActivity();controls();finishSpeech(mine);if(!playing&&!recording)idle();}
    }
  }
  $('composer').addEventListener('submit',async event=>{event.preventDefault();if(send.disabled)return;const text=input.value.trim();if(!text)return;interrupt();try{await ensureAudio();}catch{}input.value='';await turn({message:text});});
  input.addEventListener('keydown',event=>{if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();$('composer').requestSubmit();}});
  $('stop').addEventListener('click',()=>{interrupt();stopSpeech();});
  clear.addEventListener('click',async()=>{if(clear.disabled)return;interrupt();try{await pendingInterrupt;await api('/api/reset',{});messages.replaceChildren();const intro=document.createElement('p');intro.className='intro';intro.textContent='Talk or type to start.';messages.append(intro);warn(null);$('timing').textContent='';}catch(err){warn(err.message);}});
  function encodeWav(samples,rate){const output=new ArrayBuffer(44+samples.length*2),v=new DataView(output);function str(offset,s){for(let i=0;i<s.length;i++)v.setUint8(offset+i,s.charCodeAt(i));}str(0,'RIFF');v.setUint32(4,output.byteLength-8,true);str(8,'WAVE');str(12,'fmt ');v.setUint32(16,16,true);v.setUint16(20,1,true);v.setUint16(22,1,true);v.setUint32(24,rate,true);v.setUint32(28,rate*2,true);v.setUint16(32,2,true);v.setUint16(34,16,true);str(36,'data');v.setUint32(40,samples.length*2,true);for(let i=0;i<samples.length;i++){const x=Math.max(-1,Math.min(1,samples[i]));v.setInt16(44+i*2,x<0?x*32768:x*32767,true);}const bytes=new Uint8Array(output);let binary='';for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));return btoa(binary);}
  function setCaptionStatus(text){$('live-caption-status').textContent=text;}
  function showCaption(rec){
    $('live-caption').hidden=false;$('live-caption-text').textContent='Listening...';
    setCaptionStatus(partialSupported&&!rec.previewDisabled?'Preview updates while you speak; final transcription follows when you stop.':'Live preview is unavailable; final transcription follows when you stop.');
  }
  function hideCaption(){
    $('live-caption').hidden=true;$('live-caption-text').textContent='';setCaptionStatus('');
  }
  function copySamples(rec){
    const samples=new Float32Array(rec.frames);let offset=0;
    for(const chunk of rec.chunks){samples.set(chunk,offset);offset+=chunk.length;}
    return samples;
  }
  async function encodeRecording(rec,samples){
    const offline=new OfflineAudioContext(1,Math.ceil(samples.length*16000/rec.rate),16000);
    const buffer=offline.createBuffer(1,samples.length,rec.rate);buffer.copyToChannel(samples,0);
    const source=offline.createBufferSource();source.buffer=buffer;source.connect(offline.destination);source.start();
    const result=await offline.startRendering();
    return encodeWav(result.getChannelData(0).subarray(0,rec.maxSeconds*16000),16000);
  }
  // Streaming ASR validates the byte-exact prefix of every snapshot. A finite,
  // deterministic sample-average resampler includes only completed intervals,
  // so extending the capture never changes the previously sent PCM. Final
  // Whisper transcription still uses the browser's OfflineAudioContext.
  function encodeStreamingPreview(rec,samples){
    const ratio=rec.rate/16000,count=Math.min(Math.floor(samples.length/ratio),rec.maxSeconds*16000);
    const result=new Float32Array(count);
    for(let i=0;i<count;i++){
      const begin=i*ratio,end=(i+1)*ratio;let sum=0;
      for(let j=Math.floor(begin);j<Math.ceil(end)&&j<samples.length;j++)
        sum+=samples[j]*Math.max(0,Math.min(end,j+1)-Math.max(begin,j));
      result[i]=sum/ratio;
    }
    return encodeWav(result,16000);
  }
  function createRecordingId(){
    try{return Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');}
    catch{return null;}
  }
  async function resetPreview(rec){
    if(!rec.previewId||!rec.sequence||pageLeaving)return;
    const controller=new AbortController(), timeout=setTimeout(()=>controller.abort(),2000);
    try{await api('/api/partial/reset',{recording_id:rec.previewId},controller.signal);}catch{}
    finally{clearTimeout(timeout);}
  }
  function canPreview(rec){return recording===rec&&!rec.stopping&&!rec.cancelled&&!pageLeaving&&partialSupported&&!rec.previewDisabled;}
  function schedulePreview(rec,delay=rec.previewId?1100:PREVIEW_INTERVAL_MS){
    if(!canPreview(rec)||rec.previewPending)return;
    rec.previewTimer=setTimeout(()=>{
      rec.previewTimer=0;if(!canPreview(rec))return;
      // Never queue several decode jobs, or resubmit the same audio indefinitely.
      if(rec.frames<rec.rate*(rec.previewId ? .75 : 1.5)||rec.frames-rec.lastPreviewFrames<rec.rate*(rec.previewId ? .4 : .75)){schedulePreview(rec);return;}
      const task=preview(rec);rec.previewPending=task;
      task.finally(()=>{if(rec.previewPending===task)rec.previewPending=null;schedulePreview(rec);});
    },delay);
  }
  async function preview(rec){
    let deadline=0;try{
      const samples=copySamples(rec);
      const wav=rec.previewId?encodeStreamingPreview(rec,samples):await encodeRecording(rec,samples);
      if(!canPreview(rec))return;
      rec.lastPreviewFrames=samples.length;
      setCaptionStatus('Updating provisional transcript...');
      const controller=new AbortController();rec.previewController=controller;deadline=setTimeout(()=>controller.abort(),PREVIEW_TIMEOUT_MS);
      const body={recording:wav};if(rec.previewId){body.recording_id=rec.previewId;body.sequence=++rec.sequence;}
      const result=await api('/api/partial',body,controller.signal);
      if(!canPreview(rec))return;
      if(typeof result.transcript!=='string'||result.provisional!==true)throw new Error('Invalid preview response.');
      $('live-caption-text').textContent=result.transcript.trim()||'Listening...';
      setCaptionStatus('Provisional transcript; the next update may revise earlier words.');
    }catch(err){
      if(!canPreview(rec))return;
      if(err.status===404||err.status===405){partialSupported=false;setCaptionStatus('Live preview is unavailable; final transcription follows when you stop.');}
      else if(err.status===409){setCaptionStatus('Speech recognizer busy; preview will retry.');}
      else if(rec.previewId&&(err.status===400||err.status===503)){rec.previewDisabled=true;setCaptionStatus('Streaming preview unavailable; final transcription follows when you stop.');}
      else{setCaptionStatus('Preview temporarily unavailable; final transcription follows when you stop.');}
    }finally{clearTimeout(deadline);rec.previewController=null;}
  }
  function releaseRecorder(rec){
    if(rec.live)return; // Hands-free mode keeps the microphone open between turns.
    rec.released=true;rec.context?.removeEventListener?.('statechange',rec.recoverAudio);
    rec.stream.getTracks().forEach(t=>t.stop());
    try{rec.node.disconnect();}catch{}try{rec.source.disconnect();}catch{}
    rec.node.port.onmessage=null;rec.done=null;
  }
  async function flushRecorder(rec){
    if(rec.live)return;
    await new Promise(resolve=>{
      const timeout=setTimeout(finish,500);
      function finish(){clearTimeout(timeout);rec.done=null;resolve();}
      rec.done=finish;
      try{rec.node.port.postMessage('stop');}catch{finish();}
    });
  }
  async function stopRecording(){
    const rec=recording;if(!rec||rec.stopping)return;
    rec.stopping=true;clearTimeout(rec.timer);clearTimeout(rec.previewTimer);controls();
    setCaptionStatus('Preparing final transcript...');status('Finishing recording');let submitted=false;
    try{
      await flushRecorder(rec);releaseRecorder(rec);
      if(rec.cancelled||pageLeaving)return;
      // A fetch abort would not necessarily stop model inference on the server.
      // Wait for any active preview, including its resampling, before the final turn.
      if(rec.previewPending){setCaptionStatus('Waiting for current preview before final transcription...');await rec.previewPending;}
      if(rec.cancelled||pageLeaving)return;
      if(rec.frames<rec.rate*.2)throw new Error('Record at least a short sentence.');
      setCaptionStatus('Running final transcription...');
      const samples=copySamples(rec),wav=await encodeRecording(rec,samples);rec.chunks.length=0;rec.frames=0;
      if(rec.cancelled||pageLeaving)return;
      recording=null;submitted=true;await turn({recording:wav},rec.live?samples:null);
    }catch(err){if(!pageLeaving)warn(err.message);}
    finally{
      // Keep the recording slot occupied even after an early error, until a preview
      // has released the server lock. This prevents another user turn racing it.
      if(rec.previewPending&&!pageLeaving)await rec.previewPending;
      if(!submitted)await resetPreview(rec);
      releaseRecorder(rec);rec.chunks.length=0;rec.frames=0;
      if(recording===rec)recording=null;
      // The user may already be recording again, if they interrupted the reply.
      if(!recording){hideCaption();if(!busy&&!playing)idle();}
      controls();
    }
  }
  async function cancelRecording(rec,reason){
    if(recording!==rec||rec.stopping)return;
    rec.cancelled=true;rec.stopping=true;clearTimeout(rec.timer);clearTimeout(rec.previewTimer);controls();
    try{rec.node.port.postMessage('stop');}catch{}
    releaseRecorder(rec);rec.chunks.length=0;rec.frames=0;
    if(rec.previewPending){status('Finishing recording');await rec.previewPending;}
    await resetPreview(rec);
    if(recording===rec)recording=null;hideCaption();controls();if(!pageLeaving){warn(reason);idle();}
  }
  async function openMicrophone(onSamples,onFailure,raw=false){
    if(!navigator.mediaDevices?.getUserMedia)throw new Error('Open the exact local URL in a modern browser to use the microphone.');
    if(pageLeaving)return null;
    // Start BOTH operations within the real click/tap. A mobile browser may
    // defer resuming audio until mic permission or a new audio route is ready.
    const context=getAudioContext();
    void resumeAudio(context).catch(()=>{}); // checked again after permission
    const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:!raw,noiseSuppression:!raw,...(raw?{autoGainControl:false}:{})},video:false});
    let input=null;
    try{
      if(!pageLeaving)await context.audioWorklet.addModule('/pcm-worklet.js');
      if(pageLeaving){stream.getTracks().forEach(t=>t.stop());return null;}
      const node=new AudioWorkletNode(context,'local-recorder',{numberOfInputs:1,numberOfOutputs:1,outputChannelCount:[1]});
      const source=context.createMediaStreamSource(stream);input={stream,node,source,context,rate:context.sampleRate,done:null};
      node.port.onmessage=event=>{
        if(event.data==='done')input.done?.();
        else if(event.data instanceof Float32Array)onSamples(event.data);
      };
      node.addEventListener('processorerror',()=>onFailure('Microphone recording failed. Please try again.'));
      stream.getTracks().forEach(track=>track.addEventListener('ended',()=>onFailure('Microphone disconnected. Please try again.')));
      source.connect(node);node.connect(context.destination);
      // Permission dialogs and switching mobile audio routes can interrupt an
      // already resumed context. Do not report Listening with paused audio.
      await resumeAudio(context);
      if(pageLeaving){releaseRecorder(input);return null;}
      input.recoverAudio=()=>{
        if(input.released||pageLeaving||document.hidden||context.state==='running'||input.resuming)return;
        input.resuming=true;
        void resumeAudio(context).catch(err=>{if(!input.released&&!pageLeaving)onFailure(err.message);}).finally(()=>{input.resuming=false;});
      };
      context.addEventListener?.('statechange',input.recoverAudio);
      return input;
    }catch(err){if(input)releaseRecorder(input);else stream.getTracks().forEach(t=>t.stop());throw err;}
  }
  function beginRecording(rec){
    Object.assign(rec,{chunks:[],frames:0,maxSeconds,limit:Math.floor(rec.rate*maxSeconds),lastPreviewFrames:0,previewPending:null,previewController:null});
    rec.previewId=previewProvider==='sherpa'?createRecordingId():null;rec.sequence=0;rec.previewDisabled=previewProvider==='sherpa'&&!rec.previewId;recording=rec;
    showCaption(rec);schedulePreview(rec,rec.previewId?900:PREVIEW_START_MS);status('Recording');
  }
  function addSamples(rec,samples){
    if(rec.cancelled)return;
    if(!rec.stopping)window.localAvatar?.setListeningSamples?.(samples);
    // Enforce the configured duration even if the browser timer fires late.
    const remaining=rec.limit-rec.frames;
    if(remaining>0){const chunk=samples.subarray(0,remaining);rec.chunks.push(chunk);rec.frames+=chunk.length;}
    if(rec.frames>=rec.limit&&!rec.stopping){if(rec.live)handsFree?.endUtterance(true);void stopRecording();}
  }
  async function startRecording(){
    if(!settingsReady||mic.disabled||startingMic||recording||retryRecording||pageLeaving||handsFree)return;
    startingMic=true;interrupt();stopSpeech();warn(null);status('Opening microphone');controls();let rec=null;
    try{
      rec=await openMicrophone(samples=>{if(rec)addSamples(rec,samples);},reason=>{if(rec)void cancelRecording(rec,reason);});
      if(!rec)return;
      beginRecording(rec);rec.timer=setTimeout(stopRecording,maxSeconds*1000);
    }catch(err){
      if(rec){rec.cancelled=true;clearTimeout(rec.timer);clearTimeout(rec.previewTimer);releaseRecorder(rec);}
      recording=null;hideCaption();if(!pageLeaving){warn('Microphone: '+err.message);idle();}
    }finally{startingMic=false;controls();}
  }
  // Hands-free mode: the microphone stays open, speech starts a recording, and
  // a pause sends it. Talking over a reply interrupts it.
  const PRE_ROLL_SECONDS=.5;
  async function startHandsFree(){
    if(!settingsReady||startingMic||recording||retryRecording||pageLeaving||handsFree)return;
    startingMic='hands-free';warn(null);if(!busy&&!playing)status('Opening microphone');controls();
    const live={recent:[],recentFrames:0,wanted:false,ended:false,endUtterance(gaveUp){this.wanted=this.ended=false;if(gaveUp)this.detector.giveUp();}};
    startingLive=live;
    try{
      live.input=await openMicrophone(samples=>{if(handsFree===live)hear(live,samples);},reason=>{if(handsFree===live)stopHandsFree(reason);});
      if(!live.input)return;
      if(live.cancelled||pageLeaving){releaseRecorder(live.input);return;}
      live.detector=new window.SpeechDetector(live.input.rate,{endSilenceMs});
      handsFree=live;if(!busy&&!playing)idle();
    }catch(err){if(!pageLeaving&&!live.cancelled)warn('Microphone: '+err.message);}
    finally{startingLive=null;startingMic=false;if(!handsFree&&!busy&&!playing&&!pageLeaving)idle();controls();}
  }
  function stopHandsFree(reason=null){
    if(startingLive)startingLive.cancelled=true;
    const live=handsFree;if(!live)return;
    handsFree=null;releaseRecorder(live.input);
    const rec=recording;
    if(rec?.live&&!rec.stopping)void cancelRecording(rec,reason);else{if(reason)warn(reason);if(!busy&&!playing&&!recording)idle();}
    controls();
  }
  function hear(live,samples){
    window.phoneCall?.input?.(samples);
    const event=live.detector.push(samples,!!playing);
    if(event==='start'){live.wanted=true;live.ended=false;}
    if(event==='end'&&live.wanted)live.ended=true;
    if(recording?.live&&!recording.stopping)addSamples(recording,samples);
    else{
      // Between recordings, keep only the moment before speech was noticed.
      live.recent.push(samples);live.recentFrames+=samples.length;
      const keep=live.input.rate*(live.wanted?maxSeconds:PRE_ROLL_SECONDS);
      while(live.recentFrames-live.recent[0].length>=keep)live.recentFrames-=live.recent.shift().length;
      if(live.wanted&&!recording&&!startingMic&&!retryRecording)beginUtterance(live);
    }
    if(live.ended&&recording?.live&&!recording.stopping){live.endUtterance();void stopRecording();}
  }
  function beginUtterance(live){
    const rate=live.input.rate,previous=active,earlier=previous?.utterance;
    // Nothing was said back yet, so the user had only paused: send both parts as one.
    const unheard=previous&&!previous.done&&(previous.speak?!heardPieces(previous):!previous.answer);
    const resume=unheard&&earlier&&earlier.length+live.recentFrames<rate*maxSeconds*.7;
    interrupt({discard:!!resume});
    const rec={live:true,rate};beginRecording(rec);
    const chunks=resume?[earlier,...live.recent]:live.recent;
    live.recent=[];live.recentFrames=0;
    for(const chunk of chunks)addSamples(rec,chunk);
    warn(null);controls();
  }
  // Enrollment reuses the recorder and WAV encoder, but never calls turn or preview.
  if($('clone-setup-open'))window.cloneCapture={
    open:(samples,failed)=>openMicrophone(samples,failed,true),
    flush:flushRecorder,release:releaseRecorder,encode:encodeRecording,
    available:()=>settingsReady&&!busy&&!playing&&!handsFree&&!startingMic&&!recording&&!retryRecording&&!pageLeaving
  };
  // Global Connect starts capture directly inside the Call button's user gesture.
  window.localCall={start:startHandsFree,stop:stopHandsFree};
  mic.addEventListener('click',()=>handsFree?stopHandsFree():recording?stopRecording():startRecording());
  $('hands-free').addEventListener('change',()=>handsFree?stopHandsFree():startHandsFree());
  window.addEventListener('pagehide',()=>{
    pageLeaving=true;trackingStopped=true;clearTimeout(progressTimer);clearInterval(elapsedTimer);clearRetry();
    const rec=recording;if(rec){rec.cancelled=true;rec.stopping=true;clearTimeout(rec.timer);clearTimeout(rec.previewTimer);if(rec.previewId&&rec.sequence&&!rec.previewPending){fetch('/api/partial/reset',{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':token},body:JSON.stringify({recording_id:rec.previewId}),keepalive:true}).catch(()=>{});}rec.previewController?.abort();releaseRecorder(rec);rec.chunks.length=0;rec.frames=0;}
    if(startingLive)startingLive.cancelled=true;
    if(handsFree){const live=handsFree;handsFree=null;releaseRecorder(live.input);}
    if(busy&&active)fetch('/api/interrupt',{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':token},body:JSON.stringify({turn_id:active.id}),keepalive:true}).catch(()=>{});
    hideCaption();stopSpeech();
  });
  const settingsController=new AbortController(),settingsTimeout=setTimeout(()=>settingsController.abort(),5000);
  fetch('/api/status',{signal:settingsController.signal}).then(r=>r.json()).then(config=>{window.localDiagnostics?.configure(config);maxSeconds=config.max_recording_seconds||25;voiceType=config.voice;endSilenceMs=config.end_silence_ms||700;previewProvider=config.preview_provider==='sherpa'?'sherpa':'whisper';input.maxLength=config.max_input_chars;$('model').textContent=config.model;if(config.face)window.localFace?.connect?.(token);$('voice-info').textContent=voiceType==='qwen'?'Qwen cloned voice':voiceType==='kokoro'?'Kokoro local voice':voiceType==='system'?'Windows local voice':voiceType==='flite'?'Flite local voice':'Text only';if(voiceType==='off'){$('speak').checked=false;$('speak').disabled=true;}}).catch(err=>warn('Could not load local settings: '+err.message)).finally(()=>{clearTimeout(settingsTimeout);settingsReady=true;controls();});
  controls();
  pollTelemetry();elapsedTimer=setInterval(showElapsed,250);
})();
