"""Sherpa provider integration tests without installing/loading native models."""
import base64
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

from antitype_local.audio import pcm_wav
from antitype_local.config import LocalConfig
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer


class StreamingIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.brain, self.stt, self.preview, self.voice = Mock(), Mock(), Mock(), Mock()
        self.preview.preview_pcm.return_value = "Provisional words"
        self.stt.transcribe.return_value = "Authoritative words"
        self.brain.reply.return_value = "Reply"
        cfg = LocalConfig(Path.cwd(), preview_provider="sherpa")
        self.convo = Conversation(cfg, brain=self.brain, stt=self.stt, voice=self.voice, preview_stt=self.preview)
        self.pcm = b"\x00\x01" * 16000
        self.wav = pcm_wav(self.pcm, 16000)

    def test_stream_preview_requires_pair_then_passes_verified_pcm(self):
        for options in ({}, {"recording_id":"valid"}, {"sequence":1}, {"recording_id":"bad,id", "sequence":1},
                        {"recording_id":"valid", "sequence":True}, {"recording_id":"valid", "sequence":1001}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.convo.preview(self.wav, **options)
        self.preview.preview_pcm.assert_not_called()
        self.assertEqual(self.convo.preview(self.wav, recording_id="valid_id", sequence=1), "Provisional words")
        self.preview.preview_pcm.assert_called_once_with(self.pcm, recording_id="valid_id", sequence=1)
        self.stt.transcribe.assert_not_called()
        self.assertFalse(self.convo.history)
        self.brain.reply.assert_not_called()
        self.voice.synthesize.assert_not_called()

    def test_silent_stream_snapshot_goes_to_provider_and_final_uses_whisper(self):
        pcm = b"\0\0"*16000
        self.preview.preview_pcm.return_value = ""
        self.assertEqual(self.convo.preview(pcm_wav(pcm, 16000), recording_id="silent", sequence=1), "")
        self.preview.preview_pcm.assert_called_once_with(pcm, recording_id="silent", sequence=1)
        self.convo.reset_preview("other_id")
        self.preview.reset.assert_called_once_with("other_id")
        self.preview.reset.reset_mock()
        result = self.convo.turn(audio=self.wav, speak=False)
        self.preview.reset.assert_called_once_with()
        self.stt.transcribe.assert_called_once_with(self.wav)
        self.assertEqual(result["transcript"], "Authoritative words")
        self.assertEqual(self.convo.history[0]["content"], "Authoritative words")
        self.convo.reset()
        self.assertEqual(self.preview.reset.call_count, 2)
        self.assertEqual(self.convo.history, [])

    def test_authenticated_protocol_and_cancel(self):
        server = LocalServer(self.convo, port=0)
        server.telemetry.snapshot = Mock(return_value={"gpu":None, "model":{"state":"unavailable"}})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        opener = build_opener(ProxyHandler({}))

        def request(path, body=None, *, token=None):
            req = Request(server.origin + path,
                data=json.dumps(body).encode() if body is not None else None,
                headers={"Origin":server.origin, "X-Local-Token":server.token if token is None else token,
                         "Content-Type":"application/json"})
            try:
                with opener.open(req, timeout=3) as response:
                    return response.status, json.loads(response.read())
            except HTTPError as exc:
                return exc.code, json.loads(exc.read())

        recording = {"recording":base64.b64encode(self.wav).decode()}
        try:
            self.assertEqual(request("/api/status")[1]["preview_provider"], "sherpa")
            self.assertEqual(request("/api/progress")[1]["preload"]["state"], "disabled")
            for extra in ({}, {"recording_id":"rec"}, {"recording_id":None, "sequence":None},
                          {"recording_id":"rec", "sequence":True}, {"recording_id":"rec", "sequence":1, "speak":True}):
                self.assertEqual(request("/api/partial", {**recording, **extra})[0], 400)
            self.assertEqual(request("/api/partial", {**recording, "recording_id":"rec", "sequence":1}),
                (200, {"transcript":"Provisional words", "provisional":True}))
            self.assertEqual(request("/api/partial/reset", {"recording_id":"rec"}, token="wrong")[0], 403)
            self.assertEqual(request("/api/partial/reset", {})[0], 400)
            self.assertEqual(request("/api/partial/reset", {"recording_id":"rec"}), (200, {"ok":True}))
            self.preview.reset.assert_called_once_with("rec")
            self.preview.preview_pcm.assert_called_once()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    unittest.main()
