"""Optional real-browser test of the /stage page that OBS shows.

Install Playwright and its Chromium, or set ANTITYPE_CHROMIUM. The dashboard and
the stage run in two separate browsers, as Chrome and OBS do; the language model
and voice are stand-ins. ANTITYPE_STAGE_SHOTS names a folder for screenshots.
Run: python tests/browser_stage.py
"""
import array
import math
import os
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antitype_local.audio import pcm_wav
from antitype_local.config import LocalConfig
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer
from playwright.sync_api import sync_playwright


class Brain:
    def stream(self, messages, cancel):
        time.sleep(1)
        for i in range(8):
            if cancel.is_set():
                return
            time.sleep(0.15)
            yield f"This is sentence number {i + 1}. "


class Voice:
    def synthesize(self, text):
        # Speech-like syllables, four a second.
        samples = array.array("h", (int(9000 * max(0, math.sin(i / 16000 * 2 * math.pi * 4)) * math.sin(i / 16000 * 2 * math.pi * 220)) for i in range(24000)))
        return pcm_wav(samples.tobytes(), 16000)


# How far the voice meter is open, which follows the mouth.
MOUTH = "() => +document.querySelector('#hud-level').style.transform.slice(7, -1)"
FACE = """() => { const c = document.createElement('canvas'); c.width = c.height = 640; const x = c.getContext('2d');
  window.testFace = setInterval(() => { x.fillStyle = '#d02020'; x.fillRect(0, 0, 640, 640); x.fillStyle = '#fff'; x.fillRect(270, 420, 100, 40); }, 40);
  stageLink.setFace(c); }"""
# The colour in the middle of the stage. The canvas is only readable in a frame that was just drawn.
MIDDLE = """() => new Promise(done => { const x = document.createElement('canvas').getContext('2d'), s = document.querySelector('#hologram');
  const look = () => { x.clearRect(0, 0, 1, 1); x.drawImage(s, s.width / 2, s.height / 2, 1, 1, 0, 0, 1, 1);
    const colour = [...x.getImageData(0, 0, 1, 1).data]; colour[3] ? done(colour) : requestAnimationFrame(look); };
  requestAnimationFrame(look); })"""

conversation = Conversation(LocalConfig(Path.cwd(), preview_provider="whisper"), brain=Brain(), voice=Voice())
server = LocalServer(conversation, port=0)
threading.Thread(target=server.serve_forever, daemon=True).start()
shots = os.environ.get("ANTITYPE_STAGE_SHOTS")
try:
    with sync_playwright() as p:
        launch = lambda: p.chromium.launch(executable_path=os.environ.get("ANTITYPE_CHROMIUM"), headless=True, args=[
            "--no-sandbox", "--enable-unsafe-swiftshader", "--mute-audio", "--autoplay-policy=no-user-gesture-required"])
        chrome, obs = launch(), launch()
        page = chrome.new_page(viewport={"width": 1100, "height": 760})
        stage = obs.new_page(viewport={"width": 960, "height": 1080})
        errors, remote = [], []
        for each in (page, stage):
            each.on("pageerror", lambda e: errors.append(str(e)))
            each.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 and not r.url.endswith(("/favicon.ico", "/api/personal")) else None)
            each.on("request", lambda r: None if r.url.startswith((server.origin, "data:", "blob:")) else remote.append(r.url))
        state = lambda name, timeout=8000: stage.locator(f"#hud[data-state={name}]").wait_for(timeout=timeout)
        shot = lambda name: stage.screenshot(path=str(Path(shots) / f"{name}.png")) if shots else None

        stage.goto(server.origin + "/stage")
        state("idle")
        assert stage.evaluate("document.body.classList.contains('composited')"), "WebGL is needed for this test"
        page.goto(server.origin)
        page.locator("#message").fill("How is it going?")
        page.locator("#send").click()
        state("thinking")
        shot("thinking")
        state("speaking")
        shot("speaking")
        openings = []
        for _ in range(20):
            openings.append(stage.evaluate(MOUTH))
            time.sleep(0.05)
        assert max(openings) > 0.4 and min(openings) < 0.1, openings
        page.locator("#stop").click()
        state("interrupted", 1500)
        shot("interrupted")
        state("idle")
        assert stage.evaluate(MOUTH) == 0

        # A lifelike face replaces the robot, and gives way to it again.
        page.evaluate(FACE)
        stage.wait_for_timeout(1500)
        red = stage.evaluate(MIDDLE)
        assert red[0] > 150 and red[1] < 90 and red[3] == 255, red
        page.evaluate("clearInterval(testFace); stageLink.setFace(null)")
        stage.wait_for_timeout(800)
        robot = stage.evaluate(MIDDLE)
        assert robot[0] < 150, robot

        # The stage recovers by itself when the dashboard closes or its connection drops.
        page.locator("#message").fill("Again")
        page.locator("#send").click()
        state("speaking")
        page.close()
        state("idle")
        assert not errors and not remote, (errors, remote)
        chrome.close()
        obs.close()
finally:
    server.shutdown()
    server.server_close()
print("Stage browser test passed.")
