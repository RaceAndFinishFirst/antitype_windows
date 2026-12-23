const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const app = readFileSync(join(__dirname,'..','antitype_local','web','app.js'),'utf8');
const vad = readFileSync(join(__dirname,'..','antitype_local','web','vad.js'),'utf8');
const phone = readFileSync(join(__dirname,'..','antitype_local','web','phone.js'),'utf8');
const wordClock = readFileSync(join(__dirname,'..','antitype_local','web','word-clock.js'),'utf8');
const drain = async () => {for(let i=0;i<5;i++)await new Promise(resolve => setImmediate(resolve));};
const response = (status, body) => ({ok:status>=200&&status<300,status,json:async()=>body});
const timing = {stt_ms:1,brain_ms:2,voice_ms:0,first_text_ms:2,first_audio_ms:null,total_ms:3};
const line = event => new TextEncoder().encode(JSON.stringify(event)+'\n');
const streamed = (...events) => ({ok:true,status:200,body:new ReadableStream({start(c){events.forEach(e=>c.enqueue(line(e)));c.close();}})});
const finalResponse = () => streamed({type:'transcript',text:'Final transcription'},{type:'text',delta:'Local '},{type:'text',delta:'reply'},{type:'done',reply:'Local reply',timing});
// A reply the test feeds one event at a time.
function openReply(){
  let controller;const body=new ReadableStream({start(c){controller=c;}});
  return {response:{ok:true,status:200,body},send:async event=>{controller.enqueue(line(event));await drain();},end:async()=>{controller.close();await drain();}};
}
const provisional = transcript => response(200,{transcript,provisional:true});

async function harness({ partial, final=finalResponse, maxSeconds=25, rate=16000, previewProvider='whisper', progress=()=>({}), isPhone=false, audioMode='normal', permission=null }={}){
  let nextTimer=1,node,streamRequests=0,trackStopped=false,nextFrame=1,source,analyser,clock=0,contextAudio,resumes=0,awaitPermission;const sources=[],frames=new Map(),avatarEvents=[];
  const timers=new Map(),elements=new Map(),windowEvents=new Map(),documentEvents=new Map(),requests=[],trackEvents=new Map(),audioEvents=new Map();
  const element=id=>{
    if(!elements.has(id))elements.set(id,{hidden:false,disabled:false,textContent:'',value:'',checked:false,
      children:[],classList:{toggle(){},add(){}},events:new Map(),
      addEventListener(name,callback){this.events.set(name,callback);},
      querySelector(){return null;},append(item){this.children.push(item);},replaceChildren(){this.children=[];}
    });
    return elements.get(id);
  };
  const track={stop(){trackStopped=true;},addEventListener(name,callback){trackEvents.set(name,callback);}};
  const connection=()=>({connect(){},disconnect(){}});
  class AudioContext {
    constructor(){contextAudio=this;this.sampleRate=rate;this.state=audioMode==='normal'?'running':'suspended';this.destination={};this.audioWorklet={addModule:async()=>{}};}
    resume(){
      resumes++;
      if(audioMode==='blocked')return new Promise(()=>{});
      if(audioMode==='permission-first'&&!streamRequests)return new Promise(resolve=>{awaitPermission=resolve;});
      this.state='running';return Promise.resolve();
    }
    addEventListener(name,cb){audioEvents.set(name,cb);}
    removeEventListener(name,cb){if(audioEvents.get(name)===cb)audioEvents.delete(name);}
    get currentTime(){return clock;}
    createMediaStreamSource(){return connection();}
    async decodeAudioData(){return {duration:1,sampleRate:rate,getChannelData:()=>new Float32Array(rate).fill(.1)};}
    createBufferSource(){source={onended:null,stopped:false,disconnected:false,connect(){},start(at){this.at=at;},stop(){this.stopped=true;},disconnect(){this.disconnected=true;}};sources.push(source);return source;}
    createAnalyser(){analyser={fftSize:0,frequencyBinCount:512,connect(){},disconnected:false,disconnect(){this.disconnected=true;},getFloatTimeDomainData(samples){samples.fill(.1);},getByteFrequencyData(spectrum){spectrum.fill(100);}};return analyser;}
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
    async startRendering(){return {getChannelData:()=>Float32Array.from({length:this.length},(_,i)=>this.samples[Math.floor(i*rate/16000)]||0)};}
  }
  const document={hidden:false,addEventListener:(name,cb)=>documentEvents.set(name,cb),getElementById:element,querySelector:()=>({content:'test-token'}),createElement:()=>({classList:{names:[],add(name){this.names.push(name);}},remove(){this.removed=true;}})};
  const window={addEventListener:(name,callback)=>windowEvents.set(name,callback),localAvatar:{setState:state=>avatarEvents.push(state),setMouth:value=>avatarEvents.push('mouth:'+value),setSpeechSamples:()=>avatarEvents.push('speech-samples'),setListeningSamples:()=>avatarEvents.push('listening-samples'),prefersReducedMotion:()=>false}};
  const fetch=async(url,options={})=>{
    requests.push({url,options,body:options.body&&JSON.parse(options.body)});
    if(url==='/api/status')return response(200,{max_recording_seconds:maxSeconds,max_input_chars:2000,voice:'off',model:'test',preview_provider:previewProvider});
    if(url==='/api/progress')return response(200,progress());
    if(url==='/api/partial')return partial?partial(options):provisional('Live version');
    if(url==='/api/turn/stream')return final(options);if(url==='/api/interrupt')return response(200,{ok:true}); if(url==='/api/partial/reset')return response(200,{ok:true});
    throw new Error('Unexpected fetch '+url);
  };
  const context=vm.createContext({document,window,fetch,AudioContext,AudioWorkletNode,OfflineAudioContext,
    AbortController,TextDecoder,Float32Array,btoa,atob,performance,crypto:require('node:crypto').webcrypto,cancelAnimationFrame:id=>frames.delete(id),requestAnimationFrame:fn=>{const id=nextFrame++;frames.set(id,fn);return id;},
    navigator:{mediaDevices:{getUserMedia:async()=>{
      streamRequests++;if(permission)await permission;
      // Simulate an Android audio route switch while permission is acquired:
      // the first resume settles, but the new route interrupts the context.
      if(audioMode==='permission-first'){contextAudio.state='interrupted';awaitPermission?.();}
      return {getTracks:()=>[track]};
    }}},
    setTimeout:(fn,ms)=>{const id=nextTimer++;timers.set(id,{fn,ms});return id;},
    clearTimeout:id=>timers.delete(id),setInterval:()=>0,clearInterval(){}});
  vm.runInContext(vad,context);vm.runInContext(wordClock,context);vm.runInContext(app,context);if(isPhone)vm.runInContext(phone,context);
  await drain();
  const runTimer=async ms=>{
    const next=[...timers].find(([,timer])=>timer.ms===ms);
    assert.ok(next,'Expected scheduled timer '+ms);
    timers.delete(next[0]);next[1].fn();await drain();
  };
  return {element,requests,sources,advance:seconds=>{clock+=seconds;},interrupts:()=>requests.filter(r=>r.url==='/api/interrupt').map(r=>r.body),
    toggleHandsFree:()=>element('hands-free').events.get('change')(),
    timers,runTimer,frames,avatarEvents, get source(){return source;},get analyser(){return analyser;},tickFrame(now){const callbacks=[...frames.values()];frames.clear();callbacks.forEach(fn=>fn(now));},
    get streamRequests(){return streamRequests;},get trackStopped(){return trackStopped;},get resumes(){return resumes;},
    call:async()=>{element('call').events.get('click')();await drain();},
    audioState:async state=>{contextAudio.state=state;audioEvents.get('statechange')?.();await drain();},
    visibility:async hidden=>{document.hidden=hidden;documentEvents.get('visibilitychange')?.();await drain();},
    partials:()=>requests.filter(r=>r.url==='/api/partial'),turns:()=>requests.filter(r=>r.url==='/api/turn/stream'),
    click:()=>element('mic').events.get('click')(),
    samples:count=>node.port.onmessage?.({data:new Float32Array(count)}), sampleWave:samples=>node.port.onmessage?.({data:samples}),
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

test('Sherpa snapshots preserve exact PCM prefix at 44.1kHz and advance per-recording ID/sequence',async()=>{
  const h=await harness({previewProvider:'sherpa',rate:44100});
  await h.click();
  h.sampleWave(Float32Array.from({length:42001},(_,i)=>.3*Math.sin(i*.031)));
  await h.runTimer(900);const first=h.partials()[0].body;
  assert.match(first.recording_id,/^[a-f0-9]{32}$/);assert.equal(first.sequence,1);
  h.sampleWave(Float32Array.from({length:22049},(_,i)=>.2*Math.cos(i*.044)));
  await h.runTimer(1100);const second=h.partials()[1].body;
  assert.equal(second.recording_id,first.recording_id);assert.equal(second.sequence,2);
  const a=Buffer.from(first.recording,'base64').subarray(44),b=Buffer.from(second.recording,'base64').subarray(44);
  assert.ok(b.length>a.length);assert.deepEqual(b.subarray(0,a.length),a);
  await h.click();assert.equal(h.turns().length,1);
  assert.equal(h.turns()[0].body.recording_id,undefined);
  await h.click();h.samples(42001);await h.runTimer(900);
  assert.notEqual(h.partials()[2].body.recording_id,first.recording_id);
  assert.equal(h.partials()[2].body.sequence,1);
  await h.click();
});
test('Sherpa cancellation waits on the active preview before resetting only its ID',async()=>{
  const pending=deferred(),h=await harness({previewProvider:'sherpa',partial:()=>pending.promise});
  await h.click();h.samples(16000);await h.runTimer(900);h.disconnect();await drain();
  assert.equal(h.trackStopped,true);
  assert.equal(h.requests.filter(r=>r.url==='/api/partial/reset').length,0);
  pending.resolve(provisional('discarded'));await drain();
  const resets=h.requests.filter(r=>r.url==='/api/partial/reset');
  assert.equal(resets.length,1);assert.equal(resets[0].body.recording_id,h.partials()[0].body.recording_id);
  assert.equal(h.turns().length,0);
});
test('preload status separates startup result from current model residency',async()=>{
  let snapshot={preload:{state:'loading',elapsed_ms:4500,load_ms:null},model:{state:'not_loaded'}};
  const h=await harness({progress:()=>snapshot});
  assert.equal(h.element('state').textContent,'Preparing local model');
  assert.match(h.element('preload-status').textContent,/in progress \(4.5 s\)/);
  snapshot={preload:{state:'ready',elapsed_ms:7200,load_ms:7000},model:{state:'not_loaded'}};
  await h.runTimer(2500);
  assert.equal(h.element('state').textContent,'Ready');
  assert.match(h.element('preload-status').textContent,/completed \(7.0 s\)/);
  assert.equal(h.element('model-residency').textContent,'Model not resident');
  snapshot={preload:{state:'failed',elapsed_ms:1000,reason:'Test failure'}};
  await h.runTimer(2500);assert.match(h.element('preload-status').textContent,/failed.*Test failure/);
});

test('avatar receives listening samples and playback spectral samples, then stops cleanly',async()=>{
  const h=await harness({final:()=>streamed({type:'transcript',text:'Final'},{type:'text',delta:'Spoken'},{type:'audio',index:0,audio_b64:'AA=='},{type:'done',reply:'Spoken',timing})});
  await h.click();assert.equal(h.avatarEvents.at(-1),'listening');
  h.samples(16000);assert.equal(h.avatarEvents.at(-1),'listening-samples');
  await h.click();
  assert.equal(h.avatarEvents.at(-1),'speaking');assert.equal(h.frames.size,1);
  h.tickFrame(100);assert.equal(h.avatarEvents.at(-1),'speech-samples');
  h.element('stop').events.get('click')();
  assert.equal(h.source.stopped,true);assert.equal(h.source.disconnected,true);assert.equal(h.analyser.disconnected,true);
  assert.equal(h.frames.size,0);assert.equal(h.avatarEvents.at(-1),'idle');
});

const audio=(index,end)=>({type:'audio',index,display_end:end,audio_b64:'AA=='});
async function type(h,text){h.element('message').value=text;const sent=h.element('composer').events.get('submit')({preventDefault(){}});await drain();return sent;}

test('spoken pieces play back to back while the answer is still being written',async()=>{
  const reply=openReply(),h=await harness({final:()=>reply.response});
  h.element('speak').checked=true;
  void type(h,'Hello');await drain();
  await reply.send({type:'transcript',text:'Hello'});
  await reply.send({type:'text',delta:'One two.'});await reply.send(audio(0,8));
  assert.equal(h.element('state').textContent,'Speaking');
  assert.equal(h.sources.length,1);
  await reply.send({type:'text',delta:' Three four.'});await reply.send(audio(1,20));
  assert.ok(Math.abs(h.sources[1].at-h.sources[0].at-1)<1e-9,'the second piece starts when the first ends');
  assert.equal(h.element('messages').children.length,1,'text waits for audible playback');
  h.advance(.03);h.tickFrame(30);
  assert.equal(h.element('messages').children[1].textContent,'One');
  h.advance(.6);h.tickFrame(630);
  assert.equal(h.element('messages').children[1].textContent,'One two.');
  h.advance(.4);h.tickFrame(1030);
  assert.equal(h.element('messages').children[1].textContent,'One two. Three');
  h.sources[0].onended();
  h.advance(1);h.tickFrame(2030);h.sources[1].onended();
  assert.equal(h.analyser.disconnected,false,'a gap between pieces does not end the reply');
  await reply.send({type:'done',reply:'One two. Three four.',timing});await reply.end();
  assert.equal(h.analyser.disconnected,true);assert.equal(h.element('state').textContent,'Ready');
  assert.equal(h.element('messages').children[1].textContent,'One two. Three four.');
  assert.match(h.element('timing').textContent,/Voice started after/);
  assert.equal(h.interrupts().length,0);
});

test('Interrupt silences the reply, reports what was heard, and ignores late events',async()=>{
  const reply=openReply(),h=await harness({final:()=>reply.response});
  h.element('speak').checked=true;
  void type(h,'Hello');await drain();
  await reply.send({type:'transcript',text:'Hello'});await reply.send({type:'text',delta:'One. Two. Three.'});
  for(const [i,end] of [[0,4],[1,9],[2,16]])await reply.send(audio(i,end));
  h.advance(1.5);
  h.element('stop').events.get('click')();await drain();
  assert.ok(h.sources.every(source=>source.stopped));
  assert.equal(h.element('messages').children[1].textContent,'One. Two.');
  h.advance(4);h.tickFrame(5500);
  await reply.send({type:'text',delta:' Never spoken.'});await reply.end();
  assert.equal(h.element('messages').children[1].textContent,'One. Two.');
  assert.deepEqual(h.interrupts().map(b=>[b.heard,b.discard]),[[2,false]]);
  assert.equal(h.interrupts()[0].turn_id,h.turns()[0].body.turn_id);
  assert.equal(h.element('state').textContent,'Ready');assert.equal(h.element('send').disabled,false);
  assert.equal(h.turns()[0].options.signal.aborted,true);
});

test('a new message interrupts the running reply and is sent after the interruption',async()=>{
  const first=openReply();let turns=0;
  const h=await harness({final:()=>++turns===1?first.response:finalResponse()});
  void type(h,'Long question');await drain();
  assert.equal(h.element('send').disabled,true,'locked until the server accepts the turn');
  await first.send({type:'transcript',text:'Long question'});await first.send({type:'text',delta:'Well'});
  assert.equal(h.element('send').disabled,false);
  await type(h,'Never mind');await drain();
  const order=h.requests.map(r=>r.url).filter(url=>url==='/api/interrupt'||url==='/api/turn/stream');
  assert.deepEqual(order,['/api/turn/stream','/api/interrupt','/api/turn/stream']);
  assert.equal(h.interrupts()[0].heard,undefined,'text replies are read, not heard');
  await first.send({type:'text',delta:' too late'}).catch(()=>{});
  assert.deepEqual(h.element('messages').children.map(m=>m.textContent),['Long question','Well','Never mind','Local reply']);
});

test('an error in the middle of a reply is shown and leaves the page usable',async()=>{
  const h=await harness({final:()=>streamed({type:'transcript',text:'Hi'},{type:'text',delta:'Well'},{type:'error',error:'Model crashed'})});
  await type(h,'Hi');await drain();
  assert.equal(h.element('warning').textContent,'Model crashed');assert.equal(h.element('send').disabled,false);
});

// Hands-free: 16 kHz, in the worklet's 2048-sample blocks.
const speech=seconds=>Float32Array.from({length:Math.round(16000*seconds)},(_,i)=>.2*Math.sin(i*.2));
const silence=seconds=>new Float32Array(Math.round(16000*seconds)).fill(.001);
async function say(h,samples){for(let i=0;i<samples.length;i+=2048)h.sampleWave(samples.slice(i,i+2048));await drain();}

test('Global Connect starts the very first voice turn without typing or waiting for the first browser resume',async()=>{
  const h=await harness({isPhone:true,audioMode:'permission-first'});
  await h.call();
  assert.equal(h.streamRequests,1,'permission must be requested even while initial resume is awaiting it');
  assert.equal(h.resumes,2,'resume the interrupted audio route after permission');
  assert.equal(h.element('state').textContent,'Listening');
  assert.equal(h.element('call').textContent,'End call');
  assert.equal(h.element('mic-check').hidden,false);
  await h.runTimer(3000);
  assert.match(h.element('mic-status').textContent,/No audio received/);
  await say(h,speech(1));await say(h,silence(1));
  assert.equal(h.turns().length,1);
  assert.ok(h.turns()[0].body.recording);
  assert.equal(h.turns()[0].body.message,undefined);
  assert.match(h.element('mic-status').textContent,/Microphone active/);
  await h.audioState('interrupted');
  assert.equal(h.resumes,3,'recover a later mobile audio interruption');
  await h.call();
  assert.equal(h.trackStopped,true);
  assert.equal(h.element('mic-check').hidden,true);
});
test('blocked browser audio times out, releases capture and permits a fresh Call',async()=>{
  const h=await harness({isPhone:true,audioMode:'blocked'});
  await h.call();
  assert.equal(h.streamRequests,1);
  assert.equal(h.element('call').textContent,'Connecting…');
  await h.runTimer(5000);await h.runTimer(5000);
  assert.equal(h.trackStopped,true);assert.equal(h.element('call').disabled,false);
  assert.match(h.element('warning').textContent,/Browser audio is paused/);
  assert.equal(h.turns().length,0);
});
test('backgrounding while permission is pending cannot leave a live microphone',async()=>{
  const pending=deferred(),h=await harness({isPhone:true,permission:pending.promise});
  await h.call();assert.equal(h.element('call').textContent,'Connecting…');
  await h.visibility(true);pending.resolve();await drain();
  assert.equal(h.element('call').textContent,'Call');
  assert.equal(h.trackStopped,true);
  assert.equal(h.turns().length,0);
});

test('hands-free sends an utterance after a pause and keeps the microphone open',async()=>{
  const h=await harness();
  await h.toggleHandsFree();assert.equal(h.element('state').textContent,'Listening');
  await say(h,silence(2));assert.equal(h.turns().length,0);
  await say(h,speech(1));assert.equal(h.element('state').textContent,'Recording');
  await say(h,silence(.4));assert.equal(h.turns().length,0,'a short pause does not end the turn');
  await say(h,speech(1));await say(h,silence(1));
  assert.equal(h.turns().length,1);
  const seconds=wavFrames(h.turns()[0].body)/16000;
  assert.ok(seconds>2.8&&seconds<3.8,'speech, the short pause, pre-roll and end pause: '+seconds);
  assert.equal(h.trackStopped,false);assert.equal(h.element('state').textContent,'Listening');
  await say(h,speech(1));await say(h,silence(1));assert.equal(h.turns().length,2);
  await h.click();assert.equal(h.trackStopped,true);assert.equal(h.element('state').textContent,'Ready');
});

test('talking over a spoken reply interrupts it, but quieter echo does not',async()=>{
  const reply=openReply(),h=await harness({final:()=>reply.response});
  h.element('speak').checked=true;await h.toggleHandsFree();
  await say(h,silence(1));await say(h,speech(1));await say(h,silence(1));
  await reply.send({type:'transcript',text:'Tell me'});await reply.send({type:'text',delta:'One. Two.'});
  await reply.send(audio(0));await reply.send(audio(1));h.advance(.5);
  await say(h,speech(1).map(v=>v*.04));
  assert.equal(h.interrupts().length,0);assert.equal(h.element('state').textContent,'Speaking');
  await say(h,speech(.6));
  assert.deepEqual(h.interrupts().map(b=>[b.heard,b.discard]),[[1,false]]);
  assert.ok(h.sources.every(source=>source.stopped));assert.equal(h.element('state').textContent,'Recording');
});

test('carrying on after a pause resends both parts as one question',async()=>{
  const first=openReply();let turns=0;
  const h=await harness({final:()=>++turns===1?first.response:finalResponse()});
  h.element('speak').checked=true;await h.toggleHandsFree();
  await say(h,silence(1));await say(h,speech(1));await say(h,silence(1));
  await first.send({type:'transcript',text:'What is'});
  const before=wavFrames(h.turns()[0].body);
  await say(h,speech(1));
  assert.deepEqual(h.interrupts().map(b=>[b.heard,b.discard]),[[0,true]]);
  assert.equal(h.element('messages').children[0].removed,true);
  await say(h,silence(1));
  assert.equal(h.turns().length,2);
  assert.ok(wavFrames(h.turns()[1].body)>before+16000);
});

test('hands-free ignores sounds without words and steady noise',async()=>{
  const h=await harness({maxSeconds:3,final:()=>response(400,{error:'No speech detected. Try again.'})});
  await h.toggleHandsFree();await say(h,silence(1));await say(h,speech(.3));await say(h,silence(1));
  assert.equal(h.turns().length,1);assert.equal(h.element('warning').hidden,true);assert.equal(h.element('state').textContent,'Listening');
  await say(h,speech(12));
  assert.equal(h.turns().length,2,'a sound that never pauses is learned as background');
});
