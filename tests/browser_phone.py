"""Optional real-browser test of Global Connect: pair, call, talk, interrupt, hang up, and authorize enrollment.

Needs openssl, Playwright and its Chromium, or set ANTITYPE_CHROMIUM. A small
HTTPS proxy stands in for Tailscale Serve, and the models are stand-ins too.
Run with ANTITYPE_CONNECT_DESKTOP=1 for desktop geometry; default is a generic touch viewport.
Both use Chromium and are not tests of real mobile hardware.
Run: python tests/browser_phone.py
"""
import array
import math
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antitype_local.audio import pcm_wav
from antitype_local.config import LocalConfig
from antitype_local.phone import Access, Pairing, PhoneServer
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer
from playwright.sync_api import sync_playwright

NAME, OWNER = "my-pc.tail1234.ts.net", "owner@example.com"


def tone(seconds, level, rate=48000):
    # Syllable-like loudness changes, so noise suppression treats it as speech.
    return array.array("h", (int(level * 32767 * (0.6 + 0.4 * math.sin(i / rate * 2 * math.pi * 4)) *
        sum(math.sin(i / rate * 2 * math.pi * f) for f in (140, 280, 420, 900, 1300)) / 5) for i in range(int(seconds * rate))))


class Models:
    turns = 0

    def stream(self, messages, cancel):
        for i in range(12):
            if cancel.is_set():
                return
            time.sleep(0.15)
            yield f"This is sentence number {i + 1}. "

    def transcribe(self, audio):
        self.turns += 1
        return f"Utterance {self.turns}"

    def synthesize(self, text):
        time.sleep(0.1)
        return pcm_wav(tone(1.2, 0.3, 16000).tobytes(), 16000)


def pump(source, target):
    try:
        while data := source.recv(65536):
            target.sendall(data)
    except OSError:
        pass
    for end in (source, target):
        try:
            end.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def stand_in_for_tailscale(listener, tls, port):
    """Add the login header to each request; the app answers one request per connection."""
    def handle(raw):
        try:
            browser = tls.wrap_socket(raw, server_side=True)
            head = browser.recv(65536)
            if not head:
                return
            line, rest = head.split(b"\r\n", 1)
            app = socket.create_connection(("127.0.0.1", port))
            app.sendall(line + f"\r\nTailscale-User-Login: {OWNER}\r\n".encode() + rest)
        except OSError:
            return
        threading.Thread(target=pump, args=(browser, app), daemon=True).start()
        pump(app, browser)

    while True:
        try:
            raw, _ = listener.accept()
        except OSError:
            return
        threading.Thread(target=handle, args=(raw,), daemon=True).start()


with tempfile.TemporaryDirectory() as folder, sync_playwright() as p:
    root = Path(folder)
    os.environ["LOCALAPPDATA"] = str(root/"private")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", f"/CN={NAME}",
                    "-keyout", str(root/"key.pem"), "-out", str(root/"cert.pem")], check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(root/"cert.pem", root/"key.pem")
    listener = socket.create_server(("127.0.0.1", 0))
    host = f"{NAME}:{listener.getsockname()[1]}"

    models = Models()
    conversation = Conversation(LocalConfig(root), brain=models, stt=models, voice=models)
    conversation.preview = lambda *args, **kwargs: "caption"
    main = LocalServer(conversation, port=0)
    pairing = Pairing(root/"data"/"phone-paired.json")
    server = PhoneServer(main, Access(host, OWNER, None), pairing, 0)
    threading.Thread(target=main.serve_forever, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=stand_in_for_tailscale, args=(listener, tls, server.server_port), daemon=True).start()

    # Speak, pause while the reply plays, then talk over the reply.
    (root/"microphone.wav").write_bytes(pcm_wav((tone(2, 0) + tone(1.5, 0.6) + tone(4, 0) + tone(1.5, 0.6) + tone(60, 0)).tobytes(), 48000))
    browser = p.chromium.launch(executable_path=os.environ.get("ANTITYPE_CHROMIUM"), headless=True, args=[
        "--no-sandbox", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--no-proxy-server",
        f"--use-file-for-fake-audio-capture={root/'microphone.wav'}%noloop", "--enable-unsafe-swiftshader", "--mute-audio",
        f"--host-resolver-rules=MAP {NAME} 127.0.0.1"])
    device = {"viewport": {"width": 1280, "height": 800}} if os.environ.get("ANTITYPE_CONNECT_DESKTOP") == "1" else {
        "viewport": {"width": 393, "height": 659}, "device_scale_factor": 3, "is_mobile": True, "has_touch": True}
    context = browser.new_context(**device, ignore_https_errors=True, permissions=["microphone", "camera"])
    page = context.new_page()
    errors, remote = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: None if r.url.startswith((server.origin, "data:", "blob:")) else remote.append(r.url))
    shots = os.environ.get("ANTITYPE_SCREENSHOTS")

    def shoot(name):
        if shots:
            page.wait_for_timeout(300)
            page.screenshot(path=str(Path(shots)/f"{name}.png"))

    page.goto(server.origin)
    page.get_by_role("heading", name="Pair this device").wait_for(timeout=5000)
    page.locator("#code").fill("000000" if pairing.code != "000000" else "111111")
    page.get_by_role("button", name="Pair").click()
    page.get_by_text("That code is not right").wait_for(timeout=5000)
    shoot("pair")
    page.locator("#code").fill(pairing.code)
    page.get_by_role("button", name="Pair").click()

    assert page.title() == "Global Connect"
    call = page.locator("#call")
    page.locator("#call", has_text="Call").wait_for(timeout=5000)
    shoot("ready")
    assert page.evaluate("isSecureContext && document.documentElement.scrollWidth <= innerWidth && document.documentElement.scrollHeight <= innerHeight")
    call.click()
    page.get_by_text("End call").wait_for(timeout=5000)
    page.get_by_text("Microphone active — speak now").wait_for(timeout=5000)
    assert page.locator("#mic-check").is_visible()
    page.get_by_text("Utterance 1").wait_for(timeout=10000)
    assert page.locator(".message.user").first.inner_text() == "Utterance 1"
    page.locator("#state", has_text="Speaking").wait_for(timeout=5000)
    shoot("call")
    page.locator(".message.interrupted").wait_for(timeout=10000)
    page.get_by_text("Utterance 2").wait_for(timeout=10000)
    page.locator("#state", has_text="Speaking").wait_for(timeout=10000)

    # Leaving the page mid-reply hangs up and stops the reply on the PC.
    page.evaluate("Object.defineProperty(document,'hidden',{value:true,configurable:true});document.dispatchEvent(new Event('visibilitychange'))")
    page.locator("#call", has_text="Call").wait_for(timeout=5000)
    assert not page.locator("#hands-free").is_checked() and page.locator("#stop").is_disabled()
    assert not page.locator("#mic-check").is_visible()
    page.evaluate("Object.defineProperty(document,'hidden',{value:false,configurable:true});document.dispatchEvent(new Event('visibilitychange'))")
    page.get_by_text("went to the background").wait_for(timeout=5000)
    shoot("ended")

    page.locator("summary").click()
    page.locator("#message").fill("Typed remotely")
    page.locator("#send").click()
    page.locator("#state", has_text="Speaking").wait_for(timeout=10000)
    shoot("typed")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth && document.querySelector('#send').getBoundingClientRect().bottom <= innerHeight")

    # Paired devices can inspect health without getting a settings grant.
    page.locator("#diagnostics-open").click()
    page.locator("#diagnostics-status", has_text="Host telemetry received").wait_for(timeout=10000)
    assert page.locator("#diagnostics-recognition").inner_text() == "Whisper Small"
    page.locator("#diagnostics-close").click()

    # Antitype restarting on the PC gives a new token; the page picks it up by itself.
    server.token = "restarted"
    with page.expect_navigation(timeout=5000):
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    assert page.locator('meta[name="local-token"]').get_attribute("content") == "restarted"
    # Clone setup is visible after pairing, but capture requires host approval.
    host_page = context.new_page()
    host_page.goto(main.origin)
    host_page.locator("#clone-setup-open").click()
    host_page.locator("#clone-remote-grant").click()
    host_page.locator("#clone-remote-code").wait_for(state="visible")
    training_code = host_page.locator("#clone-remote-code").inner_text()
    host_page.close()
    page.bring_to_front()
    page.locator("#clone-setup-open").click()
    page.locator("#clone-remote-device").wait_for(state="visible")
    assert not page.locator("#clone-grid").is_visible()
    page.locator("#clone-training-code").fill(training_code)
    page.locator("#clone-remote-unlock").click()
    page.locator("#clone-grid").wait_for(state="visible")
    page.locator("#clone-open-camera").click()
    page.wait_for_function("!document.getElementById('clone-take-photo').disabled")
    page.locator("#clone-take-photo").click()
    page.locator("#clone-photo-preview").wait_for(state="visible")
    page.locator("#clone-photo-consent").check()
    page.locator("#clone-save-photo").click()
    page.locator("#clone-photo-saved", has_text="Saved on PC").wait_for()
    assert (root/"private"/"Antitype"/"face.jpg").read_bytes().startswith(b"\xff\xd8")
    page.locator("#clone-remote-end").click()
    page.locator("#clone-grid").wait_for(state="hidden")
    page.locator("#clone-close").click()
    host_page = context.new_page()
    host_page.goto(main.origin)
    host_page.locator("#settings-open").click()
    host_page.locator("#settings-remote-grant").click()
    host_page.locator("#settings-remote-code").wait_for(state="visible")
    module_code = host_page.locator("#settings-remote-code").inner_text()
    host_page.close()
    page.bring_to_front()
    page.locator("#settings-open").click()
    page.locator("#settings-remote-device").wait_for(state="visible")
    assert not page.locator("#settings-content").is_visible()
    page.locator("#settings-device-code").fill(module_code)
    page.locator("#settings-remote-unlock").click()
    page.locator("#settings-content").wait_for(state="visible")
    page.wait_for_function("!document.getElementById('setting-end_silence_ms').disabled")
    page.locator("#setting-end_silence_ms").fill("900")
    page.locator("#settings-save").click()
    page.get_by_text("Restart needed").wait_for()
    assert conversation.cfg.end_silence_ms != 900
    assert not page.locator("#settings-view-photo").is_visible()
    assert not page.locator("#settings-personal").is_visible()
    page.locator("#settings-remote-end").click()
    page.locator("#settings-content").wait_for(state="hidden")
    assert not errors and not remote, (errors, remote)
    browser.close()
    listener.close()
    server.shutdown()
    server.server_close()
    main.shutdown()
    main.server_close()
print("Global Connect browser test passed.")
