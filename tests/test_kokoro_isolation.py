"""Windows spawn-safe isolation tests; no native library or model required."""
from pathlib import Path
from multiprocessing import active_children
import os
import tempfile
import time
import unittest

from antitype_local.audio import pcm_wav, read_wav
from antitype_local.config import LocalConfig
from antitype_local.kokoro_isolated import IsolatedKokoroVoice, MAX_RESPONSE_BYTES


def fake_worker(connection, cfg):
    """Top-level picklable test worker; fake the real byte-only protocol."""
    try:
        while True:
            request = connection.recv_bytes()
            if request == b"X":
                return
            text = request[1:].decode("utf-8")
            if text == "die":
                os._exit(9)
            if text == "hang":
                time.sleep(30)
            if text == "error":
                connection.send_bytes(b"Etest engine error")
                continue
            if text == "invalid":
                connection.send_bytes(b"Wnot a WAV")
                continue
            if text == "oversized":
                connection.send_bytes(b"W" + b"0" * MAX_RESPONSE_BYTES)
                continue
            connection.send_bytes(b"W" + pcm_wav(b"\x00\x01" * 12000, 24000))
    except (EOFError, OSError):
        pass
    finally:
        connection.close()


class WorkerIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temproot = tempfile.TemporaryDirectory()
        self.addCleanup(self.temproot.cleanup)
        self.cfg = LocalConfig(Path(self.temproot.name), voice_provider="kokoro")

    def voice(self, **kwargs):
        voice = IsolatedKokoroVoice(self.cfg, worker_target=fake_worker, **kwargs)
        self.addCleanup(voice.release)
        return voice

    def assert_pid_stopped(self, pid):
        self.assertIsNotNone(pid)
        self.assertNotIn(pid, [p.pid for p in active_children()])

    def test_persistent_worker_and_explicit_shutdown(self):
        voice = self.voice(timeout=5)
        self.assertIsNone(voice.worker_pid)
        wav = voice.synthesize("Hello.")
        pid = voice.worker_pid
        self.assertIsNotNone(pid)
        self.assertEqual(read_wav(wav, 120, force_16k=False)[1], 24000)
        voice.synthesize("Another turn.")
        self.assertEqual(voice.worker_pid, pid)
        voice.release()
        self.assertIsNone(voice.worker_pid)
        self.assert_pid_stopped(pid)
        voice.release()  # idempotent
        voice.synthesize("Restart.")
        self.assertIsNotNone(voice.worker_pid)

    def test_worker_death_does_not_terminate_caller_and_recovers(self):
        voice = self.voice(timeout=5)
        voice.synthesize("Hello.")
        pid = voice.worker_pid
        with self.assertRaisesRegex(RuntimeError, "worker exited"):
            voice.synthesize("die")
        self.assertIsNone(voice.worker_pid)
        self.assert_pid_stopped(pid)
        voice.synthesize("Recovery.")
        self.assertIsNotNone(voice.worker_pid)

    def test_worker_error_stops_then_recovers(self):
        voice = self.voice(timeout=5)
        voice.synthesize("Hello.")
        pid = voice.worker_pid
        with self.assertRaisesRegex(RuntimeError, "test engine error"):
            voice.synthesize("error")
        self.assertIsNone(voice.worker_pid)
        self.assert_pid_stopped(pid)
        voice.synthesize("Recovery.")

    def test_timeout_terminates_worker_and_recovers(self):
        voice = self.voice(timeout=0.8)
        voice.synthesize("Hello.")
        pid = voice.worker_pid
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            voice.synthesize("hang")
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNone(voice.worker_pid)
        self.assert_pid_stopped(pid)
        voice.synthesize("Recovery.")

    def test_corrupt_and_oversized_responses_rejected(self):
        voice = self.voice(timeout=5)
        for command in ("invalid", "oversized"):
            voice.synthesize("Hello.")
            pid = voice.worker_pid
            with self.subTest(command=command), self.assertRaises((ValueError, RuntimeError)):
                voice.synthesize(command)
            self.assertIsNone(voice.worker_pid)
            self.assert_pid_stopped(pid)

    def test_bad_input_does_not_spawn(self):
        voice = self.voice()
        with self.assertRaises(ValueError):
            voice.synthesize("   ")
        self.assertIsNone(voice.worker_pid)

    def test_real_worker_missing_assets_returns_safe_error(self):
        voice = IsolatedKokoroVoice(self.cfg, timeout=8)
        self.addCleanup(voice.release)
        with self.assertRaisesRegex(RuntimeError, "assets missing"):
            voice.synthesize("Hello.")
        self.assertIsNone(voice.worker_pid)


if __name__ == "__main__":
    unittest.main()
