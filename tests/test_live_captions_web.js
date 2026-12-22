const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const app = readFileSync(join(__dirname,'..','antitype_local','web','app.js'),'utf8');
const drain = () => new Promise(resolve => setImmediate(resolve));
const response = (status, body) => ({ok:status>=200&&status<300,status,json:async()=>body});
const finalResponse = () => response(200,{transcript:'Final transcription',reply:'Local reply',timing:{stt_ms:1,brain_ms:2,voice_ms:0}});
const provisional = transcript => response(200,{transcript,provisional:true});

async function harness({ partial, final=finalResponse, maxSeconds=25 }={}){
  let nextTimer=1,node,streamRequests=0,trackStopped=false;
  const timers=new Map(),elements=new Map(),windowEvents=new Map(),requests=[],trackEvents=new Map();
  const element=id=>{
    if(!elements.has(id))elements.set(id,{hidden:false,disabled:false,textContent:'',value:'',checked:false,
      children:[],classList:{toggle(){}},events:new Map(),
      addEventListener(name,callback){this.events.set(name,callback);},
      querySelector(){return null;},append(item){this.children.push(item);},replaceChildren(){this.children=[];}
    });
    return elements.get(id);
  };
  const track={stop(){trackStopped=true;},addEventListener(name,callback){trackEvents.set(name,callback);}};
  const connection=()=>({connect(){},disconnect(){}});
  class AudioContext {
    constructor(){this.sampleRate=16000;this.state='running';this.destination={};this.audioWorklet={addModule:async()=>{}};}
    createMediaStreamSource(){return connection();}
  }
  class AudioWorkletNode {
    constructor(){node=this;this.events=new Map();this.port={onmessage:null,postMessage:(message)=>{
      if(message==='stop')this.port.onmessage?.({data:'done'});
    }};}
    addEventListener(name,callback){this.events.set(name,callback);}
    connect(){} disconnect(){}
  }
  class OfflineAudioContext {
    constructor(_channels,length){this.length=length;this.destination={};}
    createBuffer(){return {copyToChannel:samples=>{this.samples=samples;}};}
    createBufferSource(){return {...connection(),start(){}};}
    async startRendering(){return {getChannelData:()=>this.samples};}
  }
  const document={hidden:false,getElementById:element,querySelector:()=>({content:'test-token'}),createElement:()=>({})};
  const window={addEventListener:(name,callback)=>windowEvents.set(name,callback)};
  const fetch=async(url,options={})=>{
    requests.push({url,options,body:options.body&&JSON.parse(options.body)});
    if(url==='/api/status')return response(200,{max_recording_seconds:maxSeconds,max_input_chars:2000,voice:'off',model:'test'});
    if(url==='/api/progress')return response(200,{});
    if(url==='/api/partial')return partial?partial(options):provisional('Live version');
    if(url==='/api/turn')return final(options);
    throw new Error('Unexpected fetch '+url);
  };
  vm.runInNewContext(app,{document,window,fetch,AudioContext,AudioWorkletNode,OfflineAudioContext,
    AbortController,Float32Array,btoa,atob,performance,cancelAnimationFrame(){},
    navigator:{mediaDevices:{getUserMedia:async()=>{streamRequests++;return {getTracks:()=>[track]};}}},
    setTimeout:(fn,ms)=>{const id=nextTimer++;timers.set(id,{fn,ms});return id;},
    clearTimeout:id=>timers.delete(id),setInterval:()=>0,clearInterval(){}});
  await drain();
  const runTimer=async ms=>{
    const next=[...timers].find(([,timer])=>timer.ms===ms);
    assert.ok(next,'Expected scheduled timer '+ms);
    timers.delete(next[0]);next[1].fn();await drain();
  };
  return {element,requests,timers,runTimer,
    get streamRequests(){return streamRequests;},get trackStopped(){return trackStopped;},
    partials:()=>requests.filter(r=>r.url==='/api/partial'),turns:()=>requests.filter(r=>r.url==='/api/turn'),
    click:()=>element('mic').events.get('click')(),
    samples:count=>node.port.onmessage?.({data:new Float32Array(count)}),
    pagehide:()=>windowEvents.get('pagehide')(),
    disconnect:()=>trackEvents.get('ended')()
  };
}
function deferred(){
  let resolve;
  const promise=new Promise(done=>{resolve=done;});
  return {promise,resolve};
}
function wavFrames(payload){
  const wav=Buffer.from(payload.recording,'base64');
  assert.equal(wav.toString('ascii',0,4),'RIFF');
  assert.equal(wav.toString('ascii',8,12),'WAVE');
  assert.equal(wav.readUInt16LE(22),1);
  assert.equal(wav.readUInt32LE(24),16000);
  assert.equal(wav.readUInt16LE(34),16);
  return wav.readUInt32LE(40)/2;
}

test('explicit capture, revisable snapshots, authenticated and bounded WAV',async()=>{
  const pending=deferred();
  let count=0;
  const h=await harness({partial:()=>++count===1?pending.promise:provisional('Second revision')});
  assert.equal(h.streamRequests,0);assert.equal(h.partials().length,0);
  await h.click();assert.equal(h.streamRequests,1);
  h.samples(32000);await h.runTimer(1800);
  assert.equal(h.partials().length,1);
  assert.equal(h.partials()[0].options.headers['X-Local-Token'],'test-token');
  assert.equal(wavFrames(h.partials()[0].body),32000);
  h.samples(16000);
  assert.equal([...h.timers.values()].filter(t=>t.ms===3000).length,0,'no other partial timer during inference');
  pending.resolve(provisional('First revision'));await drain();
  assert.equal(h.element('live-caption-text').textContent,'First revision');
  await h.runTimer(3000);
  assert.equal(h.partials().length,2);
  assert.equal(wavFrames(h.partials()[1].body),48000);
  assert.equal(h.element('live-caption-text').textContent,'Second revision');
  assert.equal(h.turns().length,0);
  assert.equal(h.element('messages').children.length,0);
  await h.click();
  assert.equal(h.turns().length,1);
  assert.equal(wavFrames(h.turns()[0].body),48000);
  assert.equal(h.element('messages').children[0].textContent,'Final transcription');
  assert.equal(h.element('live-caption').hidden,true);
});

test('stopping releases microphone before pending preview finishes and suppresses stale caption',async()=>{
  const pending=deferred(),h=await harness({partial:()=>pending.promise});
  await h.click();h.samples(32000);await h.runTimer(1800);
  const stop=h.click();await drain();
  assert.equal(h.trackStopped,true);
  assert.equal(h.element('mic').disabled,true);
  assert.equal(h.element('send').disabled,true);
  assert.equal(h.turns().length,0);
  pending.resolve(provisional('Stale words'));await stop;
  assert.equal(h.turns().length,1);
  assert.equal(h.element('live-caption-text').textContent,'');
  assert.equal(h.element('mic').disabled,false);
  assert.equal(h.element('messages').children.length,2);
});

test('old server 404 disables further previews but still sends final audio',async()=>{
  const h=await harness({partial:()=>response(404,{error:'Not found.'})});
  await h.click();h.samples(32000);await h.runTimer(1800);
  assert.match(h.element('live-caption-status').textContent,/unavailable/);
  h.samples(16000);
  assert.equal([...h.timers.values()].filter(t=>t.ms===3000).length,0);
  await h.click();
  assert.equal(h.turns().length,1);assert.equal(h.partials().length,1);
});

test('pagehide aborts preview and microphone without final submission',async()=>{
  const h=await harness({partial:({signal})=>new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(new Error('aborted'))))});
  await h.click();h.samples(32000);await h.runTimer(1800);h.pagehide();await drain();
  assert.equal(h.trackStopped,true);
  assert.equal(h.partials()[0].options.signal.aborted,true);
  assert.equal(h.element('live-caption').hidden,true);
  assert.equal(h.turns().length,0);
});

test('configured sample limit forces final recording even if timer has not fired',async()=>{
  const h=await harness({maxSeconds:3});
  await h.click();h.samples(16000*4);await drain();
  assert.equal(h.trackStopped,true);assert.equal(h.turns().length,1);
  assert.equal(wavFrames(h.turns()[0].body),16000*3);
});

test('preview timeout releases UI and allows retry of rejected final 409 only',async()=>{
  let attempts=0;
  const h=await harness({
    partial:({signal})=>new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(new Error('aborted')))),
    final:()=>++attempts===1?response(409,{error:'Busy'}):finalResponse()
  });
  await h.click();h.samples(32000);await h.runTimer(1800);const stop=h.click();await drain();
  assert.equal(h.trackStopped,true);assert.equal(attempts,0);
  await h.runTimer(30000);
  assert.equal(h.partials()[0].options.signal.aborted,true);
  assert.equal(attempts,1);
  assert.equal(h.element('mic').disabled,true);
  await h.runTimer(1000);await stop;
  assert.equal(attempts,2);assert.equal(h.element('mic').disabled,false);
  assert.equal(h.element('messages').children.length,2);
});

test('non-409 final error is never retried',async()=>{
  const h=await harness({final:()=>response(503,{error:'Model unavailable'})});
  await h.click();h.samples(16000);await h.click();
  assert.equal(h.turns().length,1);
  assert.equal(h.element('warning').textContent,'Model unavailable');
  assert.equal(h.element('mic').disabled,false);
});

test('rejected audio can be recovered explicitly from page memory after bounded automatic retries',async()=>{
  let accepted=false;
  const h=await harness({final:()=>accepted?finalResponse():response(409,{error:'Busy'})});
  await h.click();h.samples(16000);const stop=h.click();await drain();
  for(let i=0;i<15;i++)await h.runTimer(1000);
  await stop;
  assert.equal(h.turns().length,16);
  assert.equal(h.element('voice-retry').hidden,false);
  assert.match(h.element('warning').textContent,/not submitted/);
  assert.equal(h.element('mic').disabled,true);
  assert.equal(h.element('retry-voice').disabled,false);
  accepted=true;
  await h.element('retry-voice').events.get('click')();
  assert.equal(h.turns().length,17);
  assert.equal(h.turns()[0].body.recording,h.turns()[16].body.recording);
  assert.equal(h.element('voice-retry').hidden,true);
  assert.equal(h.element('mic').disabled,false);
});

test('unsubmitted recording expires in page memory and is not sent again',async()=>{
  const h=await harness({final:()=>response(409,{error:'Busy'})});
  await h.click();h.samples(16000);const stop=h.click();await drain();
  for(let i=0;i<15;i++)await h.runTimer(1000);
  await stop;await h.runTimer(120000);
  assert.equal(h.turns().length,16);
  assert.equal(h.element('voice-retry').hidden,true);
  assert.equal(h.element('mic').disabled,false);
  assert.match(h.element('warning').textContent,/expired/);
  await h.element('retry-voice').events.get('click')();
  assert.equal(h.turns().length,16);
});

test('microphone disconnect cancels capture without sending a final turn',async()=>{
  const h=await harness();
  await h.click();h.samples(16000);h.disconnect();await drain();
  assert.equal(h.trackStopped,true);
  assert.equal(h.turns().length,0);
  assert.equal(h.element('live-caption').hidden,true);
  assert.match(h.element('warning').textContent,/disconnected/);
});
