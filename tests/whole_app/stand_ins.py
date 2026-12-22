"""Stand-ins for the large models, and the sounds the tests speak and listen for.

Speech is replaced by chords. Each phrase the "user" can say has its own chord,
so the stand-in recognizer can only return the right words if the browser
recorded, resampled and sent the right sound. Each sentence of a reply gets its
own pitch, so a test can tell which sentences were really played, and in order.
"""
from __future__ import annotations

import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import math
import re
import threading
import time
import wave

MICROPHONE_RATE = 48000
PHRASES = {
    "What is the weather": (300, 620, 1270),
    "Tell me a story": (410, 850, 1730),
}
SENTENCE_SECONDS = 1.5


def reply_of(sentences: int) -> list[str]:
    # Long enough that each one is spoken on its own.
    return [f"This is sentence number {n} of the stand-in reply. " for n in range(1, sentences + 1)]


def sentence_pitch(number: int) -> int:
    return 400 + 60 * number


def _wav(samples: array.array, rate: int) -> bytes:
    buffer = BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(samples.tobytes())
    return buffer.getvalue()


def silence(seconds: float) -> array.array:
    return array.array("h", bytes(2 * int(seconds * MICROPHONE_RATE)))


def say(phrase: str, seconds: float = 1.5) -> array.array:
    """A phrase as microphone sound, with syllable-like loudness changes.

    Without those, the browser's noise suppression removes it as a hum.
    """
    chord = PHRASES[phrase]
    return array.array("h", (
        int(0.6 * 32767 * (0.6 + 0.4 * math.sin(2 * math.pi * 4 * i / MICROPHONE_RATE))
            * sum(math.sin(2 * math.pi * f * i / MICROPHONE_RATE) for f in chord) / len(chord))
        for i in range(int(seconds * MICROPHONE_RATE))))


def microphone(*parts: array.array) -> bytes:
    samples = array.array("h")
    for part in parts:
        samples.extend(part)
    return _wav(samples, MICROPHONE_RATE)


class WhisperModel:
    """Replaces faster_whisper.WhisperModel: recognizes PHRASES by their chords."""

    def __init__(self, path, **options):
        if options.get("local_files_only") is not True:
            raise AssertionError("Whisper must only be loaded from local files.")

    def transcribe(self, audio, **options):
        import numpy as np
        from types import SimpleNamespace
        size = 1600  # 0.1 s at 16 kHz
        frequencies = np.fft.rfftfreq(size, 1 / 16000)
        heard = []
        for start in range(0, len(audio) - size + 1, size):
            frame = audio[start:start + size]
            if np.sqrt(np.mean(frame ** 2)) < 0.02:
                heard.append(None)
                continue
            spectrum = np.abs(np.fft.rfft(frame * np.hanning(size)))
            heard.append(max(PHRASES, key=lambda phrase: sum(
                spectrum[np.abs(frequencies - f) <= 15].max() for f in PHRASES[phrase])))
        # A phrase counts once it has lasted 0.3 s; blips at its edges do not.
        found = []
        for i in range(len(heard) - 2):
            if heard[i] and heard[i] == heard[i + 1] == heard[i + 2] and (not found or found[-1] != heard[i]):
                found.append(heard[i])
        return iter([SimpleNamespace(text=" " + phrase) for phrase in found]), None


def synthesize(self, text: str) -> bytes:
    """Replaces SystemVoice.synthesize: the sentence's number becomes its pitch."""
    pitch = sentence_pitch(int(re.search(r"\d+", text).group()))
    rate = 16000
    return _wav(array.array("h", (int(9000 * math.sin(2 * math.pi * pitch * i / rate))
                                  for i in range(int(SENTENCE_SECONDS * rate)))), rate)


class Ollama(ThreadingHTTPServer):
    """Replaces the Ollama server, over HTTP, so the app's own client is tested."""
    daemon_threads = True

    def __init__(self, model: str, port: int = 0):
        self.model = model
        self.reply = reply_of(2)
        self.delay = 0.0  # seconds of thinking before the reply
        self.pause = 0.1  # seconds between its sentences
        self.prompts: list[list[dict]] = []
        self.finished = 0
        self.cut_off = threading.Event()
        super().__init__(("127.0.0.1", port), _OllamaHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def questions(self) -> list[str]:
        return [prompt[-1]["content"] for prompt in self.prompts]

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


class _OllamaHandler(BaseHTTPRequestHandler):
    server: Ollama

    def log_message(self, *args):
        pass

    def _json(self, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/tags":
            self._json({"models": [{"name": self.server.model, "size": 1}]})
        elif self.path == "/api/ps":
            self._json({"models": [{"name": self.server.model, "size_vram": 3 * 1024 ** 3}]})
        else:
            self.send_error(404)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show":
            self._json({"model_info": {}})
            return
        if self.path != "/api/chat" or not payload["stream"]:
            self.send_error(404)
            return
        messages = payload["messages"]
        messages[-1]["content"] = messages[-1]["content"].removesuffix("\n/no_think")
        self.server.prompts.append(messages)
        reply, delay, pause = self.server.reply, self.server.delay, self.server.pause
        try:
            self.send_response(200)
            self.end_headers()
            self._line({"message": {"content": "", "thinking": "Secret reasoning."}})
            time.sleep(delay)
            for text in reply:
                self._line({"message": {"content": text}})
                time.sleep(pause)
            self._line({"message": {"content": ""}, "done": True, "done_reason": "stop"})
            self.server.finished += 1
        except OSError:
            self.server.cut_off.set()

    def _line(self, part: dict) -> None:
        self.wfile.write(json.dumps(part).encode() + b"\n")
        self.wfile.flush()
