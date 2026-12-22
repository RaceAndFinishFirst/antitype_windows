/* Watch-only stage for OBS: the clone, a hologram scan bar and an AI CLONE display. */
(() => {
  const SWEEP_MS=900, SPAWN_MS=1700, SWEEP_GAP_MS=1800, AMBIENT_MS=9000, GLITCH_MS=420, INTERRUPTED_MS=1200;
  // When to sweep. "spawn" builds the clone up from the bottom; "scan" passes over it.
  function createSweeps(){
    let current=null,lastEnd=-Infinity;
    return {
      start(now,kind='scan',force=false){
        if(current&&!(force&&kind==='spawn'))return false;
        if(!force&&now-lastEnd<SWEEP_GAP_MS)return false;
        current={kind,started:now,length:kind==='spawn'?SPAWN_MS:SWEEP_MS};return true;
      },
      // y is the bar's height from the top of the frame, from just below it to just above.
      step(now){
        if(!current&&now-lastEnd>=AMBIENT_MS&&lastEnd>-Infinity)this.start(now);
        if(!current)return null;
        const p=(now-current.started)/current.length;
        if(p>=1){current=null;lastEnd=now;return null;}
        return {kind:current.kind,y:1.12-p*1.24,strength:current.kind==='spawn'?Math.min(1,(1-p)*5):Math.sin(Math.max(0,p)*Math.PI)};
      }
    };
  }
  // The mouth at one moment, from the pieces of speech reported so far.
  function createSpeech(){
    let pieces=[];
    return {
      add(now,{in_ms,fps,mouth}){pieces.push({at:now+in_ms,fps,mouth});},
      clear(){pieces=[];},
      pose(now){
        pieces=pieces.filter(piece=>now<piece.at+piece.mouth.length/2/piece.fps*1000);
        const piece=pieces.find(piece=>now>=piece.at);if(!piece)return {open:0,round:.5};
        const i=Math.min(piece.mouth.length/2-1,Math.floor((now-piece.at)*piece.fps/1000))*2;
        return {open:piece.mouth[i]/100,round:piece.mouth[i+1]/100};
      }
    };
  }
  // Where a picture lands in the frame, as [x, y, width, height] fractions. It fills the
  // frame unless that would cut off over a quarter of it; then it stands on the bottom edge.
  function placePicture(picture,frame){
    const ratio=picture/frame,cut=1-Math.min(ratio,1/ratio);
    const fill=cut<=.25,wide=ratio>1;
    const w=fill===wide?ratio:1,h=fill===wide?1:1/ratio;
    return [(1-w)/2,fill?(1-h)*.3:1-h,w,h];
  }
  if(typeof module==='object'&&module.exports){module.exports={createSweeps,createSpeech,placePicture};return;}

  const $=id=>document.getElementById(id),params=new URLSearchParams(location.search);
  const avatar=window.localAvatar,canvas=$('hologram'),hud=$('hud'),scan=$('scan'),fallback=$('avatar-fallback');
  document.body.classList.toggle('transparent',params.get('transparent')==='1');
  document.body.classList.toggle('no-hud',params.get('hud')==='0');
  const sweeps=createSweeps(),speech=createSpeech(),names={offline:'STANDBY',idle:'READY'};
  let state='offline',shown='',interruptedUntil=0,glitchFrom=-Infinity,spawned=false,facePicture=null,faceShowing=false,dirty=true;

  function createHologram(){
    const gl=canvas.getContext('webgl',{alpha:true,antialias:false});if(!gl)return null;
    const shader=(type,source)=>{const s=gl.createShader(type);gl.shaderSource(s,source);gl.compileShader(s);if(!gl.getShaderParameter(s,gl.COMPILE_STATUS))throw new Error(gl.getShaderInfoLog(s));return s;};
    const program=gl.createProgram();
    gl.attachShader(program,shader(gl.VERTEX_SHADER,`attribute vec2 a;varying vec2 uv;void main(){uv=vec2(a.x*.5+.5,.5-a.y*.5);gl_Position=vec4(a,0.,1.);}`));
    gl.attachShader(program,shader(gl.FRAGMENT_SHADER,`precision highp float;varying vec2 uv;
      uniform sampler2D picture;uniform vec4 place;uniform vec2 size;uniform float y,strength,spawn,glitch,time,feather;
      float hash(float n){return fract(sin(n*78.233)*43758.5453);}
      // Colours are premultiplied. Outside the picture there is nothing.
      vec4 at(vec2 p){
        vec2 q=(p-place.xy)/place.zw;
        vec2 inside=step(vec2(0.),q)*step(q,vec2(1.));
        float side=mix(1.,smoothstep(0.,.10,q.x)*smoothstep(0.,.10,1.-q.x)*smoothstep(0.,.08,q.y),feather);
        return texture2D(picture,clamp(q,0.,1.))*inside.x*inside.y*side;
      }
      void main(){
        vec2 p=uv;float row=floor(uv.y*46.),jump=hash(row+floor(time*24.));
        p.x+=glitch*(step(.62,jump)*(jump-.81)*.22);
        float d=uv.y-y,aura=exp(-d*d*380.)*strength,core=exp(-d*d*14000.)*strength,wide=exp(-d*d*120.)*strength;
        // Red and blue slip apart inside the bar, as on a badly tuned projector.
        vec2 slip=vec2((3.*aura+7.*glitch)/size.x,0.);
        vec4 mid=at(p),left=at(p-slip),right=at(p+slip);
        vec4 c=vec4(right.r,mid.g,left.b,max(mid.a,max(left.a,right.a)));
        vec2 e=vec2(2.5)/size;
        float edge=clamp(length(vec2(at(p+vec2(e.x,0.)).a-at(p-vec2(e.x,0.)).a,at(p+vec2(0.,e.y)).a-at(p-vec2(0.,e.y)).a)),0.,1.);
        vec3 cyan=vec3(.32,.94,1.),white=vec3(.94,.99,1.);
        float lines=.86+.14*sin(uv.y*size.y*1.6+time*22.);
        c.rgb=mix(c.rgb,cyan*lines*c.a,clamp(aura*.26+glitch*.10,0.,1.));
        c.rgb=mix(c.rgb,white*c.a,core*.62);
        float rim=edge*wide*.75;c=mix(c,vec4(mix(cyan,white,.35),1.),rim);
        // Spawning: only what the bar has passed exists, breaking up near the bar.
        float grain=hash(floor(uv.x*size.x/5.)+floor(uv.y*size.y/5.)*157.+floor(time*30.));
        float built=smoothstep(-.07,.03,d+(grain-.5)*.09);
        c*=mix(1.,built,spawn);
        gl_FragColor=c;
      }`));
    gl.linkProgram(program);if(!gl.getProgramParameter(program,gl.LINK_STATUS))throw new Error('Hologram shader failed to link');gl.useProgram(program);
    gl.bindBuffer(gl.ARRAY_BUFFER,gl.createBuffer());gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,1,-1,-1,1,1,1]),gl.STATIC_DRAW);
    const corner=gl.getAttribLocation(program,'a');gl.enableVertexAttribArray(corner);gl.vertexAttribPointer(corner,2,gl.FLOAT,false,0,0);
    gl.bindTexture(gl.TEXTURE_2D,gl.createTexture());
    for(const [name,value] of [[gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE],[gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE],[gl.TEXTURE_MIN_FILTER,gl.LINEAR],[gl.TEXTURE_MAG_FILTER,gl.LINEAR]])gl.texParameteri(gl.TEXTURE_2D,name,value);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL,true);
    const u={};for(const name of ['place','size','y','strength','spawn','glitch','time','feather'])u[name]=gl.getUniformLocation(program,name);
    let place=[0,0,1,1],feather=0,loaded=false;
    return {
      load(source,where,soft){gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,source);place=where;feather=soft?1:0;loaded=true;},
      draw(now,sweep,glitch){
        const w=Math.max(1,canvas.clientWidth),h=Math.max(1,canvas.clientHeight);
        if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h;gl.viewport(0,0,w,h);}
        gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT);if(!loaded||!spawned)return;
        gl.uniform4fv(u.place,place);gl.uniform2f(u.size,w,h);gl.uniform1f(u.time,now*.001%1000);gl.uniform1f(u.feather,feather);
        gl.uniform1f(u.y,sweep?sweep.y:2);gl.uniform1f(u.strength,sweep?sweep.strength:0);
        gl.uniform1f(u.spawn,sweep?.kind==='spawn'?1:0);gl.uniform1f(u.glitch,glitch);
        gl.drawArrays(gl.TRIANGLE_STRIP,0,4);
      }
    };
  }
  let hologram=null;
  try{hologram=createHologram();}catch(err){console.warn('Hologram unavailable:',err);}
  canvas.addEventListener('webglcontextlost',event=>{event.preventDefault();hologram=null;location.reload();});
  if(hologram){
    document.body.classList.add('composited');
    // Copy the robot in the moment it is drawn; its canvas is empty again afterwards.
    // It is enlarged a little, so that the shoulders run out of the bottom of the frame.
    avatar.onFrame=robot=>{if(!faceShowing){hologram?.load(robot,[-.14,-.12,1.28,1.28],false);dirty=true;}};
  }
  scan.hidden=!!hologram;

  function show(next){
    if(next===shown)return;shown=next;hud.dataset.state=next;$('hud-state').textContent=names[next]||next.toUpperCase();
  }
  function setState(next){
    if(next===state)return;
    const before=state,now=performance.now();state=next;
    avatar?.setState(next==='offline'?'idle':next);
    if(next!=='offline'&&!spawned){spawned=true;sweeps.start(now,'spawn',true);}
    else if(next==='speaking'||next==='listening'&&before==='idle')sweeps.start(now);
  }
  function interrupted(){
    const now=performance.now();speech.clear();interruptedUntil=now+INTERRUPTED_MS;glitchFrom=now;sweeps.start(now,'scan',true);
  }
  async function showFrame(jpeg){
    const bytes=Uint8Array.from(atob(jpeg),c=>c.charCodeAt(0));
    const picture=await createImageBitmap(new Blob([bytes],{type:'image/jpeg'}));
    if(!faceShowing){picture.close();return;}
    facePicture?.close();facePicture=picture;dirty=true;
    const where=placePicture(picture.width/picture.height,canvas.clientWidth/canvas.clientHeight);
    hologram?.load(picture,where,where[2]<.999||where[3]<.999);
  }
  let sweeping=false;
  function frame(now){
    requestAnimationFrame(frame);
    const pose=state==='speaking'?speech.pose(now):{open:0,round:.5};
    avatar?.setPose(pose);
    show(now<interruptedUntil?'interrupted':state);
    $('hud-level').style.transform=`scaleX(${pose.open.toFixed(2)})`;
    const sweep=sweeps.step(now),glitch=Math.max(0,1-(now-glitchFrom)/GLITCH_MS);
    if(!hologram){
      if(sweep&&!sweeping){scan.classList.remove('sweeping');void scan.offsetWidth;scan.classList.add('sweeping');}
    }else if(dirty||sweep||sweeping||glitch){dirty=false;hologram.draw(now,sweep,glitch);}
    sweeping=!!sweep;
  }
  window.addEventListener('resize',()=>{dirty=true;});

  function handle(event){
    if(event.type==='state')setState(event.state);
    else if(event.type==='speech')speech.add(performance.now(),event);
    else if(event.type==='silence')speech.clear();
    else if(event.type==='interrupted')interrupted();
    else if(event.type==='face')faceShowing=event.showing;
    else if(event.type==='frame')showFrame(event.jpeg).catch(()=>{});
  }
  async function follow(){
    const token=document.querySelector('meta[name="stage-token"]').content;
    for(;;){
      try{
        const response=await fetch('/api/stage/events',{headers:{'X-Local-Token':token}});
        // Antitype was restarted, so this page's token is out of date.
        if(response.status===403){location.reload();return;}
        if(!response.ok)throw new Error('Stage events unavailable');
        const reader=response.body.getReader(),decoder=new TextDecoder();let text='';
        for(;;){
          const {done,value}=await reader.read();if(done)break;
          text+=decoder.decode(value,{stream:true});
          const lines=text.split('\n');text=lines.pop();
          for(const line of lines)if(line)handle(JSON.parse(line));
        }
      }catch{}
      speech.clear();setState('offline');
      await new Promise(resolve=>setTimeout(resolve,1000));
    }
  }
  // /stage?demo=1 plays a made-up conversation on a loop, for setting up the shot.
  async function rehearse(){
    const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
    const talk=ms=>{const mouth=[];for(let i=0;i<ms*.03;i++)mouth.push(Math.round(100*Math.max(0,Math.sin(i*.62)*.55+Math.sin(i*.23)*.35)),Math.round(50+35*Math.sin(i*.31)));speech.add(performance.now(),{in_ms:0,fps:30,mouth});};
    for(;;){
      setState('idle');await wait(3500);setState('listening');await wait(3000);setState('thinking');await wait(2000);
      setState('speaking');talk(5000);await wait(5000);setState('listening');await wait(2500);setState('thinking');await wait(1500);
      setState('speaking');talk(6000);await wait(2500);interrupted();setState('listening');await wait(3000);
    }
  }
  requestAnimationFrame(frame);
  if(params.get('demo')==='1')void rehearse();else void follow();
})();
