"""Mocked startup warmup tests: no actual model load or external services."""
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import Mock, patch

from antitype_local.audio import pcm_wav
from antitype_local.brain import OllamaBrain
from antitype_local.config import LocalConfig
from antitype_local.runtime import BusyError, Conversation


def cfg(**kwargs):
    return LocalConfig(Path.cwd(), **kwargs)


def conversation(**kwargs):
    brain, stt, voice = Mock(), Mock(), Mock()
    brain.preload.return_value = 15
    brain.reply.return_value = "Final answer"
    stt.transcribe.return_value = "Preview"
    return Conversation(cfg(**kwargs), brain=brain, stt=stt, voice=voice)


class OllamaPreloadTests(unittest.TestCase):
    def test_empty_chat_is_local_verified_and_preserves_context(self):
        brain = OllamaBrain(cfg(context_tokens=1024, keep_alive=42))
        brain._request = Mock(side_effect=[
            {"models":[{"name":"qwen3:4b-instruct", "size":123} ]},
            {"model_info":{}},
            {"done":True, "load_duration":3_456_000_000},
        ])
        self.assertEqual(brain.preload(), 3456)
        routes = [call.args[0] for call in brain._request.call_args_list]
        self.assertEqual(routes, ["/api/tags", "/api/show", "/api/chat"])
        self.assertEqual(brain._request.call_args.args[1], {"model":"qwen3:4b-instruct", "messages":[],
            "stream":False, "keep_alive":42, "options":{"num_ctx":1024}})

    def test_cloud_metadata_prevents_loading(self):
        brain = OllamaBrain(cfg())
        brain._request = Mock(side_effect=[{"models":[{"name":"qwen3:4b-instruct", "size":123}]}, {"remote_model":"remote"}])
        with self.assertRaisesRegex(RuntimeError, "cloud"):
            brain.preload()
        self.assertEqual(brain._request.call_count, 2)

    def test_unsupported_or_unconfirmed_load(self):
        for options in ({"voice_provider":"qwen", "release_after_turn":True}, {"keep_alive":0}):
            brain = OllamaBrain(cfg(**options))
            brain._request = Mock()
            with self.assertRaises(ValueError):
                brain.preload()
            brain._request.assert_not_called()
        brain = OllamaBrain(cfg())
        brain.ensure_local_model = Mock()
        brain._request = Mock(return_value={"done":False})
        with self.assertRaisesRegex(RuntimeError, "confirm"):
            brain.preload()


class StartupPreloadTests(unittest.TestCase):
    def test_opt_in_once_and_never_when_the_voice_needs_the_gpu(self):
        for options, expected in (({}, "disabled"), ({"preload_brain":True, "voice_provider":"qwen", "release_after_turn":True}, "skipped"),
                ({"preload_brain":True, "keep_alive":0}, "skipped")):
            convo = conversation(**options)
            self.assertFalse(convo.start_preload())
            self.assertEqual(convo.preload_status()["state"], expected)
            convo.brain.preload.assert_not_called()
        convo = conversation(preload_brain=True, voice_provider="kokoro")
        self.assertTrue(convo.start_preload())
        self.assertTrue(convo._preload_finished.wait(1))
        self.assertEqual(convo.preload_status()["state"], "ready")
        self.assertEqual(convo.preload_status()["load_ms"], 15)
        self.assertFalse(convo.start_preload())
        self.assertEqual(convo.history, [])
        convo.brain.preload.assert_called_once_with()
        convo.brain.reply.assert_not_called()

    def test_cpu_preview_and_transcription_can_run_but_final_brain_waits(self):
        convo = conversation(preload_brain=True)
        loading = threading.Event()
        release = threading.Event()
        output = []

        def load():
            loading.set()
            release.wait(5)
            return 10

        convo.brain.preload.side_effect = load
        self.assertTrue(convo.start_preload())
        self.assertTrue(loading.wait(1))
        self.assertEqual(convo.preload_status()["state"], "loading")
        self.assertFalse(convo.start_preload())
        wav = pcm_wav(b"\x00\x01"*16000,16000)
        self.assertEqual(convo.preview(wav), "Preview")
        # A final audio turn transcribes first, then waits on the running preload.
        worker = threading.Thread(target=lambda: output.append(convo.turn(audio=wav, speak=False)), daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 2
            while convo.progress()["phase"] != "loading_model" and time.monotonic() < deadline:
                time.sleep(.005)
            self.assertEqual(convo.progress()["phase"], "loading_model")
            self.assertEqual(convo.stt.transcribe.call_count, 2)
            convo.brain.reply.assert_not_called()
            self.assertEqual(convo.history, [])
            with self.assertRaises(BusyError):
                convo.turn(text="Second request")
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(output[0]["reply"], "Final answer")
        self.assertGreaterEqual(output[0]["timing"]["brain_ms"], output[0]["timing"]["preload_wait_ms"])
        self.assertEqual(convo.preload_status()["state"], "ready")
        self.assertEqual(convo.progress(), {"phase":"idle", "elapsed_ms":0})
        convo.brain.reply.assert_called_once()

    def test_preload_failure_does_not_block_normal_turn(self):
        convo = conversation(preload_brain=True)
        convo.brain.preload.side_effect = RuntimeError("Model not available yet.")
        self.assertTrue(convo.start_preload())
        self.assertTrue(convo._preload_finished.wait(1))
        self.assertEqual(convo.preload_status()["state"], "failed")
        self.assertEqual(convo.preload_status()["reason"], "Model not available yet.")
        self.assertEqual(convo.turn(text="Hello", speak=False)["reply"], "Final answer")
        convo.brain.reply.assert_called_once()

    def test_wait_timeout_is_safe_busy_rejection_without_generation(self):
        convo = conversation(preload_brain=True)
        release = threading.Event()
        convo.brain.preload.side_effect=lambda:release.wait(3)
        self.assertTrue(convo.start_preload())
        try:
            with patch("antitype_local.runtime.PRELOAD_WAIT_SECONDS", .01), self.assertRaises(BusyError):
                convo.turn(text="Hello", speak=False)
            convo.brain.reply.assert_not_called()
            self.assertEqual(convo.history, [])
            self.assertEqual(convo.progress()["phase"], "idle")
        finally:
            release.set()
            convo._preload_finished.wait(2)


if __name__ == "__main__":
    unittest.main()
