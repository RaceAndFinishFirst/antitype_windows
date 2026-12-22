/* Optional lifelike face. Plays JPEG frames from the local renderer against the audio clock.
   The robot in avatar.js stays the fallback: it is shown whenever this face is not ready. */
(() => {
  const FPS=25,AHEAD=6,MAX_WAIT_MS=1000,FADE_MS=160;
  // Frames needed before starting, so that a renderer slower than playback does not run dry.
  function framesNeeded(total,perSecond){
    if(!Number.isFinite(total))return Infinity;
    if(!(perSecond>0))return Math.min(total,8);
    return Math.min(total,Math.max(4,Math.ceil(total*(1-perSecond/FPS))+4));
  }
  // Response body: u32 header length, JSON header with frame sizes, then the frames.
  function parseBatch(buffer){
    const length=new DataView(buffer).getUint32(0),header=JSON.parse(new TextDecoder().decode(new Uint8Array(buffer,4,length)));
    let offset=4+length;
    const frames=header.sizes.map(size=>{const frame=new Uint8Array(buffer,offset,size);offset+=size;return frame;});
    if(offset!==buffer.byteLength)throw new Error('Invalid face frames.');
    return {...header,frames};
  }
  if(typeof module==='object'&&module.exports){module.exports={framesNeeded,parseBatch};return;}

  const canvas=document.querySelector('#face'),toggle=document.querySelector('#face-toggle');
  if(!canvas||!toggle)return;
  const paint=canvas.getContext('2d'),previous=document.createElement('canvas').getContext('2d');
  let token='',live=false,wanted=true,idle=null,clips=[],shown=null,shownIndex=-1,fadeStart=0,raf=0,epoch=0,lastJob=0,leaving=false;
  const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const headers=()=>({'X-Local-Token':token});

  // Compressed frames are kept; only a few at a time are decoded, to keep page memory small.
  class Clip{
    constructor(loop){this.loop=loop;this.blobs=[];this.images=new Map();this.total=null;this.clock=null;this.closed=false;this.failed=false;}
    push(frames){for(const frame of frames)this.blobs.push(new Blob([frame],{type:'image/jpeg'}));}
    image(index){
      const count=this.blobs.length;if(!count)return null;
      const at=i=>this.loop?i%count:Math.min(i,count-1),keep=new Set();
      for(let i=0;i<=AHEAD;i++)keep.add(at(index+i));
      for(const [i,entry] of this.images)if(!keep.has(i)&&i!==at(index)){entry.bitmap?.close();entry.dropped=true;this.images.delete(i);}
      for(const i of keep)if(!this.images.has(i)){
        const entry={bitmap:null,dropped:false};this.images.set(i,entry);
        createImageBitmap(this.blobs[i]).then(bitmap=>{if(entry.dropped)bitmap.close();else entry.bitmap=bitmap;},()=>{});
      }
      return this.images.get(at(index))?.bitmap||null;
    }
    close(){this.closed=true;for(const entry of this.images.values()){entry.bitmap?.close();entry.dropped=true;}this.images.clear();this.blobs=[];}
  }
  async function batch(path){
    const response=await fetch(path,{headers:headers()});
    if(!response.ok)throw new Error('Face frames unavailable.');
    return parseBatch(await response.arrayBuffer());
  }
  function visible(){
    const show=live&&wanted;canvas.hidden=!show;window.localAvatar?.setCovered?.(show);
    window.stageLink?.setFace?.(show?canvas:null);
    toggle.hidden=!live;toggle.textContent=wanted?'Show robot':'Show lifelike face';
    if(show&&!raf)raf=requestAnimationFrame(draw);
  }
  function draw(now){
    raf=0;if(!live||!wanted||leaving)return;
    raf=requestAnimationFrame(draw);
    if(document.hidden)return;
    // The newest clip whose audio has started wins; otherwise loop the idle clip.
    let clip=idle,seconds=now/1000;
    for(const candidate of clips){
      const at=candidate.clock?candidate.clock():-1;
      if(at>=0&&candidate.blobs.length&&at<(candidate.total??Infinity)/FPS+.1){clip=candidate;seconds=at;}
    }
    const still=clip===idle&&window.localAvatar?.prefersReducedMotion?.();
    const index=still?0:Math.floor(seconds*FPS);
    if(clip===shown&&index===shownIndex&&now-fadeStart>FADE_MS)return;
    const image=clip.image(index);if(!image)return;
    if(canvas.width!==image.width){canvas.width=canvas.height=image.width;previous.canvas.width=previous.canvas.height=image.width;shown=null;}
    if(clip!==shown){if(shown){previous.drawImage(canvas,0,0);fadeStart=now;}shown=clip;}
    shownIndex=index;
    // A short cross-fade hides the jump between the idle loop and speech.
    const fade=Math.min(1,(now-fadeStart)/FADE_MS);
    paint.globalAlpha=1;if(fade<1)paint.drawImage(previous.canvas,0,0);
    paint.globalAlpha=fade;paint.drawImage(image,0,0);paint.globalAlpha=1;
  }
  async function receive(clip,job){
    try{
      for(let next=0;!clip.closed&&!leaving;){
        const result=await batch(`/api/face/frames?job=${job}&from=${next}`);
        if(clip.closed)return;
        if(result.total!==null)clip.total=result.total;
        clip.push(result.frames);next+=result.frames.length;
        if(result.error)throw new Error(result.error);
        if(result.done)return;
      }
    }catch{clip.failed=true;}
  }
  // Naming the last job keeps a late cancel from touching the next reply.
  function cancel(through){
    fetch('/api/face/cancel',{method:'POST',headers:{'Content-Type':'application/json',...headers()},body:JSON.stringify({through}),keepalive:true}).catch(()=>{});
  }
  window.localFace={
    get live(){return live&&wanted;},
    async connect(value){
      token=value;
      try{
        for(;;){
          const response=await fetch('/api/face/status',{headers:headers()});
          if(!response.ok||leaving)return;
          const status=await response.json();
          if(status.state==='failed'||status.state==='off'){toggle.title=status.reason||'';return;}
          if(status.state==='ready')break;
          await pause(1000);
        }
        const clip=new Clip(true);
        for(let done=false;!done;){
          const result=await batch('/api/face/idle?from='+clip.blobs.length);
          clip.push(result.frames);done=!result.frames.length||clip.blobs.length>=result.total;
        }
        if(!clip.blobs.length)return;
        idle=clip;live=true;visible();
      }catch{/* The robot stays. */}
    },
    // Resolve once playback can start, or null for "play audio without this face". Never rejects.
    // wait: hold back briefly for the first frames. Otherwise frames may still be arriving.
    async prepare(job,wait=true){
      if(!live||!wanted){cancel(job);return null;}
      lastJob=job;
      const clip=new Clip(false),mine=epoch,began=performance.now();clips.push(clip);void receive(clip,job);
      let first=0,firstCount=0;
      while(wait&&performance.now()-began<MAX_WAIT_MS&&!clip.failed&&mine===epoch){
        const count=clip.blobs.length,now=performance.now();
        if(count&&!first){first=now;firstCount=count;}
        const rate=now-first>=80&&count>firstCount?(count-firstCount)*1000/(now-first):0;
        if(count&&count>=framesNeeded(clip.total,rate))break;
        await pause(20);
      }
      if(mine!==epoch)return null;
      if(clip.failed){clip.close();clips=clips.filter(item=>item!==clip);return null;}
      clip.image(0);
      return {start(clock){clip.clock=clock;for(const old of clips)if(old!==clip&&old.clock&&old.clock()>(old.total??Infinity)/FPS+1)old.close();clips=clips.filter(item=>!item.closed);}};
    },
    stop(){
      epoch++;if(!clips.length)return;
      for(const clip of clips)clip.close();clips=[];cancel(lastJob);
    }
  };
  toggle.addEventListener('click',()=>{wanted=!wanted;if(!wanted)window.localFace.stop();visible();});
  window.addEventListener('pagehide',()=>{leaving=true;});
})();
