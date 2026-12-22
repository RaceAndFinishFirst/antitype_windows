"""Optional browser smoke test. Install playwright and its Chromium or set ANTITYPE_CHROMIUM. Uses mocked AI and a synthetic microphone."""
import os, sys, threading, math, array
from pathlib import Path
from unittest.mock import Mock
from dataclasses import replace
sys.path.insert(0,str(Path.cwd()))
from antitype_local.config import LocalConfig
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer
from antitype_local.audio import pcm_wav, read_wav
from playwright.sync_api import sync_playwright
brain=Mock();brain.stream.side_effect=lambda messages,cancel:iter(['I am running locally. ','How can I help?'])
stt=Mock(side_effect=None)
def transcribe(audio):
    pcm,rate=read_wav(audio,25)
    assert len(pcm)>=rate*.2*2
    return 'Microphone smoke test'
stt.transcribe.side_effect=transcribe
voice=Mock(); voice.synthesize.return_value=pcm_wav(array.array('h',(int(5000*math.sin(i*2*math.pi*220/16000)) for i in range(16000))).tobytes(),16000)
server=LocalServer(Conversation(LocalConfig(Path.cwd()),brain=brain,stt=stt,voice=voice),port=0)
thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
try:
 with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=os.environ.get('ANTITYPE_CHROMIUM'),headless=True,args=['--no-sandbox','--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--enable-unsafe-swiftshader'])
    context=browser.new_context(viewport={'width':1360,'height':800},permissions=['microphone'])
    page=context.new_page(); errors=[]; remote=[]
    page.on('pageerror',lambda e:errors.append(str(e)));page.on('request',lambda r:remote.append(r.url) if not r.url.startswith(server.origin) else None)
    page.goto(server.origin);page.wait_for_function("document.querySelector('#model').textContent==='qwen3:4b-instruct'")
    page.locator('#message').fill('Hello local assistant');page.locator('#send').click();page.get_by_text('I am running locally. How can I help?').wait_for();page.wait_for_timeout(250)
    assert page.locator('#avatar').is_visible(); print('Avatar WebGL:', page.evaluate("!!document.querySelector('#avatar').getContext('webgl')"))
    page.locator('#stop').click() if page.locator('#stop').is_enabled() else None
    page.locator('#mic').click();page.get_by_text('Stop recording').wait_for(timeout=5000);page.wait_for_timeout(1000);page.locator('#mic').click();page.get_by_text('Microphone smoke test').wait_for(timeout=10000);assert stt.transcribe.call_count==1
    page.wait_for_function("document.querySelector('#send').disabled===false"); page.locator('#clear').click();page.get_by_text('Talk or type to start.').wait_for();
    page.set_viewport_size({'width':390,'height':844});assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    print('Browser text, playback, mic/WAV, reset passed; page errors:',errors,'Remote requests:',remote);assert not errors and not remote
    browser.close()
finally:
 server.shutdown();server.server_close();thread.join(2)
