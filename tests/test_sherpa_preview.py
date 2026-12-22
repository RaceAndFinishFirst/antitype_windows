"""Offline and GPU-free unit tests of optional streaming speech provider.

The fake decoder verifies the native API contract and sample flow, not ASR
quality or the installation compatibility of the actual native library.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from antitype_local.streaming_stt import (MAX_RETIRED_SESSIONS, SESSION_IDLE_SECONDS,
    SHERPA_FILES, SHERPA_SHA256, SherpaPreview, check_sherpa_assets)


def pcm(value, samples=3200):
    return struct.pack("<h", value) * samples


class FakeSamples(list):
    def astype(self, sample_type):
        assert sample_type is float
        return self

    def __truediv__(self, divisor):
        return FakeSamples(sample / divisor for sample in self)


class FakeNumpy:
    float32 = float

    def frombuffer(self, data, *, dtype, offset):
        assert dtype == "<i2" and offset % 2 == 0
        return FakeSamples(value for (value,) in struct.iter_unpack("<h", data[offset:]))


class FakeStream:
    def __init__(self):
        self.buffers = []
        self.pending = False
        self.decodes = 0

    def accept_waveform(self, rate, samples):
        assert rate == 16000
        self.buffers.append(list(samples))
        self.pending = True


class FakeRecognizer:
    def __init__(self):
        self.streams = []

    def create_stream(self):
        stream = FakeStream()
        self.streams.append(stream)
        return stream

    def is_ready(self, stream):
        return stream.pending

    def decode_stream(self, stream):
        stream.pending = False
        stream.decodes += 1

    def get_result(self, stream):
        return f"  preview {stream.decodes}  "


class AssetTests(unittest.TestCase):
    def test_missing_model_files_detected_without_native_import(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(RuntimeError, "weights missing or empty"):
                check_sherpa_assets(Path(folder))

    def test_exact_names_hashes_and_vocabulary(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            hashes = {}
            for key in SHERPA_SHA256:
                content = f"test {key}".encode()
                (folder / SHERPA_FILES[key]).write_bytes(content)
                hashes[key] = hashlib.sha256(content).hexdigest()
            tokens = folder / SHERPA_FILES["tokens"]
            tokens.write_text("<blk> 0\n" + "".join(f"symbol{i} {i}\n" for i in range(1, 502)), encoding="utf-8")
            with patch.dict(SHERPA_SHA256, hashes, clear=True):
                self.assertEqual(check_sherpa_assets(folder), {key: folder / value for key, value in SHERPA_FILES.items()})
                tokens.write_text("<blk> 0\n", encoding="utf-8")
                with self.assertRaisesRegex(RuntimeError, "vocabulary is invalid"):
                    check_sherpa_assets(folder)
                (folder / SHERPA_FILES["encoder"]).write_bytes(b"corruption")
                with self.assertRaisesRegex(RuntimeError, "SHA256 verification"):
                    check_sherpa_assets(folder)

    def test_asset_resolved_path_cannot_escape_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder).resolve()
            outside = folder.parent / "outside-asset.onnx"
            actual_resolve = Path.resolve

            def simulated_symlink(path, *args, **kwargs):
                if path.name == SHERPA_FILES["encoder"]:
                    return outside
                return actual_resolve(path, *args, **kwargs)

            with patch.object(Path, "resolve", simulated_symlink):
                with self.assertRaisesRegex(RuntimeError, "asset escapes its model directory"):
                    check_sherpa_assets(folder)


class SherpaPreviewTests(unittest.TestCase):
    def setUp(self):
        self.time = 0.0
        self.preview = SherpaPreview(Path("unused"), 3, 100, clock=lambda: self.time)
        self.rec = FakeRecognizer()
        self._factory = Mock(return_value=self.rec)
        self.fake_sherpa = Mock()
        self.fake_sherpa.OnlineRecognizer.from_transducer = self._factory
        self.assets = {key: Path("local") / name for key, name in SHERPA_FILES.items()}
        self.patch_assets = patch("antitype_local.streaming_stt.check_sherpa_assets", return_value=self.assets)
        self.patch_offline = patch("antitype_local.streaming_stt.offline_environment")
        self.patch_imports = patch.dict("sys.modules", {"numpy": FakeNumpy(), "sherpa_onnx": self.fake_sherpa})
        self.mock_assets = self.patch_assets.start()
        self.mock_offline = self.patch_offline.start()
        self.patch_imports.start()
        self.addCleanup(self.patch_imports.stop)
        self.addCleanup(self.patch_offline.stop)
        self.addCleanup(self.patch_assets.stop)
        self.a = pcm(16384)
        self.b = pcm(-32768)

    def send(self, data, sequence=1, recording_id="r1"):
        return self.preview.preview_pcm(data, recording_id=recording_id, sequence=sequence)

    def test_lazy_load_and_suffix_only(self):
        self._factory.assert_not_called()
        self.assertEqual(self.send(self.a), "preview 1")
        self.assertEqual(self.send(self.a + self.b, 3), "preview 2")  # sequences may skip
        self.assertEqual(self.rec.streams[0].buffers, [[0.5] * 3200, [-1.0] * 3200])
        self.assertEqual(len(self.rec.streams), 1)
        self._factory.assert_called_once_with(**{k: str(v) for k, v in self.assets.items()},
            num_threads=2, sample_rate=16000, feature_dim=80, decoding_method="greedy_search",
            provider="cpu", enable_endpoint_detection=False)
        self.mock_offline.assert_called_once()
        self.mock_assets.assert_called_once()

    def test_repeat_samples_new_sequence_do_not_decode_again(self):
        self.send(self.a)
        self.assertEqual(self.send(self.a, 2), "preview 1")
        self.assertEqual(self.rec.streams[0].decodes, 1)
        with self.assertRaisesRegex(ValueError, "sequence must advance"):
            self.send(self.a, 2)

    def test_bad_prefix_and_stale_sequence_never_advance_decoder(self):
        self.send(self.a)
        for wrong in (self.b, self.b + self.a):
            with self.assertRaisesRegex(ValueError, "must append"):
                self.send(wrong, 2)
        with self.assertRaisesRegex(ValueError, "sequence must advance"):
            self.send(self.a + self.b, 1)
        self.assertEqual(self.rec.streams[0].decodes, 1)
        self.assertEqual(self.send(self.a + self.b, 2), "preview 2")
        with self.assertRaisesRegex(ValueError, "must append"):
            self.send(self.a, 3)

    def test_new_recording_has_fresh_native_stream(self):
        self.send(self.a)
        self.send(self.a + self.b, 2)
        self.assertEqual(self.send(self.b, recording_id="r2"), "preview 1")
        self.assertEqual(len(self.rec.streams), 2)
        self.assertEqual(self.rec.streams[1].buffers, [[-1.0] * 3200])
        self._factory.assert_called_once()
        with self.assertRaisesRegex(ValueError, "recording has ended"):
            self.send(self.a + self.b, 3, "r1")

    def test_matching_cancel_and_unseen_cancel(self):
        self.send(self.a)
        self.preview.reset("late-cancel")
        self.assertEqual(self.send(self.a + self.b, 2), "preview 2")
        with self.assertRaisesRegex(ValueError, "recording has ended"):
            self.send(self.a, recording_id="late-cancel")
        self.preview.reset("r1")
        self.assertIsNone(self.preview._state)
        with self.assertRaisesRegex(ValueError, "recording has ended"):
            self.send(self.a, 3)
        self.assertEqual(self.send(self.b, recording_id="r2"), "preview 1")
        self.preview.reset()
        self.assertIsNone(self.preview._state)

    def test_inactive_session_expires_on_access(self):
        self.send(self.a)
        self.time = SESSION_IDLE_SECONDS + 1
        with self.assertRaisesRegex(ValueError, "recording has ended"):
            self.send(self.a + self.b, 2)
        self.assertIsNone(self.preview._state)
        self.assertEqual(self.send(self.b, recording_id="fresh"), "preview 1")

    def test_initial_silence_does_not_load_and_later_silence_advances(self):
        silence = pcm(0)
        self.assertEqual(self.send(silence), "")
        self.assertEqual(self.send(silence * 2, 2), "")
        self._factory.assert_not_called()
        self.assertEqual(self.send(silence * 2 + self.a, 3), "preview 1")
        self.assertEqual(self.send(silence * 2 + self.a + silence, 4), "preview 2")
        self.assertEqual(self.rec.streams[0].buffers[0], [0.0] * 6400 + [0.5] * 3200)
        self.assertEqual(self.rec.streams[0].buffers[1], [0.0] * 3200)

    def test_bad_pcm_metadata_and_bounds_before_loading(self):
        for bad in (b"", b"\0" * 3, b"\0" * 100, self.a * 16, bytearray(self.a)):
            with self.subTest(bad_length=len(bad)), self.assertRaises(ValueError):
                self.send(bad)
        for bad in (False, 0, 1001, 1.0, "1"):
            with self.assertRaises(ValueError):
                self.send(self.a, bad)
        for bad in (None, "", "a b", "é", "a" * 65):
            with self.assertRaises(ValueError):
                self.send(self.a, recording_id=bad)
        self._factory.assert_not_called()

    def test_preview_truncated_and_native_failure_retires_session(self):
        with patch.object(self.rec, "get_result", return_value="z" * 500):
            self.assertEqual(self.send(self.a), "z" * 100)
        with patch.object(self.rec, "decode_stream", side_effect=RuntimeError("test decoder failure")):
            with self.assertRaisesRegex(RuntimeError, "decoder failure"):
                self.send(self.a + self.b, 2)
        self.assertIsNone(self.preview._state)
        with self.assertRaisesRegex(ValueError, "recording has ended"):
            self.send(self.a + self.b, 3)
        self.assertEqual(self.send(self.b, recording_id="fresh"), "preview 1")

    def test_missing_optional_dependency_fails_clearly(self):
        with patch.dict("sys.modules", {"sherpa_onnx": None}):
            with self.assertRaisesRegex(RuntimeError, "Optional Sherpa preview dependency"):
                self.send(self.a)
        self.assertIsNone(self.preview._state)

    def test_replay_guard_is_bounded(self):
        for seq in range(MAX_RETIRED_SESSIONS + 5):
            self.preview.reset(f"recording-{seq}")
        self.assertEqual(len(self.preview._retired), MAX_RETIRED_SESSIONS)

    def test_broken_decoder_ready_loop_is_bounded(self):
        self.preview.max_decode_steps = 3
        with patch.object(self.rec, "is_ready", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "did not drain"):
                self.send(self.a)
        self.assertIsNone(self.preview._state)
        self.assertEqual(self.rec.streams[0].decodes, 3)


if __name__ == "__main__":
    unittest.main()
