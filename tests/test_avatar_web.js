const assert=require('node:assert/strict');
const test=require('node:test');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');
const avatarPath=path.join(__dirname,'..','antitype_local','web','avatar.js');
const {speechPose,createMotion}=require(avatarPath);
const code=fs.readFileSync(avatarPath,'utf8');

test('speech amplitude is bounded, monotonic, and gated at silence',()=>{
  const wave=amp=>Float32Array.from({length:1024},(_,i)=>Math.sin(i*.2)*amp);
  assert.equal(speechPose(wave(0),[],16000).open,0);
  assert.equal(speechPose(wave(.002),[],16000).open,0);
  assert.ok(speechPose(wave(.08),[],16000).open>speechPose(wave(.02),[],16000).open);
  assert.equal(speechPose(wave(8),[],16000).open,1);
  assert.deepEqual(speechPose(new Float32Array([NaN,Infinity,-Infinity]),[],16000),{open:0,round:.5});
});
test('spectral balance changes rounded versus wide mouth without claiming phonemes',()=>{
  const samples=new Float32Array(1024).fill(.12),low=new Uint8Array(512),high=new Uint8Array(512);
  // 16k sample rate / 1024 FFT: low rich in 400-1000Hz, high rich in 2-5kHz
  low.fill(210,26,64);high.fill(210,128,320);
  const rounded=speechPose(samples,low,16000),wide=speechPose(samples,high,16000);
  assert.equal(rounded.open,wide.open);assert.ok(rounded.round>wide.round);
  assert.ok(rounded.round<=1&&wide.round>=0);
});
test('motion attacks quickly and releases smoothly independent of frame count',()=>{
  const a=createMotion(),b=createMotion();
  a.setState('speaking');b.setState('speaking');a.setSpeech({open:1,round:.8});b.setSpeech({open:1,round:.8});
  let x,y;for(let i=0;i<10;i++)x=a.step(10);for(let i=0;i<4;i++)y=b.step(25);
  assert.ok(x.open>.85);assert.ok(Math.abs(x.open-y.open)<1e-9);
  a.resetSpeech();const released=a.step(25);
  assert.ok(released.open>0&&released.open<x.open);
  assert.ok(a.step(125).open<released.open);
});
test('listening and reduced motion use explicit state, no mouth during listening or thinking',()=>{
  const m=createMotion();
  m.setSpeech({open:1,round:1});assert.equal(m.step(50).open,0);
  m.setState('listening');m.setListening(new Float32Array(32).fill(.2));
  assert.ok(m.step(80).listen>0);m.setState('thinking');
  assert.equal(m.step(30,true).listen,0);assert.equal(m.step(30,true).open,0);
  m.setState('speaking');m.setSpeech({open:1,round:1});
  assert.equal(m.step(10,true).open,m.step(100,true).open);
  assert.equal(m.setState('invalid'),false);
});
function browser({context=null,reduced=false}={}){
  const canvasEvents=new Map(),documentEvents=new Map(),windowEvents=new Map(),mediaEvents=new Map(),frames=new Map(),styles=new Map();
  let frameId=0;
  const canvas={hidden:false,width:0,height:0,clientWidth:600,clientHeight:600,
    getContext(){if(context instanceof Error)throw context;return context;},
    addEventListener(name,cb){canvasEvents.set(name,cb);}
  };
  const fallback={hidden:true,dataset:{},style:{setProperty:(name,value)=>styles.set(name,value)}};
  const document={hidden:false,querySelector:s=>s==='#avatar'?canvas:fallback,addEventListener:(name,cb)=>documentEvents.set(name,cb)};
  const media={matches:reduced,addEventListener:(name,cb)=>mediaEvents.set(name,cb)};
  const window={devicePixelRatio:2,matchMedia:()=>media,addEventListener:(name,cb)=>windowEvents.set(name,cb)};
  vm.runInNewContext(code,{window,document,Float32Array,Uint16Array,requestAnimationFrame:fn=>{frames.set(++frameId,fn);return frameId;},cancelAnimationFrame:id=>frames.delete(id)});
  return {canvas,fallback,styles,frames,api:window.localAvatar,
    tick(now){const calls=[...frames.values()];frames.clear();for(const cb of calls)cb(now);},
    setHidden(hidden){document.hidden=hidden;documentEvents.get('visibilitychange')();},
    setReduced(matching){media.matches=matching;mediaEvents.get('change')();},
    contextLost(){canvasEvents.get('webglcontextlost')({preventDefault(){}});},
    pagehide(){windowEvents.get('pagehide')();}
  };
}
test('CSS fallback preserves state and audio-driven mouth after context failure',()=>{
  for(const context of [null,new Error('WebGL denied')]){
    const b=browser({context});
    assert.equal(b.canvas.hidden,true);assert.equal(b.fallback.hidden,false);
    b.tick(100);assert.equal(b.fallback.dataset.state,'idle');
    b.api.setState('speaking');b.api.setSpeechSamples(new Float32Array(1024).fill(.12),new Uint8Array(512),16000);
    b.tick(140);
    assert.equal(b.fallback.dataset.state,'speaking');assert.ok(+b.styles.get('--mouth-height')>3);
    b.api.setMouth(0);b.api.setState('idle');b.tick(500);
    assert.equal(b.fallback.dataset.state,'idle');
    b.setHidden(true);assert.equal(b.frames.size,0);
    b.setHidden(false);assert.equal(b.frames.size,1);
    b.pagehide();assert.equal(b.frames.size,0);
  }
});
test('reduced-motion fallback draws static state once and resumes animation on opt out',()=>{
  const b=browser({reduced:true});b.tick(100);
  assert.equal(b.frames.size,0);assert.equal(b.styles.get('--drift'),'0px');
  b.api.setState('speaking');b.tick(140);const height=b.styles.get('--mouth-height');
  b.api.setSpeechSamples(new Float32Array(32).fill(.15),new Uint8Array(16),16000);
  assert.equal(b.frames.size,0);assert.equal(b.styles.get('--mouth-height'),height);
  b.setReduced(false);assert.equal(b.frames.size,1);
  b.tick(180);assert.equal(b.frames.size,1);
});
test('WebGL renderer draws bounded-pixel avatar and context loss switches to fallback',()=>{
  let draws=0,viewport;
  const gl=new Proxy({getShaderParameter:()=>true,getProgramParameter:()=>true,getAttribLocation:()=>0,
    getUniformLocation:()=>1,createShader:()=>({}),createProgram:()=>({}),createBuffer:()=>({}),
    drawElements:()=>draws++,viewport:(x,y,w,h)=>{viewport={w,h};}},{
      get(target,key){return key in target?target[key]:()=>{};}
  });
  const b=browser({context:gl});b.tick(100);
  assert.ok(draws>=10);
  assert.ok(viewport.w*viewport.h<=1250000);assert.ok(viewport.w<=750);
  assert.equal(b.canvas.hidden,false);assert.equal(b.fallback.hidden,true);
  const firstDrawCount=draws;b.tick(120);assert.equal(draws,firstDrawCount,'idle rendering decimated');
  b.contextLost();b.tick(180);
  assert.equal(draws,firstDrawCount);assert.equal(b.canvas.hidden,true);assert.equal(b.fallback.hidden,false);
});
