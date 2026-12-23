/* Optional isolated real-browser smoke, no Playwright or model downloads.
 * Node 22+ (built-in WebSocket), local Chromium/Edge executable.
 * Run: node tests/browser_cdp_smoke.js
 * Override executable: ANTITYPE_CHROMIUM; optional screenshot: ANTITYPE_SMOKE_SCREENSHOT.
 */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const http=require('node:http');
const {spawn}=require('node:child_process');
const {setTimeout:sleep}=require('node:timers/promises');
const web=path.join(__dirname,'..','antitype_local','web');
const candidates=[
  process.env.ANTITYPE_CHROMIUM,
  path.join(process.env.ProgramFiles||'C:/Program Files','Google/Chrome/Application/chrome.exe'),
  path.join(process.env['ProgramFiles(x86)']||'C:/Program Files (x86)','Microsoft/Edge/Application/msedge.exe')
].filter(Boolean);
const exe=candidates.find(candidate=>fs.existsSync(candidate));
if(!exe||typeof WebSocket!=='function')throw Error('Installed Chromium/Edge and Node WebSocket required.');
const profile=fs.mkdtempSync(path.join(os.tmpdir(),'antitype-smoke-'));
const token='mock-browser-smoke-token';
const routes={'/':'index.html','/styles.css':'styles.css','/app.js':'app.js','/word-clock.js':'word-clock.js','/avatar.js':'avatar.js','/vad.js':'vad.js','/pcm-worklet.js':'pcm-worklet.js','/clone-setup.js':'clone-setup.js','/clone-setup.css':'clone-setup.css','/settings.js':'settings.js','/settings.css':'settings.css','/diagnostics.js':'diagnostics.js','/diagnostics.css':'diagnostics.css'};
const types={'.html':'text/html; charset=utf-8','.css':'text/css; charset=utf-8','.js':'text/javascript; charset=utf-8'};
const requests=[];
const server=http.createServer(async(req,res)=>{
  const send=(code,data,type='application/json')=>{res.writeHead(code,{'Content-Type':type,'Cache-Control':'no-store','Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'",'Permissions-Policy':'camera=(), microphone=(self)'});res.end(data);};
  const json=(code,body)=>send(code,JSON.stringify(body));
  if(req.method==='GET'){
    if(routes[req.url]){
      const file=path.join(web,routes[req.url]);let body=fs.readFileSync(file,'utf8');if(req.url==='/')body=body.replace('__LOCAL_TOKEN__',token).replace('__CLONE_SETUP_DIALOG__',fs.readFileSync(path.join(web,'clone-setup-dialog.html'),'utf8')).replace('__SETTINGS_DIALOG__',fs.readFileSync(path.join(web,'settings-dialog.html'),'utf8')).replace('__DIAGNOSTICS_DIALOG__',fs.readFileSync(path.join(web,'diagnostics-dialog.html'),'utf8'));
      return send(200,body,types[path.extname(file)]);
    }
    if(req.url==='/api/status')return json(200,{model:'mock-local',voice:'off',max_input_chars:2000,max_recording_seconds:8,preview_provider:'whisper'});
    if(req.url==='/api/progress')return json(200,{phase:'idle',gpu:{name:'Mock GPU',used_mib:2048,total_mib:12288,utilization_pct:0},model:{state:'not_loaded'},preload:{state:'ready',elapsed_ms:1000,load_ms:800}});
    return json(404,{error:'Not found'});
  }
  if(req.headers['x-local-token']!==token)return json(403,{error:'Forbidden'});
  let length=0;for await(const chunk of req){length+=chunk.length;if(length>2e6)return json(413,{error:'Too large'});}
  requests.push({path:req.url,length});
  if(req.url==='/api/partial')return json(200,{transcript:'Synthetic provisional words',provisional:true});
  if(req.url==='/api/turn/stream')return send(200,[{type:'transcript',text:'Synthetic final words'},{type:'text',delta:'Mock assistant '},{type:'text',delta:'response'},
    {type:'done',interrupted:false,reply:'Mock assistant response',timing:{stt_ms:1,brain_ms:2,voice_ms:0,first_text_ms:2,first_audio_ms:null,total_ms:3}}].map(e=>JSON.stringify(e)+'\n').join(''),'application/x-ndjson');
  if(req.url==='/api/interrupt')return json(200,{ok:true});
  if(req.url==='/api/reset')return json(200,{ok:true});
  return json(404,{error:'Not found'});
});
async function waitFor(fn,timeout=8000,label='condition'){
  const until=Date.now()+timeout;
  while(Date.now()<until){const value=await fn();if(value)return value;await sleep(100);}
  throw Error('Timed out: '+label);
}
async function connect(url){
  const ws=new WebSocket(url);
  await new Promise((resolve,reject)=>{ws.addEventListener('open',resolve,{once:true});ws.addEventListener('error',()=>reject(Error('CDP WebSocket unavailable')),{once:true});});
  let nextId=0;const pending=new Map(),events=[];
  ws.addEventListener('message',event=>{
    const msg=JSON.parse(event.data);
    if(msg.id){const handlers=pending.get(msg.id);if(handlers){pending.delete(msg.id);if(msg.error)handlers.reject(Error(msg.error.message));else handlers.resolve(msg.result);}}
    else events.push(msg);
  });
  return {ws,events,call(method,params={}){
    return new Promise((resolve,reject)=>{const id=++nextId;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});
  }};
}
async function main(){
  let child,cdp,closed=false,stderr='';
  try{
    await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve);});
    const origin='http://127.0.0.1:'+server.address().port;
    child=spawn(exe,[
      '--headless=new','--disable-crash-reporter','--disable-breakpad','--noerrdialogs','--disable-gpu','--use-angle=swiftshader','--enable-unsafe-swiftshader',
      '--disable-background-networking','--disable-component-update','--disable-sync','--no-first-run','--no-default-browser-check',
      '--disable-extensions','--disable-features=MediaRouter,OptimizationHints,AutofillServerCommunication',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
      '--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--mute-audio',
      '--remote-debugging-port=0','--remote-debugging-address=127.0.0.1','--user-data-dir='+profile,'about:blank'
    ],{windowsHide:true,stdio:['ignore','ignore','pipe']});
    child.stderr.on('data',data=>{stderr=(stderr+data).slice(-2000);});
    let launchError;child.on('error',err=>launchError=err);child.on('exit',()=>closed=true);
    const port=await waitFor(()=>{
      if(launchError)throw launchError;
      if(closed)throw Error('Browser exited before CDP startup: '+stderr);
      try{return fs.readFileSync(path.join(profile,'DevToolsActivePort'),'utf8').split(/\r?\n/)[0];}catch{return null;}
    },10000,'browser debugging port');
    const targets=await (await fetch('http://127.0.0.1:'+port+'/json/list')).json();
    cdp=await connect(targets.find(t=>t.type==='page').webSocketDebuggerUrl);
    await cdp.call('Page.enable');await cdp.call('Runtime.enable');await cdp.call('Network.enable');
    await cdp.call('Emulation.setDeviceMetricsOverride',{width:1360,height:800,deviceScaleFactor:1,mobile:false});
    const evaluate=async expression=>{
      const result=await cdp.call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true,userGesture:true});
      if(result.exceptionDetails)throw Error(result.exceptionDetails.text+': '+(result.exceptionDetails.exception?.description||''));
      return result.result.value;
    };
    const wait=expression=>waitFor(()=>evaluate(expression),10000,expression);
    await cdp.call('Page.navigate',{url:origin});
    await wait("document.querySelector('#model')?.textContent==='mock-local'");
    await wait("document.querySelector('#preload-status')?.textContent.includes('Startup preload completed')");
    const renderer=await evaluate(`(()=>{const c=document.querySelector('#avatar');if(c.hidden)return 'CSS fallback';
      const gl=c.getContext('webgl');if(!gl)return 'CSS fallback';const debug=gl.getExtension('WEBGL_debug_renderer_info');
      return debug?gl.getParameter(debug.UNMASKED_RENDERER_WEBGL):gl.getParameter(gl.RENDERER);})()`);
    assert.ok(await evaluate("!document.querySelector('#avatar').hidden||!document.querySelector('#avatar-fallback').hidden"));
    await evaluate("document.querySelector('#message').value='Hello local mock';document.querySelector('#send').click();true");
    await wait("document.querySelector('#messages').textContent.includes('Mock assistant response')");
    await evaluate("document.querySelector('#mic').click();true");
    await wait("document.querySelector('#mic-label').textContent==='Stop recording'");
    await wait("document.querySelector('#live-caption-text').textContent==='Synthetic provisional words'");
    await evaluate("document.querySelector('#mic').click();true");
    await wait("document.querySelector('#messages').textContent.includes('Synthetic final words')");
    assert.ok(requests.some(r=>r.path==='/api/partial'&&r.length>1000));
    assert.equal(requests.filter(r=>r.path==='/api/turn/stream').length,2);
    await cdp.call('Emulation.setEmulatedMedia',{features:[{name:'prefers-reduced-motion',value:'reduce'}]});
    await wait("window.localAvatar.prefersReducedMotion()");
    if(process.env.ANTITYPE_SMOKE_SCREENSHOT){
      const screenshot=await cdp.call('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});
      fs.writeFileSync(process.env.ANTITYPE_SMOKE_SCREENSHOT,Buffer.from(screenshot.data,'base64'));
    }
    await cdp.call('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
    assert.ok(await evaluate('document.documentElement.scrollWidth<=window.innerWidth'));
    const errors=cdp.events.filter(e=>e.method==='Runtime.exceptionThrown');
    const remote=cdp.events.filter(e=>e.method==='Network.requestWillBeSent'&&!e.params.request.url.startsWith(origin)&&!e.params.request.url.startsWith('data:'));
    assert.equal(errors.length,0,JSON.stringify(errors));
    assert.equal(remote.length,0,JSON.stringify(remote));
    console.log('Isolated browser smoke passed: text, fake mic, captions, final WAV, reduced motion, mobile layout, no page errors or remote requests.');
    console.log('Avatar renderer:',renderer);
  }finally{
    if(cdp){try{await Promise.race([cdp.call('Browser.close'),sleep(1000)]);}catch{}try{cdp.ws.close();}catch{}}
    if(child&&!closed){child.kill();await sleep(500);}
    server.close();
    // Delete only our freshly-created temporary profile, not any real browser profile.
    const relative=path.relative(os.tmpdir(),profile);
    if(relative.startsWith('antitype-smoke-')&&!relative.includes(path.sep)&&!path.isAbsolute(relative)){
      try{fs.rmSync(profile,{recursive:true,force:true,maxRetries:3,retryDelay:100});}catch{}
    }
  }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
