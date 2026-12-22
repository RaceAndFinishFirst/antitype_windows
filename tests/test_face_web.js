const assert=require('node:assert/strict');
const test=require('node:test');
const path=require('node:path');
const {framesNeeded,parseBatch}=require(path.join(__dirname,'..','antitype_local','web','face.js'));

test('a fast renderer starts almost at once and a slow one builds a lead',()=>{
  assert.equal(framesNeeded(200,60),4);
  assert.equal(framesNeeded(200,25),4);
  assert.equal(framesNeeded(200,12.5),104);
  assert.equal(framesNeeded(3,60),3);
  assert.equal(framesNeeded(200,0),8);
  assert.equal(framesNeeded(null,60),Infinity);
});
test('frame batches are split by their declared sizes and checked',()=>{
  const pack=(header,body)=>{const head=Buffer.from(JSON.stringify(header)),size=Buffer.alloc(4);size.writeUInt32BE(head.length);
    const all=Buffer.concat([size,head,Buffer.from(body)]);return all.buffer.slice(all.byteOffset,all.byteOffset+all.length);};
  const result=parseBatch(pack({total:2,done:true,sizes:[2,3]},'aabbb'));
  assert.deepEqual(result.frames.map(f=>Buffer.from(f).toString()),['aa','bbb']);assert.equal(result.done,true);
  assert.throws(()=>parseBatch(pack({total:2,done:true,sizes:[2,2]},'aabbb')));
});
