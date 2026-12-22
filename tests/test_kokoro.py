"""Offline Kokoro provider tests: no sherpa wheel, weights, mic, or GPU needed."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from antitype_local.audio import read_wav
from antitype_local.config import LocalConfig
from antitype_local.kokoro import (
    KOKORO_SPEAKERS, KokoroVoice, check_kokoro_assets,
)


class KokoroTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cfg = LocalConfig(root=self.root, voice_provider="kokoro")
        self.path = self.cfg.path(self.cfg.kokoro_path)
        for name in (
            "model.onnx", "voices.bin", "tokens.txt",
            "lexicon-us-en.txt", "lexicon-gb-en.txt",
            "espeak-ng-data/phondata", "espeak-ng-data/phonindex",
            "espeak-ng-data/phontab", "espeak-ng-data/intonations", "espeak-ng-data/en_dict",
        ):
            p = self.path / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"mock")
        self.module = Mock()
        self.module.OfflineTtsConfig.return_value.validate.return_value = True
        self.engine = self.module.OfflineTts.return_value
        self.engine.sample_rate = 24000
        self.engine.num_speakers = 53
        self.engine.generate.return_value = SimpleNamespace(
            sample_rate=24000, samples=np.ones(12000, dtype=np.float32) * 0.25,
        )

    def with_mock(self):
        return patch.dict("sys.modules", {"sherpa_onnx": self.module})

    def test_assets_require_local_complete_bundle(self):
        self.assertEqual(check_kokoro_assets(self.cfg), self.path)
        (self.path / "voices.bin").write_bytes(b"")
        with self.assertRaisesRegex(RuntimeError, "voices.bin"):
            check_kokoro_assets(self.cfg)

    def test_missing_phonemizer_data(self):
        (self.path / "espeak-ng-data" / "en_dict").unlink()
        with self.assertRaisesRegex(RuntimeError, "en_dict"):
            check_kokoro_assets(self.cfg)

    def test_remote_or_escaping_path_rejected(self):
        for path in ("https://evil.test/model", r"\\server\folder", "../outside"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "local|within"):
                check_kokoro_assets(replace(self.cfg, kokoro_path=path))

    def test_validate_settings_before_native_load(self):
        for cfg in (
            replace(self.cfg, kokoro_speaker="not-english"),
            replace(self.cfg, kokoro_threads=0),
            replace(self.cfg, kokoro_threads=True),
            replace(self.cfg, max_chunk_chars=0),
        ):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError), self.with_mock():
                KokoroVoice(cfg).synthesize("Hello.")
        self.module.OfflineTts.assert_not_called()

    def test_missing_assets_before_backend_import(self):
        (self.path / "model.onnx").unlink()
        with patch.dict("sys.modules", {"sherpa_onnx": None}):
            voice = KokoroVoice(self.cfg)
            with self.assertRaisesRegex(RuntimeError, "assets missing"):
                voice.synthesize("Hello.")
            self.assertIsNone(voice.model)

    def test_missing_optional_package(self):
        with patch.dict("sys.modules", {"sherpa_onnx": None}), patch("antitype_local.kokoro.offline_environment"):
            with self.assertRaisesRegex(RuntimeError, "Optional Kokoro runtime not installed"):
                KokoroVoice(self.cfg).synthesize("Hello.")

    def test_invalid_native_config(self):
        self.module.OfflineTtsConfig.return_value.validate.return_value = False
        with self.with_mock(), patch("antitype_local.kokoro.offline_environment"):
            voice = KokoroVoice(self.cfg)
            with self.assertRaisesRegex(RuntimeError, "could not load"):
                voice.synthesize("Hello.")
            self.assertIsNone(voice.model)
            self.module.OfflineTts.assert_not_called()

    def test_wrong_release_metadata_rejected(self):
        self.engine.num_speakers = 103  # v1.1
        with self.with_mock(), patch("antitype_local.kokoro.offline_environment"):
            voice = KokoroVoice(self.cfg)
            with self.assertRaisesRegex(RuntimeError, "could not load"):
                voice.synthesize("Hello.")
            self.assertIsNone(voice.model)
            self.engine.generate.assert_not_called()

    def test_cpu_english_presets_lazy_load_and_reuse(self):
        with self.with_mock(), patch("antitype_local.kokoro.offline_environment") as offline:
            voice = KokoroVoice(self.cfg)
            self.assertIsNone(voice.model)
            self.module.OfflineTts.assert_not_called()
            wav = voice.synthesize("Hello. Second sentence.")
            pcm, rate = read_wav(wav, 120, force_16k=False)
            self.assertEqual(rate, 24000)
            self.assertEqual(len(pcm), 48000)
            self.assertTrue(np.all(np.frombuffer(pcm, dtype="<i2") == 8191))
            model_config = self.module.OfflineTtsModelConfig.call_args.kwargs
            self.assertEqual(model_config["provider"], "cpu")
            self.assertEqual(model_config["num_threads"], 2)
            engine_config = self.module.OfflineTtsKokoroModelConfig.call_args.kwargs
            self.assertEqual(engine_config["lang"], "en-us")
            self.assertEqual(engine_config["model"], str(self.path / "model.onnx"))
            self.assertEqual(engine_config["lexicon"], str(self.path / "lexicon-us-en.txt"))
            self.assertEqual(engine_config["data_dir"], str(self.path / "espeak-ng-data"))
            for call in self.engine.generate.call_args_list:
                self.assertEqual(call.kwargs, {"sid": KOKORO_SPEAKERS["af_heart"], "speed": 1.0})
            voice.synthesize("Another turn.")
            self.module.OfflineTts.assert_called_once()
            offline.assert_called_once()
            voice.release()
            self.assertIsNone(voice.model)
            voice.synthesize("Reload.")
            self.assertEqual(self.module.OfflineTts.call_count, 2)

    def test_british_preset_uses_british_english_lexicon(self):
        with self.with_mock(), patch("antitype_local.kokoro.offline_environment"):
            KokoroVoice(replace(self.cfg, kokoro_speaker="bf_emma")).synthesize("Hello.")
        call = self.module.OfflineTtsKokoroModelConfig.call_args.kwargs
        self.assertEqual(call["lang"], "en-gb-x-rp")
        self.assertEqual(call["lexicon"], str(self.path / "lexicon-gb-en.txt"))
        self.engine.generate.assert_called_once_with("Hello.", sid=21, speed=1.0)

    def test_input_and_chunk_bounds(self):
        with self.with_mock(), patch("antitype_local.kokoro.offline_environment"):
            voice = KokoroVoice(replace(self.cfg, max_chunk_chars=40))
            for text in ("", "   ", None):
                with self.assertRaisesRegex(ValueError, "No speech"):
                    voice.synthesize(text)
            self.module.OfflineTts.assert_not_called()
            voice.synthesize("word " * 100)
            parts = [call.args[0] for call in self.engine.generate.call_args_list]
            self.assertTrue(all(0 < len(part) <= 40 for part in parts))
            self.assertEqual(" ".join(parts), ("word " * 100).strip())

    def test_bad_native_output_rejected_and_engine_released(self):
        with self.with_mock(), patch("antitype_local.kokoro.offline_environment"):
            voice = KokoroVoice(self.cfg)
            for rate, samples in (
                (16000, [0.1] * 12000), (24000, []),
                (24000, [float("nan")] * 12000),
                (24000, [[0.1, 0.2]] * 12000),
                (24000, np.zeros(720001, dtype=np.float32)),
            ):
                with self.subTest(rate=rate, sample_type=type(samples)):
                    self.engine.generate.return_value = SimpleNamespace(sample_rate=rate, samples=samples)
                    with self.assertRaises(RuntimeError):
                        voice.synthesize("Hello.")
                    self.assertIsNone(voice.model)

    def test_total_audio_duration_is_bounded(self):
        with self.with_mock(), patch("antitype_local.kokoro.offline_environment"), patch("antitype_local.kokoro.MAX_AUDIO_SECONDS", 1):
            voice = KokoroVoice(self.cfg)
            with self.assertRaisesRegex(RuntimeError, "duration limit"):
                voice.synthesize("One. Two. Three.")
            self.assertIsNone(voice.model)


if __name__ == "__main__":
    unittest.main()
