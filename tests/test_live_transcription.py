"""Regression tests for the stateless, authenticated live transcript preview."""
from __future__ import annotations

import base64
from http.client import HTTPConnection
import json
import struct
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from antitype_local.audio import pcm_wav
from antitype_local.config import LocalConfig
from antitype_local.runtime import BusyError, Conversation
from antitype_local.server import LocalServer


def make_wav(seconds: int = 1, rate: int = 16000, *, silent: bool = False) -> bytes:
    return pcm_wav((b"\x00\x00" if silent else b"\x00\x01") * (seconds * rate), rate)


def malformed_chunk_wav() -> bytes:
    wav = bytearray(make_wav())
    # A fmt chunk whose claimed length exceeds the enclosing RIFF boundary.
    struct.pack_into("<I", wav, 16, 0xFFFFFFFF)
    return bytes(wav)


def recording(wav: bytes | None = None) -> dict:
    return {"recording": base64.b64encode(make_wav() if wav is None else wav).decode("ascii")}


def make_conversation() -> tuple[Conversation, Mock, Mock, Mock]:
    cfg = LocalConfig(Path.cwd(), max_recording_seconds=3, max_input_chars=100)
    brain, stt, voice = Mock(), Mock(), Mock()
    brain.reply.return_value = "Final reply"
    stt.transcribe.return_value = "Provisional transcript"
    voice.synthesize.return_value = make_wav()
    return Conversation(cfg, brain=brain, stt=stt, voice=voice), brain, stt, voice


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.conversation, self.brain, self.stt, self.voice = make_conversation()

    def test_preview_has_no_history_or_assistant_side_effects(self):
        self.conversation.history.append({"role": "assistant", "content": "Earlier turn"})
        previous = list(self.conversation.history)

        def transcribe(audio):
            self.assertEqual(audio, make_wav())
            self.assertEqual(self.conversation.progress()["phase"], "transcribing")
            return "  " + "x" * 150 + "  "

        self.stt.transcribe.side_effect = transcribe
        self.assertEqual(self.conversation.preview(make_wav()), "x" * 100)
        self.assertEqual(self.conversation.history, previous)
        self.brain.reply.assert_not_called()
        self.voice.synthesize.assert_not_called()
        self.assertEqual(self.conversation.progress(), {"phase": "idle", "elapsed_ms": 0})

    def test_silence_and_blank_hypotheses_are_successful_empty_previews(self):
        self.assertEqual(self.conversation.preview(make_wav(silent=True)), "")
        self.stt.transcribe.assert_not_called()
        for value in ("  \t ", ValueError("No audible speech detected."), ValueError("No speech detected. Try again.")):
            conversation, _, stt, _ = make_conversation()
            if isinstance(value, ValueError):
                stt.transcribe.side_effect = value
            else:
                stt.transcribe.return_value = value
            with self.subTest(value=value):
                self.assertEqual(conversation.preview(make_wav()), "")
                self.assertEqual(conversation.progress()["phase"], "idle")

    def test_invalid_recordings_and_unexpected_errors_are_not_silenced(self):
        for wav in (b"", b"invalid", make_wav()[:-1], make_wav(1, 24000), make_wav(4), pcm_wav(b"\x00\x01" * 100, 16000), malformed_chunk_wav()):
            with self.subTest(size=len(wav)), self.assertRaises(ValueError):
                self.conversation.preview(wav)
        self.stt.transcribe.assert_not_called()
        self.stt.transcribe.side_effect = ValueError("Unexpected decoder error")
        with self.assertRaisesRegex(ValueError, "Unexpected decoder error"):
            self.conversation.preview(make_wav())
        self.assertEqual(self.conversation.progress()["phase"], "idle")
        self.assertTrue(self.conversation.lock.acquire(blocking=False))
        self.conversation.lock.release()

    def test_rate_limit_does_not_delay_the_authoritative_final_turn(self):
        with patch("antitype_local.runtime.time.monotonic", return_value=10.0):
            self.assertEqual(self.conversation.preview(make_wav()), "Provisional transcript")
            with self.assertRaises(BusyError):
                self.conversation.preview(make_wav())
            self.stt.transcribe.return_value = "Final recognized transcript"
            final = self.conversation.turn(audio=make_wav(), speak=False)
        self.assertEqual(final["transcript"], "Final recognized transcript")
        self.assertEqual(final["reply"], "Final reply")
        self.assertEqual(self.conversation.history, [
            {"role": "user", "content": "Final recognized transcript"},
            {"role": "assistant", "content": "Final reply"},
        ])
        self.brain.reply.assert_called_once()
        self.voice.synthesize.assert_not_called()
        self.assertEqual(self.stt.transcribe.call_count, 2)


class PreviewHttpTests(unittest.TestCase):
    def setUp(self):
        self.conversation, self.brain, self.stt, self.voice = make_conversation()
        self.server = LocalServer(self.conversation, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, path, body=None, *, raw=None, headers=None):
        outgoing = {"Origin": self.server.origin,
                    "X-Local-Token": self.server.token,
                    "Content-Type": "application/json"}
        if headers:
            outgoing.update(headers)
        data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
        req = Request(self.server.origin + path, data=data, headers=outgoing)
        try:
            with self.opener.open(req, timeout=6) as response:
                return response.status, json.loads(response.read())
        except HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_authenticated_preview_and_final_turn(self):
        code, result = self.request("/api/partial", recording())
        self.assertEqual((code, result), (200, {"transcript": "Provisional transcript", "provisional": True}))
        self.assertFalse(self.conversation.history)
        self.brain.reply.assert_not_called()
        self.voice.synthesize.assert_not_called()
        self.stt.transcribe.return_value = "Final transcript"
        code, result = self.request("/api/turn", {**recording(), "speak": False})
        self.assertEqual(code, 200)
        self.assertEqual(result["transcript"], "Final transcript")
        self.assertEqual(result["reply"], "Final reply")
        self.assertNotIn("Provisional transcript", str(self.conversation.history))

    def test_auth_and_exact_json_schema(self):
        for headers in ({"Origin": "https://example.invalid"}, {"X-Local-Token": "wrong"}, {"X-Local-Token": "é"}, {"Host": "example.invalid"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("/api/partial", recording(), headers=headers)[0], 403)
        for body in ({}, {"recording": None}, {"recording": 123}, {"recording": ""}, {"recording": "%%%"}, {**recording(), "speak": False}, {"recording": "YWJj"}, recording(make_wav(4)), recording(make_wav(1, 24000)), recording(malformed_chunk_wav())):
            with self.subTest(body_type=type(body.get("recording"))):
                self.assertEqual(self.request("/api/partial", body)[0], 400)
        self.assertEqual(self.request("/api/partial", raw=b'{"recording":"a","recording":"b"}')[0], 400)
        self.assertEqual(self.request("/api/partial", raw=b'{"recording":'+b'['*2000+b'0'+b']'*2000+b'}')[0], 400)
        self.assertEqual(self.request("/api/partial", recording(), headers={"Content-Type": "text/plain"})[0], 415)
        self.brain.reply.assert_not_called()
        self.stt.transcribe.assert_not_called()

    def test_duplicate_content_type_and_transfer_encoding_rejected(self):
        for extra in (("Content-Type", "application/json"), ("Transfer-Encoding", "")):
            with self.subTest(header=extra):
                conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)
                try:
                    body = json.dumps(recording()).encode("utf-8")
                    conn.putrequest("POST", "/api/partial")
                    conn.putheader("Origin", self.server.origin)
                    conn.putheader("X-Local-Token", self.server.token)
                    conn.putheader("Content-Type", "application/json")
                    conn.putheader("Content-Length", str(len(body)))
                    conn.putheader(*extra)
                    conn.endheaders(body)
                    response = conn.getresponse()
                    self.assertEqual(response.status, 415)
                    response.read()
                finally:
                    conn.close()
        self.stt.transcribe.assert_not_called()

    def test_preview_exclusively_holds_inference_lock_until_finished(self):
        started, release = threading.Event(), threading.Event()
        results = []

        def transcribe(_):
            started.set()
            release.wait(4)
            return "Provisional transcript"

        self.stt.transcribe.side_effect = transcribe
        worker = threading.Thread(target=lambda: results.append(self.request("/api/partial", recording())), daemon=True)
        worker.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertEqual(self.request("/api/partial", recording())[0], 409)
            self.assertEqual(self.request("/api/turn", {"message": "No overlap", "speak": False})[0], 409)
            self.assertEqual(self.request("/api/reset", {})[0], 409)
            self.assertEqual(self.conversation.progress()["phase"], "transcribing")
        finally:
            release.set()
            worker.join(6)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results[0][0], 200)
        self.assertEqual(self.conversation.progress()["phase"], "idle")
        self.brain.reply.assert_not_called()
        self.voice.synthesize.assert_not_called()
        self.assertEqual(self.stt.transcribe.call_count, 1)


if __name__ == "__main__":
    unittest.main()
