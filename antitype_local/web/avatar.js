/* Original procedural local avatar. No models, textures, remote assets or CDN. */
(() => {
  const finite = value => Number.isFinite(value) ? value : 0;
  const clamp = (value, low=0, high=1) => Math.max(low,Math.min(high,finite(value)));
  const smooth = (current,target,dt,tau) => current+(target-current)*(1-Math.exp(-clamp(dt,0,250)/tau));
  const modes = new Set(['idle','listening','thinking','speaking']);
  const rms = samples => {
    let sum=0;for(const value of samples)sum+=finite(value)*finite(value);
    return samples.length?Math.sqrt(sum/samples.length):0;
  };
  // This is audio-driven animation, not phoneme recognition. Use the vocal
  // envelope for openness and a coarse spectral balance for rounded/wide shapes.
  function speechPose(samples, spectrum, sampleRate) {
    const energy=rms(samples);
    const open=Math.pow(clamp((energy-.008)/.15),.64);
    if(open<.015||!spectrum?.length||!Number.isFinite(sampleRate)||sampleRate<=0)
      return {open,round:.5};
    let low=0,high=0,lowCount=0,highCount=0;
    for(let i=1;i<spectrum.length;i++){
      const hz=i*sampleRate/(spectrum.length*2);
      const bin=clamp(spectrum[i]/255);const power=bin*bin;
      if(hz>=200&&hz<1400){low+=power;lowCount++;}
      else if(hz>=1400&&hz<5500){high+=power;highCount++;}
    }
    low/=Math.max(1,lowCount);high/=Math.max(1,highCount);
    return {open,round:low+high>.001?clamp(low/(low+high),.12,.88):.5};
  }
  function createMotion() {
    let state='idle',targetOpen=0,targetRound=.5,targetListen=0,open=0,round=.5,listen=0;
    return {
      get state(){return state;},
      setState(next){if(!modes.has(next)||next===state)return false;state=next;if(state!=='speaking'){targetOpen=0;targetRound=.5;}if(state!=='listening')targetListen=0;return true;},
      setSpeech(pose){if(state==='speaking'){targetOpen=clamp(pose.open);targetRound=clamp(pose.round);}},
      resetSpeech(){targetOpen=0;targetRound=.5;},
      setListening(samples){if(state==='listening')targetListen=clamp(rms(samples)*12);},
      step(dt,reduced=false){
        if(reduced)return {state,open:state==='speaking'?.25:0,round:.5,listen:0};
        open=smooth(open,targetOpen,dt,targetOpen>open?42:105);
        round=smooth(round,targetRound,dt,75);
        listen=smooth(listen,targetListen,dt,100);targetListen*=Math.exp(-clamp(dt,0,250)/260);
        if(open<.001&&targetOpen===0)open=0;
        return {state,open,round,listen};
      }
    };
  }
  // Expose only deterministic calculations to Node tests, not DOM or WebGL.
  if(typeof module==='object'&&module.exports){module.exports={speechPose,createMotion};return;}

  const canvas=document.querySelector('#avatar'),fallback=document.querySelector('#avatar-fallback');
  if(!canvas||!fallback)return;
  const motion=createMotion();
  const reduce=window.matchMedia?.('(prefers-reduced-motion: reduce)');
  const palette={
    idle:{accent:[.28,.76,.79],eye:.95,light:.25},
    listening:{accent:[.35,.96,.78],eye:1.20,light:.45},
    thinking:{accent:[.93,.68,.29],eye:.68,light:.25},
    speaking:{accent:[.20,.93,.91],eye:1.06,light:.45}
  };
  let glRenderer=null,raf=0,last=0,disposed=false,needsDraw=true,covered=false;
  // The stage page is for filming: it always moves, and asks for a sharper robot.
  const options=canvas.dataset||{};
  function reduced(){return options.motion!=='always'&&!!reduce?.matches;}
  function schedule(){
    if(!disposed&&!covered&&!document.hidden&&!raf&&(!reduced()||needsDraw))raf=requestAnimationFrame(frame);
  }
  function invalidate(){needsDraw=true;schedule();}
  const api={
    setState(state){if(motion.setState(state))invalidate();},
    setMouth(value){if(value===0)motion.resetSpeech();else motion.setSpeech({open:value,round:.5});invalidate();},
    setSpeechSamples(samples,spectrum,sampleRate){if(!reduced())motion.setSpeech(speechPose(samples,spectrum,sampleRate));},
    setPose(pose){motion.setSpeech(pose);},
    setListeningSamples(samples){if(!reduced())motion.setListening(samples);},
    // Stop drawing while the optional lifelike face is shown instead.
    setCovered(value){covered=!!value;canvas.style.visibility=fallback.style.visibility=covered?'hidden':'';if(!covered){last=0;invalidate();}},
    prefersReducedMotion:reduced
  };
  window.localAvatar=api;

  function cssFrame(pose,now){
    const mode=palette[pose.state],still=reduced(),blink=still?1:now%5100<125?.13:1;
    fallback.dataset.state=pose.state;
    fallback.style.setProperty('--eye',String(mode.eye*blink));
    fallback.style.setProperty('--mouth-height',String(3+pose.open*23));
    fallback.style.setProperty('--mouth-width',String(26+pose.open*(1-pose.round)*14));
    fallback.style.setProperty('--mouth-round',String(4+pose.round*14));
    fallback.style.setProperty('--body-light',String(mode.light+pose.listen*.40+pose.open*.22));
    fallback.style.setProperty('--drift',still?'0px':String(Math.sin(now*.0015)*2)+'px');
  }
  function activateFallback(){
    glRenderer?.dispose();glRenderer=null;canvas.hidden=true;fallback.hidden=false;invalidate();
  }
  function createGL(gl){
    let vs,fs,program,vb,ib;
    function shader(type,source){
      const s=gl.createShader(type);gl.shaderSource(s,source);gl.compileShader(s);
      if(!gl.getShaderParameter(s,gl.COMPILE_STATUS)){gl.deleteShader(s);throw new Error('Avatar shader compilation failed');}
      return s;
    }
    function dispose(){
      if(vb)gl.deleteBuffer(vb);if(ib)gl.deleteBuffer(ib);if(program)gl.deleteProgram(program);
      if(vs)gl.deleteShader(vs);if(fs)gl.deleteShader(fs);
    }
    try {
      vs=shader(gl.VERTEX_SHADER,`attribute vec3 a;uniform vec3 pos,scale;uniform float yaw,aspect,bounce,lean;varying vec3 normal;
        void main(){float c=cos(yaw),s=sin(yaw);mat3 rotateY=mat3(c,0.,-s,0.,1.,0.,s,0.,c);float d=cos(lean),e=sin(lean);
        mat3 rotateZ=mat3(d,e,0.,-e,d,0.,0.,0.,1.);mat3 rotation=rotateZ*rotateY;
        vec3 p=rotation*(a*scale+pos);p.y+=bounce;normal=normalize(rotation*(a/scale));float z=5.4-p.z;
        gl_Position=vec4(p.x*3.0/aspect,p.y*3.0,z-1.6,z);}`);
      fs=shader(gl.FRAGMENT_SHADER,`precision mediump float;uniform vec3 paint;uniform float glow;varying vec3 normal;
        void main(){vec3 n=normalize(normal);float diffuse=max(0.,dot(n,normalize(vec3(-.55,.9,1.))));
        float spec=pow(max(0.,dot(n,normalize(vec3(-.45,.7,1.)))),16.0);float rim=pow(1.-max(n.z,0.),2.0);
        vec3 color=paint*(.39+diffuse*.70)+vec3(.14,.30,.36)*rim*.5+vec3(.30,.42,.45)*spec*.23+paint*glow;
        gl_FragColor=vec4(color,1.);}`);
      program=gl.createProgram();gl.attachShader(program,vs);gl.attachShader(program,fs);gl.linkProgram(program);
      if(!gl.getProgramParameter(program,gl.LINK_STATUS))throw new Error('Avatar shader link failed');gl.useProgram(program);
      // Shared low-poly ellipsoid, rather than a mesh per facial component.
      const detail=Number(options.detail)||1,verts=[],indices=[],rows=16*detail,cols=24*detail;
      for(let j=0;j<=rows;j++){const t=j*Math.PI/rows;for(let i=0;i<=cols;i++){
        const p=i*2*Math.PI/cols;verts.push(Math.sin(t)*Math.cos(p),Math.cos(t),Math.sin(t)*Math.sin(p));
      }}
      for(let j=0;j<rows;j++)for(let i=0;i<cols;i++){const a=j*(cols+1)+i,b=a+cols+1;indices.push(a,b,a+1,b,b+1,a+1);}
      vb=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,vb);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(verts),gl.STATIC_DRAW);
      const attr=gl.getAttribLocation(program,'a');gl.enableVertexAttribArray(attr);gl.vertexAttribPointer(attr,3,gl.FLOAT,false,0,0);
      ib=gl.createBuffer();gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,ib);gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,new Uint16Array(indices),gl.STATIC_DRAW);
      const u={};for(const key of ['pos','scale','yaw','aspect','bounce','lean','paint','glow'])u[key]=gl.getUniformLocation(program,key);
      gl.enable(gl.DEPTH_TEST);gl.depthFunc(gl.LEQUAL);gl.clearColor(0,0,0,0);
      function sphere(pos,scale,color,glow=0){
        gl.uniform3fv(u.pos,pos);gl.uniform3fv(u.scale,scale);gl.uniform3fv(u.paint,color);gl.uniform1f(u.glow,glow);
        gl.drawElements(gl.TRIANGLES,indices.length,gl.UNSIGNED_SHORT,0);
      }
      function draw(pose,now){
        // Cap density and total pixel count so the avatar stays cheap alongside inference.
        const width=Math.max(1,canvas.clientWidth),height=Math.max(1,canvas.clientHeight);
        const dpr=Math.min(window.devicePixelRatio||1,1.25,Math.sqrt((Number(options.pixels)||1250000)/(width*height)));
        const w=Math.max(1,Math.floor(width*dpr)),h=Math.max(1,Math.floor(height*dpr));
        if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h;gl.viewport(0,0,w,h);}
        gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
        const still=reduced(), mode=palette[pose.state], accent=mode.accent;
        const thinking=pose.state==='thinking',listening=pose.state==='listening',speaking=pose.state==='speaking';
        gl.uniform1f(u.aspect,w/h);
        gl.uniform1f(u.yaw,still?0:Math.sin(now*.0008)*(thinking?.11:.065));
        gl.uniform1f(u.bounce,still?0:Math.sin(now*.0015)*.018+(speaking?pose.open*.014:0));
        gl.uniform1f(u.lean,still?0:listening?-.045:thinking?.035:0);
        // Torso, segmented shoulders, neck and illuminated central indicator.
        sphere([0,-1.02,-.10],[.94,.43,.49],[.19,.31,.40]);
        sphere([-.67,-1.00,0],[.28,.28,.33],[.34,.48,.56]);
        sphere([.67,-1.00,0],[.28,.28,.33],[.34,.48,.56]);
        sphere([0,-.83,.28],[.33,.26,.20],[.09,.17,.22]);
        sphere([0,-.85,.47],[.095,.095,.025],accent,mode.light+pose.listen*.44+pose.open*.30);
        sphere([0,-.57,0],[.25,.30,.25],[.33,.49,.56]);
        // Matte shell and inset dark visor with mechanical temple guards.
        sphere([0,.31,-.025],[.76,.88,.67],[.53,.67,.72]);
        sphere([0,.28,.43],[.65,.65,.32],[.15,.29,.34]);
        sphere([0,.28,.51],[.61,.60,.26],[.035,.095,.13]);
        for(const x of [-.75,.75]){
          sphere([x,.29,0],[.125,.27,.22],[.31,.46,.53]);
          sphere([x*1.08,.29,.10],[.060,.15,.15],accent,mode.light);
        }
        const blink=still||listening?1:now%5100<125?.13:1;
        const eyeH=.070*mode.eye*blink,glance=still?0:thinking?Math.sin(now*.001)*.028:0;
        for(const x of [-.24,.24]){
          sphere([x+glance,.44,.734],[.135,eyeH,.035],accent,.65);
          sphere([x+glance-.021,.44+eyeH*.24,.762],[.021,Math.max(.006,eyeH*.28),.012],[.80,1.,.99],.2);
        }
        // Visor mouth: a dark opening plus luminous perimeter and interior detail.
        const mouthWidth=.15+pose.open*(1-pose.round)*.072;
        const mouthHeight=.015+pose.open*(.075+.045*pose.round);
        sphere([0,.065,.757],[mouthWidth+.014,mouthHeight+.010,.026],accent,.46);
        sphere([0,.065,.779],[mouthWidth,mouthHeight,.018],[.013,.047,.055]);
        if(pose.open>.12)sphere([0,.065-mouthHeight*.40,.795],[mouthWidth*.52,mouthHeight*.25,.009],accent,.18);
      }
      return {draw,dispose};
    }catch(err){dispose();throw err;}
  }
  function frame(now){
    raf=0;if(disposed||covered||document.hidden)return;
    const interval=api.onFrame?28:motion.state==='idle'?66:33;
    if(!needsDraw&&!reduced()&&now-last<interval){schedule();return;}
    const dt=last?now-last:interval;last=now;needsDraw=false;
    const pose=motion.step(dt,reduced());
    if(glRenderer){
      try{glRenderer.draw(pose,now);api.onFrame?.(canvas);}
      catch{activateFallback();cssFrame(pose,now);}
    }else cssFrame(pose,now);
    schedule();
  }
  try{
    const gl=canvas.getContext('webgl',{alpha:true,antialias:true,powerPreference:'low-power'});
    if(!gl)activateFallback();else glRenderer=createGL(gl);
  }catch{activateFallback();}
  canvas.addEventListener('webglcontextlost',event=>{event.preventDefault();activateFallback();});
  function visibility(){
    if(document.hidden){if(raf)cancelAnimationFrame(raf);raf=0;last=0;}
    else invalidate();
  }
  document.addEventListener('visibilitychange',visibility);
  window.addEventListener('resize',invalidate);
  reduce?.addEventListener?.('change',invalidate);
  window.addEventListener('pagehide',()=>{disposed=true;if(raf)cancelAnimationFrame(raf);raf=0;});
  window.addEventListener('pageshow',()=>{disposed=false;last=0;invalidate();});
  invalidate();
})();
