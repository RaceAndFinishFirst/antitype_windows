"""Runs the real app and a real browser for one test, and checks both stayed on this computer."""
from __future__ import annotations

import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest

from playwright.sync_api import expect, sync_playwright

from stand_ins import Ollama

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MODEL = tomllib.loads((ROOT / "antitype-local.toml").read_text(encoding="utf-8"))["brain"]["model"]

# Records what the page sends to the speakers: when, how loud, and at what pitch.
LISTEN = """(() => {
  const connect = AudioNode.prototype.connect, taps = new Map();
  window.heard = [];
  AudioNode.prototype.connect = function (target, ...rest) {
    const context = this.context;
    if (target instanceof AudioDestinationNode && !(context instanceof OfflineAudioContext)) {
      if (!taps.has(context)) {
        const tap = context.createAnalyser();
        tap.fftSize = 4096; tap.smoothingTimeConstant = 0;
        taps.set(context, tap);
        const wave = new Float32Array(tap.fftSize), spectrum = new Float32Array(tap.frequencyBinCount);
        setInterval(() => {
          tap.getFloatTimeDomainData(wave);
          const level = Math.sqrt(wave.reduce((sum, x) => sum + x * x, 0) / wave.length);
          if (level < 0.01) return;
          tap.getFloatFrequencyData(spectrum);
          const peak = spectrum.reduce((best, x, i) => x > spectrum[best] ? i : best, 0);
          window.heard.push({ at: performance.now(), level, hz: peak * context.sampleRate / tap.fftSize });
        }, 25);
      }
      connect.call(this, taps.get(context));
    }
    return connect.call(this, target, ...rest);
  };
})();"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_until(condition, what: str, seconds: float = 15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := condition():
            return value
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {what}.")


class App:
    """python -m antitype_local serve, in its own process and an empty project folder."""

    def __init__(self, folder: Path, ollama_port: int, *, voice: str, whisper: Path | None = None):
        self.network_log = folder / "network.txt"
        text = (ROOT / "antitype-local.toml").read_text(encoding="utf-8")
        text = self._set(text, "endpoint", f'"http://127.0.0.1:{ollama_port}"')
        text = self._set(text, "port", str(free_port()))
        flags = ["--real-speech"] if whisper else []
        if not whisper:
            whisper = folder / "whisper"
            whisper.mkdir()
            (whisper / "model.bin").touch()
        text = self._set(text, "whisper_path", f"'{whisper}'")
        config = folder / "antitype-local.toml"
        config.write_text(text, encoding="utf-8")
        # A proxy on this computer would hide where a request was really going.
        environment = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        # Without this, test conversations would be saved in this user's real Antitype memory.
        environment["LOCALAPPDATA"] = str(folder / "local")
        # -X utf8: the app prints and logs the same way whatever the console's code page.
        self.process = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(HERE / "run_app.py"), str(self.network_log), *flags, "--",
             "--config", str(config), "serve", "--voice", voice, "--no-browser"],
            cwd=folder, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        self.output: list[str] = []
        self._reader = threading.Thread(target=lambda: self.output.extend(self.process.stdout), daemon=True)
        self._reader.start()
        try:
            self.origin = wait_until(self._address, "the app to start", 30)
        except AssertionError:
            self.stop()
            raise AssertionError("The app did not start:\n" + "".join(self.output)) from None

    @staticmethod
    def _set(text: str, key: str, value: str) -> str:
        text, count = re.subn(rf"(?m)^{key} = .*$", lambda _: f"{key} = {value}", text)
        assert count == 1, f"Expected one {key} in antitype-local.toml, found {count}."
        return text

    def _address(self) -> str | None:
        if self.process.poll() is not None:
            raise AssertionError("The app stopped.")
        found = re.search(r"Antitype Local: (\S+)", "".join(self.output))
        return found and found.group(1)

    def stop(self) -> None:
        self.process.kill()
        self.process.wait()
        self._reader.join(5)
        self.process.stdout.close()


class WholeAppTest(unittest.TestCase):
    voice = "system"
    whisper: Path | None = None  # set to use real speech recognition and the real Windows voice

    def open_app(self, microphone: bytes | None = None):
        """Start everything. microphone is the WAV that Chrome hears once a microphone is opened."""
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name).resolve()
        self.ollama = Ollama(MODEL)
        self.addCleanup(self.ollama.stop)
        self.app = App(folder, self.ollama.server_port, voice=self.voice, whisper=self.whisper)
        self.addCleanup(self.app.stop)

        arguments = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--mute-audio",
                     "--autoplay-policy=no-user-gesture-required", "--enable-unsafe-swiftshader",
                     "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
        if microphone:
            wav = folder / "microphone.wav"
            wav.write_bytes(microphone)
            arguments.append(f"--use-file-for-fake-audio-capture={wav}%noloop")
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        executable = os.environ.get("ANTITYPE_CHROMIUM")
        browser = playwright.chromium.launch(executable_path=executable, channel=None if executable else "chrome", args=arguments)
        self.addCleanup(browser.close)
        context = browser.new_context(viewport={"width": 1360, "height": 800}, permissions=["microphone"])
        context.add_init_script(LISTEN)
        self.page = context.new_page()
        self.page_errors, self.outside_requests = [], []
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        self.page.on("console", self._note_console)
        context.on("request", lambda request: self._note_request(request.url))
        self.page.on("websocket", lambda socket: self._note_request(socket.url))
        # Runs before the clean-ups above, while the app is still up.
        self.addCleanup(self._check_app_behaved)
        self.page.goto(self.app.origin)
        expect(self.page.locator("#model")).to_have_text(MODEL)
        return self.page

    def _note_console(self, message) -> None:
        # Not errors: the page has no icon, and a busy recognizer answers 409 until the page retries.
        # GitHub's machines are sometimes short of network buffers; reports to the optional stage may fail by design.
        url = message.location["url"]
        harmless = (url.endswith("/favicon.ico") or "status of 409" in message.text
                    or "ERR_NO_BUFFER_SPACE" in message.text and url.endswith("/api/stage/report"))
        if message.type == "error" and not harmless:
            self.page_errors.append(f"{message.text} ({message.location['url']})")

    def _note_request(self, url: str) -> None:
        if not url.startswith((self.app.origin + "/", "data:", "blob:")):
            self.outside_requests.append(url)

    def _check_app_behaved(self) -> None:
        output = "".join(self.app.output)
        self.assertIsNone(self.app.process.poll(), "The app crashed:\n" + output)
        self.assertNotIn("Traceback", output)
        self.assertEqual(self.page_errors, [], "Errors in the page")
        self.assertEqual(self.outside_requests, [], "The page contacted something beyond this computer")
        self.assertEqual(self.app_network_attempts(), [], "The app contacted something beyond this computer")

    def app_network_attempts(self) -> list[str]:
        log = self.app.network_log
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    # What a person does and notices.

    def ask(self, text: str) -> None:
        self.page.locator("#message").fill(text)
        self.page.locator("#send").click()

    def expect_state(self, text: str, seconds: float = 20) -> None:
        expect(self.page.locator("#state")).to_have_text(text, timeout=seconds * 1000)

    def expect_messages(self, role: str, texts: list[str], seconds: float = 20) -> None:
        expect(self.page.locator(f".message.{role}")).to_have_text(texts, timeout=seconds * 1000)

    def sounds(self) -> list[dict]:
        return self.page.evaluate("window.heard")

    def now(self) -> float:
        return self.page.evaluate("performance.now()")
