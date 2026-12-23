const test=require('node:test');
const assert=require('node:assert/strict');
const {wordCues}=require('../antitype_local/web/word-clock.js');
const rate=1000;
test('first word waits for sound; subsequent words avoid internal silence',()=>{
  const samples=new Float32Array(4000);
  samples.fill(.2,500,1500);samples.fill(.2,2000,3500);
  const cues=wordCues('one two three four five',samples,rate);
  assert.equal(cues[0].at,.5);
  assert.equal(cues.length,5);
  assert.ok(cues.every(c=>c.at>=.5&&c.at<3.5&&!(c.at>=1.5&&c.at<2)));
  assert.ok(cues.every((c,i)=>!i||c.at>=cues[i-1].at));
  assert.equal(cues.at(-1).end,23);
});
test('longer words receive more time and offsets preserve unicode and spaces',()=>{
  const text='👋  **hello**\nextraordinary a';
  const cues=wordCues(text,new Float32Array(3000).fill(.2),rate);
  assert.deepEqual(cues.map(c=>text.slice(0,c.end)),['👋','👋  **hello**','👋  **hello**\nextraordinary',text]);
  assert.ok(cues[3].at-cues[2].at>cues[2].at-cues[1].at);
});
test('silent audio still has finite ordered fallback cues',()=>{
  const cues=wordCues('a b c',new Float32Array(3000),rate);
  assert.deepEqual(cues,[{at:0,end:1},{at:1,end:3},{at:2,end:5}]);
  assert.deepEqual(wordCues(' ',new Float32Array(100),rate),[]);
  assert.deepEqual(wordCues('a',new Float32Array(0),rate),[]);
});
