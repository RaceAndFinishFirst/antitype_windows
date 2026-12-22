"""Pinned downloads, and exclusive use of the local port."""
import hashlib
from io import StringIO
import json
from pathlib import Path
import re
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from antitype_local import face_worker, pinned_models
from antitype_local.config import LocalConfig
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer

ROOT = Path(__file__).resolve().parent.parent


class PinnedModelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "model"

    def download(self, repo, content=b"weights"):
        def snapshot(**options):
            (self.folder / "model.bin").write_bytes(content)

        hub = SimpleNamespace(snapshot_download=Mock(side_effect=snapshot))
        with patch.dict(sys.modules, huggingface_hub=hub), patch("builtins.print"):
            pinned_models.download_model(repo, self.folder)
        return hub.snapshot_download.call_args.kwargs

    def test_defaults_are_pinned(self):
        cfg = LocalConfig(ROOT)
        for repo in (cfg.whisper_repo, cfg.qwen_repo):
            self.assertRegex(pinned_models.PINNED_MODELS[repo].revision, r"^[0-9a-f]{40}$")

    def test_download_uses_the_pin_and_refuses_changed_weights(self):
        pin = pinned_models.PinnedModel("a" * 40, {"model.bin": hashlib.sha256(b"weights").hexdigest()})
        with patch.dict(pinned_models.PINNED_MODELS, {"owner/model": pin}):
            options = self.download("owner/model")
            self.assertEqual((options["revision"], options["token"]), ("a" * 40, False))
            with self.assertRaisesRegex(RuntimeError, "does not match"):
                self.download("owner/model", b"changed")

    def test_other_models_still_download(self):
        self.assertIsNone(self.download("someone/else")["revision"])


class FaceModelTests(unittest.TestCase):
    def test_changed_files_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "renderer.pt").write_bytes(b"weights")
            listed = json.dumps({"files": [{"file": "renderer.pt", "sha256": hashlib.sha256(b"weights").hexdigest()},
                                           {"file": "not-downloaded.pt", "sha256": "0" * 64}]}).encode()
            (folder / "MANIFEST.json").write_bytes(listed)
            with self.assertRaisesRegex(RuntimeError, "not the expected one"):
                face_worker.verify(folder)
            with patch.object(face_worker, "MANIFEST_SHA256", hashlib.sha256(listed).hexdigest()):
                face_worker.verify(folder)
                (folder / "renderer.pt").write_bytes(b"changed")
                with self.assertRaisesRegex(RuntimeError, "does not match"):
                    face_worker.verify(folder)


class LockFileTests(unittest.TestCase):
    def test_every_package_has_an_exact_version_and_hash(self):
        for name in ("requirements-local", "requirements-local-optional", "requirements-local-qwen",
                     "requirements-local-face", "requirements-local-face-tensorrt",
                     "requirements-local-qwen-torch", "requirements-local-face-torch"):
            with self.subTest(name=name):
                text = (ROOT / f"{name}.lock.txt").read_text(encoding="utf-8")
                packages = re.split(r"\n(?=[a-z])", text)[1:]
                self.assertTrue(packages)
                for package in packages:
                    self.assertRegex(package, r"^[a-z0-9.-]+(==\S+| @ https://(?:github\.com/\S+/[0-9a-f]{40}\.zip|pypi\.nvidia\.com/\S+\.whl)) \\\n    --hash=sha256:[0-9a-f]{64}")


class PortTests(unittest.TestCase):
    def test_no_other_program_can_share_the_port(self):
        conversation = Conversation(LocalConfig(ROOT, voice_provider="off"), brain=Mock(), stt=Mock())
        with LocalServer(conversation, 0) as server, socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with self.assertRaises(OSError):
                other.bind(("127.0.0.1", server.server_port))
                other.listen()

    def test_a_page_load_does_not_overflow_the_connection_queue(self):
        # The browser asks for all the page's files at once. Windows refuses
        # connections beyond the queue, and the page then misses a style or script.
        conversation = Conversation(LocalConfig(ROOT, voice_provider="off"), brain=Mock(), stt=Mock())
        with LocalServer(conversation, 0) as server:  # not serving yet, so every connection waits
            for _ in range(20):
                waiting = socket.create_connection(("127.0.0.1", server.server_port), timeout=2)
                self.addCleanup(waiting.close)


class DroppedConnectionTests(unittest.TestCase):
    def test_a_closed_page_is_not_an_error_but_a_fault_is(self):
        conversation = Conversation(LocalConfig(ROOT, voice_provider="off"), brain=Mock(), stt=Mock())
        with LocalServer(conversation, 0) as server:
            for error, reported in ((ConnectionAbortedError(), False), (BrokenPipeError(), False), (KeyError("bug"), True)):
                with self.subTest(error=error), patch("sys.stderr", StringIO()) as output:
                    try:
                        raise error
                    except Exception:
                        server.handle_error(None, ("127.0.0.1", 1))
                    self.assertEqual("Traceback" in output.getvalue(), reported)


if __name__ == "__main__":
    unittest.main()
