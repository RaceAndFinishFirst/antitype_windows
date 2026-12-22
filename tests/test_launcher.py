"""Offline tests for the double-click launcher: extras, setup, tray behaviour and updates."""
import contextlib
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
import zipfile

from antitype_local.config import LocalConfig
from antitype_local.launcher import components, install, session, tray, update
from antitype_local.launcher.state import (ROOT, JsonFile, LauncherError, install_file, settings_file,
                                           show_request, stop_request, tray_lock, tray_running, try_lock)


class TempCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cfg = LocalConfig(self.root)
        (self.root / "antitype-local.toml").write_text("[server]\nport = 8790\n", encoding="utf-8")
        output = contextlib.redirect_stdout(io.StringIO())
        self.output = output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def write(self, name, content="x"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return path


class ComponentTests(TempCase):
    def load(self, text, name="thing"):
        self.write(f"components/{name}.toml", text)
        return components.load_components(self.root)

    def test_shipped_extras_are_valid_and_name_real_files(self):
        shipped = {c.name: c for c in components.load_components(ROOT)}
        self.assertLessEqual({"kokoro", "live-captions", "voice-clone"}, set(shipped))
        for component in shipped.values():
            for script in component.scripts:
                self.assertTrue((ROOT / script[0]).is_file())
            for group in component.packages:
                install.packages_key(ROOT, group)
            component.installed(LocalConfig(ROOT))
            component.missing_user_files(LocalConfig(ROOT))
            self.assertFalse(component.sensitive and component.enabled({}))

    def test_mistakes_name_the_file(self):
        for text in ('title="x"\nunknown=1', 'description="no title"', 'title="x"\ndownload_mb="1"',
                     'title="x"\npackages=["-r"]', 'title="x"\nsensitive=true',
                     'title="x"\nsensitive=true\nwarning="w"\nrecommended=true', "not toml"):
            with self.subTest(text=text), self.assertRaisesRegex(LauncherError, "thing.toml"):
                self.load(text)

    def test_sensitive_extra_is_off_until_switched_on(self):
        found = self.load('title="Phone"\nsensitive=true\nwarning="w"\nserve_args=["--phone"]')
        self.assertNotIn("--phone", components.serve_arguments(self.cfg, found, {}))
        self.assertIn("--phone", components.serve_arguments(self.cfg, found, {"extras": {"thing": True}}))
        self.assertEqual(install.chosen_components(self.root, self.cfg, found, []), [])
        self.assertEqual(install.chosen_components(self.root, self.cfg, found, ["thing"]), found)

    def test_voice_falls_back_when_not_usable(self):
        found = self.load('title="K"\nrecommended=true\nvoice="kokoro"\nready_files=["{kokoro_path}/m"]\nuser_files=["ref.wav"]')

        def voice(**settings):
            arguments = components.serve_arguments(self.cfg, found, settings)
            return arguments[arguments.index("--voice") + 1]
        self.assertEqual(voice(), "system")
        self.write(f"{self.cfg.kokoro_path}/m")
        self.assertEqual(voice(voice="kokoro"), "system")
        self.write("ref.wav")
        self.assertEqual(voice(), "kokoro")
        self.assertEqual(voice(voice="off"), "off")
        self.assertEqual(voice(voice="nonsense"), "kokoro")

    def test_cloned_voice_finds_a_recording_in_the_private_folder(self):
        clone = next(c for c in components.load_components(ROOT) if c.name == "voice-clone")
        private = self.root / "local" / "Antitype"

        def voice():
            arguments = components.serve_arguments(self.cfg, [clone], {"voice": "qwen"})
            return arguments[arguments.index("--voice") + 1]
        with patch.dict("os.environ", {"LOCALAPPDATA": str(private.parent)}), \
                patch.object(components.Component, "installed", return_value=True):
            self.assertEqual(clone.missing_user_files(self.cfg), [private / "voice_ref.wav", private / "voice_ref.txt"])
            self.assertEqual(voice(), "system")
            self.write("local/Antitype/voice_ref.wav")
            self.write("local/Antitype/voice_ref.txt")
            self.assertEqual(clone.missing_user_files(self.cfg), [])
            self.assertEqual(voice(), "qwen")

    def test_voice_set_by_hand_wins_over_automatic(self):
        cfg = LocalConfig(self.root, voice_provider="flite")
        self.assertIn("flite", components.serve_arguments(cfg, [], {}))


class SetupTests(TempCase):
    def test_interrupted_whisper_download_is_not_ready(self):
        folder = self.cfg.whisper_path
        for name in ("config.json", "tokenizer.json"):
            self.write(f"{folder}/{name}")
        model = self.write(f"{folder}/model.bin", b"partial")
        self.assertFalse(install.whisper_ready(self.cfg))
        with model.open("r+b") as file:
            file.truncate(483_546_902)
        self.assertTrue(install.whisper_ready(self.cfg))

    def test_ollama_model_needs_every_part(self):
        with patch.dict("os.environ", {"OLLAMA_MODELS": str(self.root)}):
            self.assertFalse(install.ollama_model_ready("qwen3:4b"))
            self.write("manifests/registry.ollama.ai/library/qwen3/4b", json.dumps(
                {"config": {"digest": "sha256:aa", "size": 1}, "layers": [{"digest": "sha256:bb", "size": 3}]}))
            self.write("blobs/sha256-aa", "1")
            self.write("blobs/sha256-bb", "12")
            self.assertFalse(install.ollama_model_ready("qwen3:4b"))
            self.write("blobs/sha256-bb", "123")
            self.assertTrue(install.ollama_model_ready("qwen3:4b"))
            self.assertFalse(install.ollama_model_ready("qwen3"))

    def test_changed_requirements_are_noticed_and_comments_ignored(self):
        self.write("base.txt", "a==1\n")
        requirements = self.write("r.txt", "# note\n-r base.txt\nb==1\n")
        first = install.packages_key(self.root, ("-r", "r.txt"))
        requirements.write_text("-r base.txt\nb==1  # why\n")
        self.assertEqual(install.packages_key(self.root, ("-r", "r.txt")), first)
        self.write("base.txt", "a==2\n")
        self.assertNotEqual(install.packages_key(self.root, ("-r", "r.txt")), first)

    def test_replaced_package_is_removed_before_the_new_one(self):
        for present, first in (([object()], ["uninstall", "-y", "old"]), ([], ["install", "new==1"])):
            step = install.packages_step(self.root, "x", 0, [("new==1",)], [], ("old",))
            with patch.object(install, "run") as run, \
                    patch.object(install.importlib.metadata, "distributions", return_value=iter(present)):
                step.run()
            self.assertEqual(run.call_args_list[0].args[0][3:], first)
            self.assertEqual(run.call_args.args[0][3:], ["install", "new==1"])

    def _setup(self, steps, **options):
        with patch.object(install, "base_steps", return_value=steps), patch.object(install, "has_nvidia", return_value=True), \
                patch.object(install, "port_in_use", return_value=False):
            install.setup(self.root, [], [], True, **options)

    def test_rerun_only_does_what_is_left(self):
        finished, ran = {"a"}, []

        def step(name, works=True):
            def go():
                ran.append(name)
                if not works:
                    raise LauncherError("offline")
                finished.add(name)
            return install.Step(name, 1, lambda: name in finished, go)
        stopped = []
        with self.assertRaisesRegex(LauncherError, "c: offline(?s:.*)continues where it stopped"):
            self._setup([step("a"), step("b"), step("c", works=False), step("d")], stop_app=lambda: stopped.append(1))
        self.assertEqual((ran, stopped), (["b", "c"], [1]))
        self._setup([step("a"), step("b"), step("c"), step("d")])
        self.assertEqual(ran, ["b", "c", "c", "d"])
        self._setup([step("a"), step("d")], stop_app=lambda: self.fail("nothing to do, so keep the app running"))

    def test_too_little_space_is_caught_before_downloading(self):
        big = install.Step("big", 10**9, lambda: False, lambda: self.fail("must not run"))
        with self.assertRaisesRegex(LauncherError, "free space"):
            self._setup([big])

    def test_packages_count_even_when_the_models_are_already_here(self):
        (self.root / "r.txt").write_text("torch==1\n")
        self.write("model.bin")
        extra = components.Component("clone", "Clone", download_mb=6000, packages_mb=3500, packages=(("-r", "r.txt"),),
                                     commands=(("prefetch",),), ready_files=("model.bin",), ready_modules=("not_installed_here",))
        steps = install.component_steps(self.root, self.cfg, extra)
        self.assertEqual([(s.download_mb, s.done()) for s in steps], [(3500, False), (2500, True)])
        usage = types.SimpleNamespace(free=8_000_000_000)
        with patch.object(install.shutil, "disk_usage", return_value=usage), \
                self.assertRaisesRegex(LauncherError, "8.0 GB free, about 10 GB needed"):
            self._setup(steps)
        self.assertIn("Up to 3.5 GB to download", self.output.getvalue())
        # Refreshing packages that are already installed is a small job.
        refresh = replace(extra, ready_modules=("json",))
        self.assertEqual(install.component_steps(self.root, self.cfg, refresh)[0].download_mb, 150)

    def test_lock_files_for_the_same_environment_agree(self):
        versions = {}
        for name in ("local", "local-optional", "local-qwen", "launcher"):
            for line in (ROOT / f"requirements-{name}.lock.txt").read_text(encoding="utf-8").splitlines():
                package, separator, version = line.rstrip(" \\").partition("==")
                if separator and not line.startswith("#"):
                    self.assertEqual(versions.setdefault(package, version), version, f"{package} in requirements-{name}.lock.txt")
        self.assertIn("pillow", versions)

    def test_unknown_extra(self):
        with self.assertRaisesRegex(LauncherError, "no extra called nope"):
            install.chosen_components(self.root, self.cfg, [], ["nope"])

    def test_model_download_continues_after_errors(self):
        from antitype_local.__main__ import prefetch
        calls = []

        def snapshot_download(**arguments):
            calls.append(arguments)
            if len(calls) < 3:
                raise ConnectionError("cut off")
        with patch.dict(sys.modules, huggingface_hub=types.SimpleNamespace(snapshot_download=snapshot_download)), \
                patch("antitype_local.pinned_models.PINNED_MODELS", {}), \
                patch("antitype_local.__main__.time.sleep"), patch.dict("os.environ"):
            prefetch(self.cfg, False)
        self.assertEqual(len(calls), 3)


class FakeSession:
    made = []

    def __init__(self, root, cfg, arguments):
        self.arguments, self.running, self.url = arguments, False, "http://127.0.0.1:1"
        FakeSession.made.append(self)

    def start(self):
        self.running = True

    def announcement(self, start):
        return f"{start} code 123"

    def alive(self):
        return self.running

    def stop(self):
        self.running = False


class TrayTests(TempCase):
    def setUp(self):
        super().setUp()
        FakeSession.made = []
        self.notes = []
        self.control = tray.Controller(self.root, notify=self.notes.append, session_type=FakeSession)
        opened = patch.object(tray.webbrowser, "open")
        self.opened = opened.start()
        self.addCleanup(opened.stop)

    def test_open_starts_once_then_only_opens_the_page(self):
        self.control.start()
        self.control.start()
        self.assertEqual((len(FakeSession.made), self.opened.call_count, self.control.state), (1, 2, "ready"))

    def test_new_voice_restarts_and_is_remembered(self):
        self.control.start()
        self.control.choose_voice("off")
        self.assertFalse(FakeSession.made[0].running)
        self.assertIn("off", FakeSession.made[1].arguments)
        self.assertEqual(settings_file(self.root).read()["voice"], "off")

    def test_tray_selection_overrides_only_matching_browser_preference(self):
        target = self.root / "data" / "web-settings.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({"voice_provider":"off","face_enabled":True,"max_reply_tokens":180}), encoding="utf-8")
        face = components.Component("face", "Lifelike face", serve_args=("--face",))
        self.control.components = [face]
        self.assertEqual(self.control.voice(), "off")
        self.assertTrue(self.control.extra_enabled(face))
        self.control.choose_voice("system")
        self.control.switch_extra(face, False)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"max_reply_tokens":180})
        self.assertEqual(self.control.voice(), "system")
        self.assertFalse(self.control.extra_enabled(face))

    def test_extra_that_cannot_start_is_switched_off_again(self):
        phone = components.Component("phone", "Phone", sensitive=True, warning="w", serve_args=("--phone",), announce="Connect:")
        self.control.components = [phone]
        shown = []
        self.control._announce = shown.append
        self.control.start()
        self.assertEqual(shown, [])

        def start(fake):
            if "--phone" in fake.arguments:
                raise LauncherError("no Tailscale")
            fake.running = True
        with patch.object(FakeSession, "start", start):
            self.control.switch_extra(phone, True)
        self.assertIn("no Tailscale", self.notes)
        self.assertEqual((self.control.state, phone.enabled(self.control.settings.read())), ("ready", False))
        self.control.switch_extra(phone, True)
        self.assertEqual(shown, ["Phone\n\nConnect: code 123"])

    def test_choice_while_stopped_does_not_start(self):
        self.control.choose_voice("off")
        self.assertEqual(FakeSession.made, [])

    def test_failed_start_is_reported(self):
        with patch.object(FakeSession, "start", side_effect=LauncherError("port busy")):
            self.control.start()
        self.assertEqual((self.control.state, self.notes), ("problem", ["port busy"]))
        self.control.start()
        self.assertEqual(self.control.state, "ready")

    def test_watch_notices_crash_second_click_and_stop(self):
        self.control.start()
        FakeSession.made[0].running = False
        show_request(self.root).parent.mkdir(parents=True)
        crashed = threading.Event()
        self.control._notify = lambda text: crashed.set()
        watcher = threading.Thread(target=self.control.watch, daemon=True)
        watcher.start()
        self.assertTrue(crashed.wait(10))
        self.assertEqual(self.control.state, "problem")
        started = threading.Event()
        self.opened.side_effect = lambda url: started.set()
        show_request(self.root).touch()
        self.assertTrue(started.wait(10))
        stop_request(self.root).touch()
        watcher.join(10)
        self.assertFalse(watcher.is_alive() or FakeSession.made[1].running or stop_request(self.root).exists())

    def test_only_one_tray(self):
        self.assertFalse(tray_running(self.root))
        with try_lock(tray_lock(self.root)) as first:
            self.assertTrue(first and tray_running(self.root))
        self.assertFalse(tray_running(self.root))

    def test_damaged_settings_are_ignored(self):
        self.write("s.json", "{broken")
        self.assertEqual(JsonFile(self.root / "s.json").update(a=1), {"a": 1})


class SessionTests(TempCase):
    def test_group_ends_everything_and_keeps_the_previous_log(self):
        log = self.write("logs/a.log", "old")
        group = session.ProcessGroup()
        process = group.start([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)"], log,
                              self.root, session.child_environment())
        self.assertIsNone(process.poll())
        group.stop()
        self.assertIsNotNone(process.poll())
        self.assertEqual((self.root / "logs/a.previous.log").read_text(), "old")

    def test_announcement_only_when_there_is_something_to_do(self):
        running = session.Session(self.root, self.cfg, [])
        self.write("data/logs/antitype.log", "INFO x\nConnect: https://a\nPairing code: 1\nAntitype Local: http://b\n")
        self.assertEqual(running.announcement("Connect:"), "Connect: https://a\nPairing code: 1")
        self.write("data/logs/antitype.log", "Connect: https://a\nAntitype Local: http://b\n")
        self.assertEqual(running.announcement("Connect:"), "")

    def test_private_ollama_ignores_websites_allowed_on_this_pc(self):
        class Group:
            def start(self, command, log, cwd, env):
                self.env = env
                return types.SimpleNamespace(poll=lambda: 1)
        group = Group()
        with patch.dict("os.environ", {"OLLAMA_ORIGINS": "https://example.com"}), \
                patch.object(session, "find_ollama", return_value="ollama"), \
                patch.object(session, "port_in_use", return_value=False), self.assertRaises(LauncherError):
            session.start_ollama(group, self.cfg, self.root)
        self.assertNotIn("OLLAMA_ORIGINS", group.env)
        self.assertEqual((group.env["OLLAMA_NO_CLOUD"], group.env["OLLAMA_HOST"]), ("1", "127.0.0.1:11435"))

    def test_port_belonging_to_something_else(self):
        import socket
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            cfg = LocalConfig(self.root, port=other.getsockname()[1])
            with self.assertRaisesRegex(LauncherError, "Another program is using port"):
                session.Session(self.root, cfg, []).start()


class UpdateTests(TempCase):
    NEW = {"Antitype.cmd": "new", "antitype_local/launcher/__main__.py": "new", "antitype-local.toml": "[server]\nport = 9000\n"}

    def archive(self, files, commit=b"a" * 40, top="repo-main/"):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as made:
            for name, content in files.items():
                made.writestr(top + name, content)
            made.comment = commit
        return buffer.getvalue()

    def test_models_and_settings_stay_and_old_files_are_kept(self):
        model = self.write("data/local-models/m.bin", "weights")
        self.write("Antitype.cmd", "old")
        with patch.object(update, "download", return_value=self.archive(self.NEW)):
            self.assertTrue(update.update(self.root))
        self.assertEqual(model.read_text(), "weights")
        self.assertEqual((self.root / "Antitype.cmd").read_text(), "new")
        # This settings file isn't a copy we ever shipped, so it counts as edited.
        self.assertIn("8790", (self.root / "antitype-local.toml").read_text())
        self.assertIn("Kept your edited antitype-local.toml", self.output.getvalue())
        self.assertEqual([p.read_text() for p in (self.root / "data/backups").glob("*/files/Antitype.cmd")], ["old"])

    def test_unedited_settings_are_updated_and_deleted_files_go(self):
        current = (self.root / "antitype-local.toml").read_bytes()
        gone, edited = self.write("gone.py"), self.write("edited.py", "mine")
        install_file(self.root).update(files={"antitype-local.toml": update.digest(current), "gone.py": update.digest(b"x"),
                                              "edited.py": update.digest(b"x")})
        update.apply(self.root, {k: v.encode() for k, v in self.NEW.items()})
        self.assertIn("9000", (self.root / "antitype-local.toml").read_text())
        self.assertFalse(gone.exists())
        self.assertTrue(edited.exists())

    def test_settings_from_before_the_launcher_are_recognised(self):
        with patch.object(update, "OLD_SETTINGS", {hashlib.sha256(b"a\n").hexdigest()}):
            self.assertFalse(update._edited(self.root, "antitype-local.toml", b"a\r\n", {}))
            self.assertTrue(update._edited(self.root, "antitype-local.toml", b"b\n", {}))

    def test_same_version_changes_nothing(self):
        self.write(update.VERSION, "a" * 40)
        with patch.object(update, "download", return_value=self.archive(self.NEW)):
            self.assertFalse(update.update(self.root, lambda: self.fail("must keep running")))
        self.assertFalse((self.root / "Antitype.cmd").exists())

    def test_unsafe_or_incomplete_archives_change_nothing(self):
        for extra in ("../escape", "data/voice_ref.wav", ".env", "C:/x"):
            with self.subTest(extra=extra), self.assertRaises(LauncherError):
                update.read_archive(self.archive({**self.NEW, extra: "x"}))
        for content in (b"not a zip", self.archive({"README.md": "x"})):
            with self.assertRaises(LauncherError):
                update.read_archive(content)

    def test_failure_halfway_puts_everything_back(self):
        self.write("a.py", "old a")
        self.write("b.py", "old b")
        real, calls = update.os.replace, []

        def replace(source, target):
            if "incoming" in str(source):
                calls.append(target)
                if len(calls) == 3:
                    raise PermissionError("in use")
            real(source, target)
        with patch.object(update.os, "replace", replace), self.assertRaisesRegex(LauncherError, "old version was put back"):
            update.apply(self.root, {"a.py": b"new", "fresh.py": b"new", "b.py": b"new"})
        self.assertEqual(((self.root / "a.py").read_text(), (self.root / "b.py").read_text()), ("old a", "old b"))
        self.assertFalse((self.root / "fresh.py").exists())


if __name__ == "__main__":
    unittest.main()
