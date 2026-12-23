const test=require('node:test'),assert=require('node:assert/strict');
const d=require('../antitype_local/web/diagnostics.js');
test('copies only allowed numeric fields, even when input contains private content',()=>{
  const timing={stt_ms:410,first_text_ms:1333.3,first_audio_ms:2510,total_ms:3750,reply:'private sentence',token:'private token'};
  const result=d.sample(timing,'voice',2901.1);
  assert.deepEqual(result,{input:'voice',stt:410,firstText:1333,firstAudio:2510,playback:2901,total:3750});
  const report=d.report([result]);
  assert.match(report,/voice,410,1333,2510,2901,3750/);
  assert.doesNotMatch(report,/private/);
});
test('missing playback is distinct from zero and malformatted timings are rejected',()=>{
  assert.equal(d.sample({total_ms:-5},'voice',100),null);
  assert.equal(d.sample(null,'voice',0),null);
  assert.deepEqual(d.sample({total_ms:30,first_text_ms:10,first_audio_ms:null,stt_ms:0},'secret prompt',undefined),
    {input:'text',stt:0,firstText:10,firstAudio:null,playback:null,total:30});
  assert.equal(d.seconds(null),'—');assert.equal(d.seconds(0),'0.00 s');
});
test('median excludes missing values and computes odd and even samples',()=>{
  assert.equal(d.median([null]),null);assert.equal(d.median([100,300,200,null]),200);
  assert.equal(d.median([400,100]),250);assert.equal(d.LIMIT,12);
});
