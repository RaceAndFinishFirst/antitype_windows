/* Tells the /stage page in OBS what the clone is doing. Sends no text and no sound. */
(() => {
  const FPS=30, FACE_INTERVAL_MS=40, FACE_IDLE_MS=1000, FACE_MAX_SIDE=720;
  const clamp=(value,low=0,high=1)=>Math.max(low,Math.min(high,Number.isFinite(value)?value:0));
  // The whole mouth movement of one spoken piece, worked out before it plays, so
  // that the stage stays in time even while this window is covered. Values are
  // open,round pairs from 0 to 100, following speechPose in avatar.js.
  function mouthTrack(samples,rate,fps=FPS){
    const track=[],step=rate/fps,blend=1-Math.exp(-2*Math.PI*1400/rate);let low=0;
    for(let start=0;start<samples.length&&track.length<4000;start+=step){
      const from=Math.floor(start),to=Math.min(samples.length,Math.floor(start+step));if(to<=from)break;
      let all=0,lows=0,highs=0;
      for(let i=from;i<to;i++){
        low+=(samples[i]-low)*blend;const high=samples[i]-low;
        all+=samples[i]*samples[i];lows+=low*low;highs+=high*high;
      }
      const open=Math.pow(clamp((Math.sqrt(all/(to-from))-.008)/.15),.64);
      const lowLevel=Math.sqrt(lows),highLevel=Math.sqrt(highs);
      const round=open<.015?.5:clamp(1-1.6*highLevel/(lowLevel+highLevel||1),.12,.88);
      track.push(Math.round(open*100),Math.round(round*100));
    }
    return track;
  }
  if(typeof module==='object'&&module.exports){module.exports={mouthTrack};return;}

  const token=document.querySelector('meta[name="local-token"]')?.content;
  if(!token)return;
  let queue=Promise.resolve(),lastState=null,face=null,faceTimer=0;
  const canvas=document.createElement('canvas'),context=canvas.getContext('2d');
  function post(route,type,body,keepalive=false){
    return fetch(route,{method:'POST',headers:{'Content-Type':type,'X-Local-Token':token},body,keepalive}).then(r=>r.ok?r.json():{});
  }
  // One at a time, so that the stage sees them in order. The stage is optional:
  // a failed report must never disturb the conversation.
  function report(build){
    queue=queue.then(()=>post('/api/stage/report','application/json',JSON.stringify(build()))).catch(()=>({}));
    return queue;
  }
  async function sendFace(){
    const source=face;let delay=FACE_INTERVAL_MS;const started=performance.now();
    try{
      const width=source.videoWidth||source.naturalWidth||source.width,height=source.videoHeight||source.naturalHeight||source.height;
      let watching=true;
      // A canvas has this size until something is drawn on it.
      const blank=source instanceof HTMLCanvasElement&&width===300&&height===150;
      if(width&&height&&!blank){
        const scale=Math.min(1,FACE_MAX_SIDE/Math.max(width,height));
        canvas.width=Math.round(width*scale);canvas.height=Math.round(height*scale);
        context.drawImage(source,0,0,canvas.width,canvas.height);
        const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/jpeg',.9));
        if(blob&&face===source)({watching}=await post('/api/stage/frame','image/jpeg',blob));
      }
      if(!watching)delay=FACE_IDLE_MS;
    }catch{delay=FACE_IDLE_MS;}
    if(face)faceTimer=setTimeout(sendFace,Math.max(0,delay-(performance.now()-started)));
  }
  window.stageLink={
    state(state){if(state===lastState)return;lastState=state;void report(()=>({type:'state',state}));},
    // buffer: the AudioBuffer about to play; seconds: how long until it is heard.
    speech(buffer,seconds){
      const due=performance.now()+seconds*1000,mouth=mouthTrack(buffer.getChannelData(0),buffer.sampleRate);
      if(mouth.length)void report(()=>({type:'speech',in_ms:Math.round(due-performance.now()),fps:FPS,mouth}));
    },
    silence(){void report(()=>({type:'silence'}));},
    interrupted(){void report(()=>({type:'interrupted'}));},
    // The canvas, img or video now showing a lifelike face, or null for the robot.
    setFace(element){
      if(element===face)return;
      const had=!!face;face=element;clearTimeout(faceTimer);
      if(had!==!!face)void report(()=>({type:'face',showing:!!element})).then(()=>{if(face===element&&element)void sendFace();});
    }
  };
  window.addEventListener('pagehide',()=>{
    for(const body of [{type:'silence'},{type:'state',state:'idle'}])post('/api/stage/report','application/json',JSON.stringify(body),true).catch(()=>{});
    lastState=null;
  });
})();
