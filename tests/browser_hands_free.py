"""Optional real-browser test of hands-free mode, streaming speech and interruption.

Install Playwright and its Chromium, or set ANTITYPE_CHROMIUM. Chromium plays a
generated WAV as the microphone; the language model and voice are stand-ins.
Run: python tests/browser_hands_free.py
"""
import array
import math
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antitype_local.audio import pcm_wav, read_wav
from antitype_local.config import LocalConfig
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer
from playwright.sync_api import sync_playwright


def tone(seconds, level, rate=48000):
    # Syllable-like loudness changes, so noise suppression treats it as speech.
    return array.array("h", (int(level * 32767 * (0.6 + 0.4 * math.sin(i / rate * 2 * math.pi * 4)) *
        sum(math.sin(i / rate * 2 * math.pi * f) for f in (140, 280, 420, 900, 1300)) / 5) for i in range(int(seconds * rate))))


class Brain:
    def stream(self, messages, cancel):
        for i in range(12):
            if cancel.is_set():
                return
            time.sleep(0.15)
            yield f"This is sentence number {i + 1}. "


class Speech:
    seconds = []

    def transcribe(self, audio):
        pcm, rate = read_wav(audio, 25)
        self.seconds.append(round(len(pcm) / 2 / rate, 2))
        return f"Utterance {len(self.seconds)}"

    def synthesize(self, text):
        time.sleep(0.1)
        return pcm_wav(tone(1.2, 0.3, 16000).tobytes(), 16000)


# Speak, pause while the reply plays, then talk over the reply.
microphone = tone(2, 0) + tone(1.5, 0.6) + tone(4, 0) + tone(1.5, 0.6) + tone(60, 0)
speech = Speech()
conversation = Conversation(LocalConfig(Path.cwd(), preview_provider="whisper"), brain=Brain(), stt=speech, voice=speech)
conversation.preview = lambda *args, **kwargs: "caption"
server = LocalServer(conversation, port=0)
threading.Thread(target=server.serve_forever, daemon=True).start()
try:
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as p:
        wav = Path(folder) / "microphone.wav"
        wav.write_bytes(pcm_wav(microphone.tobytes(), 48000))
        browser = p.chromium.launch(executable_path=os.environ.get("ANTITYPE_CHROMIUM"), headless=True, args=[
            "--no-sandbox", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
            f"--use-file-for-fake-audio-capture={wav}%noloop", "--enable-unsafe-swiftshader", "--mute-audio"])
        page = browser.new_context(viewport={"width": 1360, "height": 800}, permissions=["microphone"]).new_page()
        errors, remote = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: None if r.url.startswith((server.origin, "data:", "blob:")) else remote.append(r.url))
        page.goto(server.origin)
        page.locator("#hands-free").check()
        page.get_by_text("Utterance 1").wait_for(timeout=10000)
        page.locator("#state", has_text="Speaking").wait_for(timeout=5000)
        if shot := os.environ.get("ANTITYPE_SMOKE_SCREENSHOT"):
            page.wait_for_timeout(400)
            page.screenshot(path=shot)
        page.locator(".message.interrupted").wait_for(timeout=10000)
        page.get_by_text("Utterance 2").wait_for(timeout=10000)
        heard = [m["content"] for m in conversation.history if m["role"] == "assistant"]
        page.locator("#timing", has_text="Voice started after").wait_for(timeout=15000)
        print("Utterance lengths (s):", speech.seconds)
        print("Remembered from the interrupted reply:", heard)
        print("Timing:", page.locator("#timing").text_content())
        page.locator("#hands-free").uncheck()
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert len(heard) == 1 and heard[0].startswith("This is sentence number 1.") and "12" not in heard[0], heard
        assert not errors and not remote, (errors, remote)
        browser.close()
finally:
    server.shutdown()
    server.server_close()
print("Hands-free browser test passed.")
