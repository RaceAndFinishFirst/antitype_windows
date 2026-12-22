/* The call button for Global Connect. A call is app.js's hands-free mode, with
 * the screen kept on and the browser's sound set up for a conversation.
 */
(() => {
  const $=id=>document.getElementById(id),call=$('call'),handsFree=$('hands-free'),warning=$('warning');
  const token=document.querySelector('meta[name="local-token"]').content;
  let live=false,screenLock=null,droppedCall=false;
  function warn(text){warning.textContent=text;warning.hidden=false;}
  // On browsers supporting Audio Session, select a call-friendly audio mode.
  function setAudioSession(type){try{if(navigator.audioSession&&navigator.audioSession.type!==type)navigator.audioSession.type=type;}catch{}}
  async function keepScreenOn(){
    try{
      const lock=await navigator.wakeLock?.request('screen');
      if(live)screenLock=lock;else await lock?.release();
    }catch{} // For example in Low Power Mode; the call still works.
  }
  // app.js calls this whenever its controls change.
  function update(){
    call.disabled=handsFree.disabled;
    call.textContent=live||handsFree.checked?(handsFree.disabled?'Connecting…':'End call'):'Call';
    call.classList.toggle('live',handsFree.checked);
    if(handsFree.checked&&!handsFree.disabled&&!live){live=true;void keepScreenOn();}
    else if(!handsFree.checked){
      if(live){live=false;void screenLock?.release().catch(()=>{});screenLock=null;}
      setAudioSession('auto');call.textContent='Call';
    }
  }
  window.phoneCall={update};
  function endCall(){if(handsFree.checked)handsFree.click();if(!$('stop').disabled)$('stop').click();}
  call.addEventListener('click',()=>{
    if(handsFree.checked){endCall();return;}
    setAudioSession('play-and-record');handsFree.click();
  });
  async function checkConnection(){
    try{
      const response=await fetch('/api/progress',{headers:{'X-Local-Token':token}});
      // Antitype was restarted on the PC, so this page's token is out of date.
      if(response.status===403)location.reload();
      else if(!response.ok)throw new Error();
    }catch{warn('Can’t reach Antitype. Check that Tailscale is on, and that Antitype is running on your PC with -Connect.');}
  }
  document.addEventListener('visibilitychange',()=>{
    if(!document.hidden){
      if(droppedCall)warn('The call ended because this page went to the background.');
      droppedCall=false;void checkConnection();return;
    }
    // Some browsers cut the microphone in the background, so end the call cleanly.
    if(handsFree.checked){droppedCall=true;endCall();}
  });
  // app.js shuts down when the page is left; Safari can bring back that stopped page.
  window.addEventListener('pageshow',event=>{if(event.persisted)location.reload();});
  update();
})();
