"""Offline tests for optional provider setup, non-destructive staging and config."""
from dataclasses import replace
import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from antitype_local.config import LocalConfig, load_config
from antitype_local import optional_models as models


class OptionalSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.cfg = LocalConfig(self.root)

    def test_defaults_legacy_and_optional_configs(self):
        cfg = self.cfg.validated()
        self.assertEqual(cfg.preview_provider, "whisper")
        self.assertFalse(cfg.preload_brain)
        self.assertEqual(cfg.voice_provider, "system")
        self.assertEqual(replace(cfg, voice_provider="kokoro", preview_provider="sherpa", preload_brain=True).validated().kokoro_speaker, "af_heart")
        path = self.root / "test.toml"
        path.write_text('[brain]\npreload_brain=true\n[speech]\npreview_provider="sherpa"\nsherpa_threads=3\n[voice]\nprovider="kokoro"\nkokoro_speaker="am_michael"\n', encoding="utf-8")
        parsed = load_config(path)
        self.assertTrue(parsed.preload_brain)
        self.assertEqual(parsed.preview_provider, "sherpa")
        self.assertEqual(parsed.kokoro_speaker, "am_michael")
        self.assertEqual(parsed.sherpa_threads, 3)

    def test_invalid_optional_config(self):
        for overrides in ({"preload_brain": 1}, {"kokoro_threads": True}, {"sherpa_threads": 9},
                          {"preview_provider": "remote"}, {"kokoro_speaker": "unknown"},
                          {"sherpa_path": "../escape"}, {"kokoro_path": r"\\server\share"},
                          {"kokoro_path": "https://example.com/model"}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                replace(self.cfg, **overrides).validated()

    def _archive(self, name, kind=tarfile.REGTYPE, content=b"model"):
        archive = self.root / "sample.tar.bz2"
        with tarfile.open(archive, "w:bz2") as tar:
            entry = tarfile.TarInfo(name)
            entry.type = kind
            if kind == tarfile.REGTYPE:
                entry.size = len(content)
                tar.addfile(entry, io.BytesIO(content))
            else:
                entry.linkname = "../escape"
                tar.addfile(entry)
        return archive

    def test_only_regular_relative_model_entries_extracted(self):
        stage = self.root / "stage"
        stage.mkdir()
        archive = self._archive(models.KOKORO_DIRECTORY + "/model.onnx")
        output = models._extract_kokoro(archive, stage)
        self.assertEqual((output / "model.onnx").read_bytes(), b"model")

    def test_unsafe_archive_rejected(self):
        stage = self.root / "stage"
        stage.mkdir()
        for name, kind in ((models.KOKORO_DIRECTORY + "/../../escape", tarfile.REGTYPE),
                           ("/absolute", tarfile.REGTYPE),
                           (models.KOKORO_DIRECTORY + "/C:drive", tarfile.REGTYPE),
                           (models.KOKORO_DIRECTORY + "/NUL", tarfile.REGTYPE),
                           (models.KOKORO_DIRECTORY + "/link", tarfile.SYMTYPE)):
            with self.subTest(name=name), self.assertRaises(ValueError):
                models._extract_kokoro(self._archive(name, kind), stage)
        self.assertFalse((self.root / "escape").exists())

    def test_complete_archive_reused_and_invalid_preserved(self):
        archive = self.root / "archive.part"
        data = b"verified"
        archive.write_bytes(data)
        with patch.object(models, "KOKORO_BYTES", len(data)), patch.object(models, "KOKORO_SHA256", hashlib.sha256(data).hexdigest()), patch.object(models.subprocess, "run") as run:
            models._download_kokoro(archive)
            run.assert_not_called()
            archive.write_bytes(b"corrupt!")
            with self.assertRaises(ValueError):
                models._download_kokoro(archive)
            self.assertEqual(archive.read_bytes(), b"corrupt!")
            run.assert_not_called()

    def test_promotion_never_overwrites_existing_model(self):
        source, target = self.root / "source", self.root / "target"
        source.mkdir(); target.mkdir()
        (target / "user-model").write_text("preserve")
        with self.assertRaises(ValueError):
            models._promote(self.root, source, target)
        self.assertEqual((target / "user-model").read_text(), "preserve")
        self.assertTrue(source.is_dir())
        models._promote(self.root, source, self.root / "new-model")
        self.assertTrue((self.root / "new-model").is_dir())

    def test_existing_optional_model_with_failed_validation_is_preserved(self):
        target = self.cfg.path(self.cfg.kokoro_path)
        target.mkdir(parents=True)
        (target / "user-file").write_text("keep")
        with patch("antitype_local.kokoro.check_kokoro_assets", side_effect=RuntimeError("missing asset")), patch.object(models, "_download_kokoro") as download:
            with self.assertRaises(RuntimeError):
                models.prefetch_kokoro(self.cfg)
            download.assert_not_called()
        self.assertEqual((target / "user-file").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
