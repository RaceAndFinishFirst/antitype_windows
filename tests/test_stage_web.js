const assert=require('node:assert/strict');
const test=require('node:test');
const web='../antitype_local/web/';
const {mouthTrack}=require(web+'stage-link.js');
const {createSweeps,createSpeech,placePicture}=require(web+'stage.js');

test('mouth track opens on sound, closes on silence, and rounds for low sounds',()=>{
  const rate=24000,tone=hz=>Float32Array.from({length:rate},(_,i)=>i<rate/2?Math.sin(i/rate*2*Math.PI*hz)*.2:0);
  const low=mouthTrack(tone(300),rate),high=mouthTrack(tone(4000),rate);
  assert.equal(low.length,60);
  assert.ok(low.every(v=>Number.isInteger(v)&&v>=0&&v<=100));
  assert.ok(low[10]>50);assert.equal(low[50],0);
  assert.ok(low[11]>high[11]+20);
  assert.ok(mouthTrack(new Float32Array(rate*200),rate).length<=4000);
});
test('speech poses follow the clock across queued pieces and stop when cleared',()=>{
  const speech=createSpeech();
  speech.add(1000,{in_ms:100,fps:10,mouth:[10,20,30,40]});speech.add(1000,{in_ms:300,fps:10,mouth:[50,60]});
  assert.equal(speech.pose(1050).open,0);
  assert.deepEqual(speech.pose(1210),{open:.3,round:.4});
  assert.equal(speech.pose(1350).open,.5);assert.equal(speech.pose(1450).open,0);
  speech.add(2000,{in_ms:-100,fps:10,mouth:[10,50,70,50]});assert.equal(speech.pose(2010).open,.7);
  speech.clear();assert.equal(speech.pose(2010).open,0);
});
test('sweeps rise, never overlap, and repeat by themselves',()=>{
  const sweeps=createSweeps();
  assert.equal(sweeps.step(0),null);
  assert.ok(sweeps.start(0,'spawn',true));assert.equal(sweeps.start(100),false);
  assert.ok(sweeps.step(100).y>sweeps.step(1500).y);assert.equal(sweeps.step(1700),null);
  assert.equal(sweeps.start(2000),false);assert.ok(sweeps.start(2000,'scan',true));
  assert.equal(sweeps.step(3000),null);assert.equal(sweeps.step(11900),null);
  assert.equal(sweeps.step(12001).kind,'scan');
});
test('a square face fills half a frame and stands whole in a full one',()=>{
  const near=(a,b)=>a.forEach((v,i)=>assert.ok(Math.abs(v-b[i])<1e-9,`${a}`));
  near(placePicture(1,960/1080),[-.0625,0,1.125,1]);
  near(placePicture(1,1920/1080),[.21875,0,.5625,1]);
  near(placePicture(1,1),[0,0,1,1]);
  near(placePicture(2,1),[0,.5,1,.5]);
});
