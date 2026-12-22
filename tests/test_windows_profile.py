"""Dependency-free regression tests for Windows RTX 3060 support."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from antitype.config import load_config
from antitype.cuda_runtime import GIB, check_cuda
from antitype.voice.qwen_cuda import CudaQwenVoiceSynthesizer, split_text
from antitype.cli import _build_parser, handle_remote_control, run_preflight
from antitype.bus import InMemoryTaskBus
from antitype.mlx_worker import get_mlx_executor


class WindowsProfileTests(unittest.TestCase):
    def test_config_selects_windows_defaults(self):
        with patch("antitype.config.sys.platform", "win32"):
            cfg = load_config(Path("antitype.toml"))
        self.assertEqual(cfg.voice.model, "Qwen/Qwen3-TTS-12Hz-0.6B-Base")
        self.assertEqual(cfg.voice.device, "cuda:0")
        self.assertEqual(cfg.voice.max_tokens, 384)
        self.assertEqual(cfg.stt.device, "cpu")
        self.assertEqual(cfg.stt.compute_type, "int8")

    def test_mac_config_unchanged(self):
        with patch("antitype.config.sys.platform", "darwin"):
            cfg = load_config(Path("antitype.toml"))
        self.assertTrue(cfg.voice.model.startswith("mlx-community/"))
        self.assertTrue(cfg.stt.model.startswith("mlx-community/"))

    def test_windows_overrides_are_respected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(
                '[windows.voice]\nmodel="custom-model"\nmax_tokens=128\n'
                '[windows.stt]\ncompute_type="int8_float16"\ndevice="cuda"\n',
                encoding="utf-8",
            )
            with patch("antitype.config.sys.platform", "win32"):
                cfg = load_config(path)
            self.assertEqual(cfg.voice.model, "custom-model")
            self.assertEqual(cfg.voice.max_tokens, 128)
            self.assertEqual(cfg.stt.device, "cuda")

    def test_cuda_check_good_and_insufficient_memory(self):
        torch = Mock()
        torch.cuda.is_available.return_value = True
        torch.cuda.device_count.return_value = 1
        torch.cuda.get_device_name.return_value = "RTX 3060"
        torch.cuda.mem_get_info.return_value = (10 * GIB, 12 * GIB)
        with patch("antitype.cuda_runtime.importlib.import_module", return_value=torch):
            _, summary = check_cuda()
            self.assertIn("RTX 3060", summary)
            torch.cuda.mem_get_info.return_value = (4 * GIB, 12 * GIB)
            with self.assertRaisesRegex(RuntimeError, "free before loading"):
                check_cuda()

    def test_cuda_check_missing_or_cpu_only(self):
        with patch("antitype.cuda_runtime.importlib.import_module", side_effect=ImportError):
            with self.assertRaisesRegex(RuntimeError, "not installed"):
                check_cuda()
        torch = Mock()
        torch.cuda.is_available.return_value = False
        with patch("antitype.cuda_runtime.importlib.import_module", return_value=torch):
            with self.assertRaisesRegex(RuntimeError, "cannot access CUDA"):
                check_cuda()

    def test_chunking_bounds(self):
        text = "Short. " + "word " * 80 + ("x" * 80)
        chunks = list(split_text(text, 48))
        self.assertGreater(len(chunks), 2)
        self.assertTrue(all(0 < len(piece) <= 48 for piece in chunks))
        self.assertEqual(chunks[0], "Short.")
        self.assertEqual(list(split_text("  ", 48)), [])

    def test_voice_config_and_cancel_before_load(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "voice.wav"
            path.touch()
            with self.assertRaisesRegex(ValueError, "transcript"):
                CudaQwenVoiceSynthesizer(model_id="fake", ref_audio_path=path)
            voice = CudaQwenVoiceSynthesizer(
                model_id="fake", ref_audio_path=path, ref_text="Test"
            )
            cancel = threading.Event()
            cancel.set()
            with patch.object(voice, "_ensure_loaded") as load:
                self.assertEqual(list(voice.stream_pcm("Hello", cancel=cancel)), [])
                load.assert_not_called()

    def test_windows_preflight_refuses_desktop_while_off_and_webcam(self):
        with patch("antitype.config.sys.platform", "win32"):
            cfg = load_config()
            with patch("antitype.cuda_runtime.check_cuda", return_value=(None, "ok")), patch(
                "antitype.cli._is_hf_model_cached", return_value=True
            ):
                errors, _ = run_preflight(cfg, no_hands=False, snap_avatar=True)
        self.assertTrue(any("desktop control is off" in item for item in errors))
        self.assertTrue(any("webcam capture" in item for item in errors))

    def test_no_hands_remote_halt_does_not_access_desktop(self):
        bus = InMemoryTaskBus()
        result = handle_remote_control(b'{"action":"halt"}', sender_identity="viewer-a", bus=bus, desktop=None)
        self.assertEqual(result, "halted")
        self.assertEqual(bus.get_status().status, "halted")

    def test_parser_and_executor(self):
        self.assertEqual(_build_parser().parse_args(["gpu-check"]).command, "gpu-check")
        self.assertIs(get_mlx_executor(), get_mlx_executor())


if __name__ == "__main__":
    unittest.main()
