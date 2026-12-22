"""Windows desktop control.

The rules and the local model loop are tested everywhere. The desktop tests really move
the mouse and type, so they only run when ANTITYPE_DESKTOP_TESTS=1, which the GitHub
check sets on its throwaway Windows machine. Don't set it on a PC you are using.
"""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock
import zlib

from antitype.config import load_config as load_cloud_config
from antitype.hands.errors import BlockedAppError, BlockedActionError, DesktopHaltedError
from antitype.hands import windows_rules as rules
from antitype_local.config import LocalConfig, load_config
from antitype_local.hands import LocalHands, Step, parse_step

ROOT = Path(__file__).resolve().parent.parent
LIVE = sys.platform == "win32" and os.environ.get("ANTITYPE_DESKTOP_TESTS") == "1"


def png_pixels(data):
    """Decode the PNGs encode_png writes: (width, height, RGB bytes)."""
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    start = data.index(b"IDAT")
    size = int.from_bytes(data[start - 4:start], "big")
    raw = zlib.decompress(data[start + 4:start + 4 + size])
    stride = width * 3 + 1
    return width, height, b"".join(raw[y * stride + 1:(y + 1) * stride] for y in range(height))


class RuleTests(unittest.TestCase):
    def test_app_names_and_builtin_blocks(self):
        blocked = rules.blocked_set(["Proton Pass", "KeePass.exe", ""])
        for name in ("ProtonPass.exe", "keepass", "consent.exe", "LogonUI"):
            self.assertIn(rules.normalize_app(name), blocked)
        self.assertNotIn("", blocked)
        self.assertNotIn("notepad", blocked)

    def test_shortcuts(self):
        self.assertEqual(rules.resolve_shortcut(["ctrl", "S"]), ([0x11], ord("S")))
        self.assertEqual(rules.resolve_shortcut(["win"]), ([], 0x5B))
        for bad in (["ctrl", "nope"], ["a", "b"]):
            with self.assertRaises(ValueError):
                rules.resolve_shortcut(bad)
        for refused in (["win", "r"], ["shift", "cmd", "x"], ["alt", "ctrl", "backspace"], ["win", "v"], ["ctrl", "shift", "esc"]):
            self.assertIsNotNone(rules.refused_shortcut(*rules.resolve_shortcut(refused)))
        for allowed in (["win"], ["ctrl", "r"], ["ctrl", "backspace"]):
            self.assertIsNone(rules.refused_shortcut(*rules.resolve_shortcut(allowed)))

    def test_text_that_could_start_a_command_is_refused(self):
        for text in ("Notepad", "Paint 3D", "Rechner"):
            self.assertIsNone(rules.refused_launcher_text(text, dialog=False))
        for text in ("notes.txt", "Budget 2026-final.xlsx"):
            self.assertIsNone(rules.refused_launcher_text(text, dialog=True))
        for text in ("tool -x", "a/b", "a.exe", "PowerShell", "windows powershell", "x\n", " x", "", "a" * 101):
            self.assertIsNotNone(rules.refused_launcher_text(text, dialog=False), text)
        for text in ("tool -x", "C:\\x", "cmd.exe", "a\nb", "%x%", "run.bat", "Go.PS1", "a.vbs", "a.py", "a.js.txt", "a" * 99 + "!"):
            self.assertIsNotNone(rules.refused_launcher_text(text, dialog=True), text)
        started = time.perf_counter()
        rules.refused_launcher_text("a" * 99 + "!", dialog=True)
        self.assertLess(time.perf_counter() - started, 0.5)
        for keys, refused in ((["enter"], False), (["win"], False), (["ctrl", "v"], True), (["a"], True), (["backspace"], True), (["shift", "insert"], True)):
            self.assertEqual(rules.refused_launcher_shortcut(*rules.resolve_shortcut(keys)), refused)

    def test_only_visible_parts_of_blocked_windows_are_masked(self):
        cover = (20, 0, 100, 100)
        areas = rules.visible_blocked_areas([(cover, cover, False), ((0, 0, 100, 100), None, True)])
        self.assertEqual(areas, [(0, 0, 20, 100)])
        self.assertEqual(rules.visible_blocked_areas([(cover, None, False), ((0, 0, 50, 50), None, True)]), [(0, 0, 50, 50)])
        self.assertEqual(rules.visible_blocked_areas([((0, 0, 9, 9), (0, 0, 9, 9), False), ((2, 2, 5, 5), None, True)]), [])

    def test_png_and_unicode(self):
        data = rules.encode_png(bytes([1, 2, 3, 0, 4, 5, 6, 0]), 1, 2)
        self.assertEqual(png_pixels(data), (1, 2, bytes([3, 2, 1, 6, 5, 4])))
        self.assertEqual(rules.utf16_units("é😀"), [0xE9, 0xD83D, 0xDE00])


class DefaultOffTests(unittest.TestCase):
    def test_both_configs_ship_with_control_off(self):
        self.assertFalse(load_config(ROOT / "antitype-local.toml").hands_enabled)
        with mock.patch("antitype.config.sys.platform", "win32"):
            cfg = load_cloud_config(ROOT / "antitype.toml")
        self.assertFalse(cfg.windows_hands.enabled)
        self.assertIn("1Password", cfg.safety.blocked_apps)
        self.assertIn("powershell", rules.blocked_set([]))

    def test_local_config_matches_defaults_and_rejects_bad_values(self):
        shipped = load_config(ROOT / "antitype-local.toml")
        self.assertEqual(shipped.hands_blocked_apps, LocalConfig(ROOT).hands_blocked_apps)
        for bad in ({"hands_enabled": 1}, {"hands_model": "big-cloud"}, {"hands_max_steps": 0}, {"hands_blocked_apps": ("",)}):
            with self.assertRaises(ValueError):
                replace(shipped, **bad).validated()

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_command_refuses_while_off(self):
        run = subprocess.run([sys.executable, "-m", "antitype_local", "hands", "--task", "x"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("Computer control is off", run.stderr)


class FakeDesktop:
    display_size = (1280, 720)

    def __init__(self, error=None):
        self.calls, self.error, self.windows = [], error, []

    def target_window(self, *point):
        return self.windows.pop(0) if self.windows else (1, "notepad")

    def latest_screenshot(self, *, max_age_sec):
        return b"\x89PNG", "notepad"

    def _record(self, *call):
        self.calls.append(call)
        if self.error:
            raise self.error

    def click(self, x, y, **options): self._record("click", x, y, options)
    def type_text(self, text): self._record("type", text)
    def hotkey(self, keys): self._record("key", keys)
    def scroll(self, *args): self._record("scroll", *args)


class FakeBrain:
    def __init__(self, *steps): self.steps, self.requests = list(steps), []
    def ensure_local_model(self): pass
    def _request(self, route, payload, *, timeout):
        self.requests.append(payload)
        step = self.steps.pop(0)
        return {"message": {"content": step if isinstance(step, str) else json.dumps({"thought": "t", "x": 0, "y": 0, "text": "", **step})}}


@mock.patch("antitype_local.hands.time.sleep")
class LocalLoopTests(unittest.TestCase):
    def loop(self, desktop, *steps, approve=None, **options):
        brain = FakeBrain(*steps)
        return LocalHands(LocalConfig(ROOT), desktop, approve=approve, brain=brain, report=lambda _: None, **options), brain

    def test_scales_positions_and_finishes(self, _sleep):
        desktop = FakeDesktop()
        hands, brain = self.loop(desktop, {"action": "click", "x": 500, "y": 1000}, {"action": "key", "text": "Ctrl+S"}, {"action": "done", "text": "Saved."})
        result = hands.run("Save it")
        self.assertEqual((result.status, result.detail, result.steps), ("done", "Saved.", 3))
        self.assertEqual(desktop.calls, [("click", 640, 719, {}), ("key", ["ctrl", "s"])])
        self.assertIn("1. click at 50% across", brain.requests[1]["messages"][1]["content"])

    def test_declined_and_dry_run_do_nothing(self, _sleep):
        for options, status in (({"approve": lambda *_: False}, "stopped"), ({"dry_run": True}, "done")):
            desktop = FakeDesktop()
            hands, _ = self.loop(desktop, {"action": "click"}, **options)
            self.assertEqual(hands.run("x").status, status)
            self.assertEqual(desktop.calls, [])

    def test_step_is_skipped_if_the_window_changes_during_approval(self, _sleep):
        desktop, asked = FakeDesktop(), []
        desktop.windows = [(1, "notepad"), (2, "mail"), (2, "mail"), (2, "mail")]
        hands, _ = self.loop(desktop, *[{"action": "type", "text": "hi"}] * 2, {"action": "done"},
                             approve=lambda step, app: asked.append(app) or True)
        self.assertEqual(hands.run("x").status, "done")
        self.assertEqual((asked, desktop.calls), (["notepad", "mail"], [("type", "hi")]))

    def test_open_app_and_one_line_typing(self, _sleep):
        desktop = FakeDesktop()
        hands, _ = self.loop(desktop, {"action": "open_app", "text": "Notepad"}, {"action": "type", "text": "one\ntwo"}, {"action": "done"})
        hands.run("x")
        self.assertEqual(desktop.calls, [("key", ["win"]), ("type", "Notepad"), ("key", ["enter"]), ("type", "one")])

    def test_stop_refusal_and_repeats(self, _sleep):
        hands, _ = self.loop(FakeDesktop(DesktopHaltedError("stop")), {"action": "click"})
        self.assertEqual(hands.run("x").status, "stopped")
        hands, brain = self.loop(FakeDesktop(BlockedAppError("no")), {"action": "click"}, {"action": "fail"})
        self.assertEqual(hands.run("x").status, "failed")
        self.assertIn("was refused: no", brain.requests[1]["messages"][1]["content"])
        desktop = FakeDesktop()
        hands, _ = self.loop(desktop, *[{"action": "click", "x": 7}] * 3)
        self.assertIn("repeated", hands.run("x").detail)
        self.assertEqual(len(desktop.calls), 2)
        hands, _ = self.loop(FakeDesktop(), "nope", "{}", "[]")
        self.assertIn("unusable", hands.run("x").detail)

    def test_answers_are_read_strictly(self, _sleep):
        self.assertEqual(parse_step('{"action":"type","text":"hi"}'), Step("type", text="hi"))
        for bad in ('{"action":"click","x":1001,"y":0}', '{"action":"click","x":true,"y":0}', '{"action":"type","text":" "}', '{"action":"format"}', None):
            with self.assertRaises(ValueError):
                parse_step(bad)


# A window that writes down everything that happens to it.
TARGET = textwrap.dedent("""
    import ctypes, json, sys, tkinter as tk
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    out, x, y, color = sys.argv[1], *map(int, sys.argv[2:4]), sys.argv[4]
    root = tk.Tk(); root.geometry(f"400x300+{x}+{y}"); root.attributes("-topmost", True); root.configure(bg=color)
    entry = tk.Text(root, width=30, height=3); entry.pack(pady=20)
    pad = tk.Frame(root, width=300, height=120, bg="#00ff00"); pad.pack()
    seen = []
    for name in ("<Button-1>", "<ButtonRelease-1>", "<Double-Button-1>", "<Button-3>", "<MouseWheel>"):
        pad.bind(name, lambda e, n=name: seen.append([n, e.x, e.y, getattr(e, "delta", 0)]))
    root.bind("<Control-s>", lambda e: seen.append(["ctrl+s", 0, 0, 0]))
    def save():
        state = dict(text=entry.get("1.0", "end-1c"), seen=seen, entry=[entry.winfo_rootx(), entry.winfo_rooty()],
                     pad=[pad.winfo_rootx(), pad.winfo_rooty()], pointer=root.winfo_pointerxy())
        with open(out + ".tmp", "w", encoding="utf-8") as f: json.dump(state, f)
        import os
        try: os.replace(out + ".tmp", out)
        except OSError: pass
        root.after(50, save)
    root.after(300, save); root.after(100, root.focus_force); root.mainloop()
""")

STUCK = textwrap.dedent("""
    import ctypes, sys, time
    from antitype.hands.windows import WindowsDesktopController
    from antitype.hands.windows_killswitch import WindowsKillSwitch
    switch = WindowsKillSwitch(on_trigger=lambda: time.sleep(60))
    desktop = WindowsDesktopController(killswitch=switch)
    assert switch.start()
    desktop._press(0x10)  # hold Shift, then hang
    print("ready", flush=True); time.sleep(60)
""")


@unittest.skipUnless(LIVE, "moves the real mouse; set ANTITYPE_DESKTOP_TESTS=1 on a throwaway machine")
class LiveDesktopTests(unittest.TestCase):
    def setUp(self):
        from antitype.hands.windows import WindowsDesktopController
        from antitype.hands.windows_killswitch import WindowsKillSwitch
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.triggered = 0
        self.switch = WindowsKillSwitch(on_trigger=self._on_trigger)
        self.make = lambda *blocked: WindowsDesktopController(killswitch=self.switch, blocked_apps=list(blocked))
        self.desktop = self.make()
        self.assertTrue(self.switch.start())
        self.addCleanup(self.switch.stop)

    def _on_trigger(self):
        self.triggered += 1
        self.desktop.halt()

    def open_target(self, x=200, y=150, color="#ff0000", python=None):
        out = Path(self.folder.name) / f"target-{time.time_ns()}.json"
        process = subprocess.Popen([python or sys.executable, "-c", TARGET, str(out), str(x), str(y), color])
        self.addCleanup(lambda: (process.kill(), process.wait()))
        for _ in range(100):
            if out.exists():
                break
            time.sleep(0.1)
        time.sleep(0.7)

        def state():
            time.sleep(0.4)
            for _ in range(20):
                try:
                    return json.loads(out.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    time.sleep(0.05)
            self.fail("The target window stopped reporting.")
        return state

    def shown(self, x, y):
        """Screen pixels to screenshot pixels."""
        return (round(x * self.desktop._cap_w / self.desktop._screen_w), round(y * self.desktop._cap_h / self.desktop._screen_h))

    def close_start_menu(self):
        import ctypes
        if rules.normalize_app(self.desktop.active_app()) in rules.LAUNCHER_APPS:
            for flag in (0, 2):
                ctypes.windll.user32.keybd_event(0x1B, 0, flag, 0)
            time.sleep(1)

    def press_stop(self):
        import ctypes
        for flag in (0, 2):
            for key in (0x11, 0x12, 0x08):
                ctypes.windll.user32.keybd_event(key, 0, flag, 0)

    def test_mouse_lands_and_keyboard_types(self):
        state = self.open_target()
        start = state()
        px, py = start["pad"][0] + 100, start["pad"][1] + 60
        self.desktop.click(*self.shown(px, py))
        clicked = state()
        self.assertEqual([e[0] for e in clicked["seen"]], ["<Button-1>", "<ButtonRelease-1>"])
        self.assertLessEqual(abs(clicked["seen"][0][1] - 100), 2)
        self.assertLessEqual(abs(clicked["seen"][0][2] - 60), 2)
        self.desktop.click(double=True)
        self.desktop.click(button="right")
        self.desktop.scroll(dy=2)
        names = [e[0] for e in state()["seen"]]
        for name in ("<Double-Button-1>", "<Button-3>", "<MouseWheel>"):
            self.assertIn(name, names)
        self.desktop.click(*self.shown(start["entry"][0] + 40, start["entry"][1] + 20))
        self.desktop.type_text("Hello, Zoë €5\nline 2")
        self.assertEqual(state()["text"], "Hello, Zoë €5\nline 2")
        self.desktop.hotkey(["ctrl", "s"])
        self.assertIn("ctrl+s", [e[0] for e in state()["seen"]])
        self.desktop.hotkey(["left"])
        self.desktop.hotkey(["backspace"])
        self.assertEqual(state()["text"], "Hello, Zoë €5\nline2")
        with self.assertRaises(BlockedActionError):
            self.desktop.hotkey(["win", "r"])

    def test_screenshot_shows_the_window_and_zoom_is_sharp(self):
        state = self.open_target()
        x, y = state()["pad"]
        data, _scale = self.desktop.screenshot()
        width, height, pixels = png_pixels(data)
        self.assertEqual((width, height), self.desktop.display_size)
        cx, cy = self.shown(x + 100, y + 60)
        self.assertEqual(tuple(pixels[(cy * width + cx) * 3:][:3]), (0, 255, 0))
        a, b = self.shown(x + 20, y + 20), self.shown(x + 80, y + 80)
        _, _, zoomed = png_pixels(self.desktop.screenshot_crop(*a, *b))
        self.assertEqual(set(zoomed[1::3]), {255})

    def test_blocked_app_in_front_is_refused(self):
        self.open_target()
        name = Path(sys.executable).stem
        desktop = self.make(name)
        for action in (desktop.screenshot, desktop.click, lambda: desktop.type_text("x"), lambda: desktop.hotkey(["enter"]), lambda: desktop.move(5, 5), lambda: desktop.screenshot_crop(0, 0, 9, 9)):
            with self.assertRaises(BlockedAppError):
                action()

    def test_blocked_app_behind_is_blacked_out_and_not_clickable(self):
        # The same Python under another name stands in for a password manager.
        import shutil
        other = Path(sys.executable).with_name("SecretVault.exe")
        shutil.copy(sys.executable, other)
        self.addCleanup(lambda: other.unlink(missing_ok=True))
        behind = self.open_target(x=500, y=150, color="#ff0000", python=other)
        front = self.open_target(x=20, y=300)
        fx, fy = front()["pad"]
        self.desktop.click(*self.shown(fx + 100, fy + 60))  # bring it to the front
        px, py = behind()["pad"]
        point = self.shown(px + 100, py + 60)
        self.assertIn(b"\x00\xff\x00", png_pixels(self.desktop.screenshot()[0])[2])
        desktop = self.make("Secret Vault")
        width, _, pixels = png_pixels(desktop.screenshot()[0])
        self.assertEqual(tuple(pixels[(point[1] * width + point[0]) * 3:][:3]), (0, 0, 0))
        with self.assertRaises(BlockedAppError):
            desktop.click(*point)
        self.assertEqual(behind()["seen"], [])

    def test_stop_keys_halt_typing_midway(self):
        import threading
        state = self.open_target()
        x, y = state()["entry"]
        self.desktop.click(*self.shown(x + 40, y + 20))
        threading.Timer(0.5, self.press_stop).start()
        with self.assertRaises(DesktopHaltedError):
            self.desktop.type_text("a" * 2000)
        time.sleep(0.5)
        self.assertEqual(self.triggered, 1)
        self.assertLess(len(state()["text"]), 1000)
        for action in (self.desktop.click, self.desktop.screenshot):
            with self.assertRaises(DesktopHaltedError):
                action()

    def test_stop_works_while_the_program_holds_keys(self):
        import ctypes
        self.open_target()
        self.desktop._press(0x10)
        self.press_stop()
        time.sleep(0.5)
        self.assertTrue(self.desktop.is_halted)
        self.assertFalse(ctypes.windll.user32.GetAsyncKeyState(0x10) & 0x8000)

    def test_losing_the_watchdog_halts_input(self):
        self.open_target()
        self.switch._process.kill()
        self.switch._process.wait()
        with self.assertRaises(DesktopHaltedError):
            self.desktop.click()

    def test_a_stuck_program_is_ended_and_its_keys_released(self):
        import ctypes
        self.switch.stop()
        process = subprocess.Popen([sys.executable, "-c", STUCK], cwd=ROOT, stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline().strip(), "ready")
        self.assertTrue(ctypes.windll.user32.GetAsyncKeyState(0x10) & 0x8000)
        self.press_stop()
        self.assertEqual(process.wait(timeout=8), 1)
        time.sleep(0.5)
        self.assertFalse(ctypes.windll.user32.GetAsyncKeyState(0x10) & 0x8000)
        process.stdout.close()

    def test_consoles_are_blocked_whatever_runs_in_them(self):
        code = "import time; print('ready'); time.sleep(60)"
        process = subprocess.Popen(["conhost.exe", sys.executable, "-c", code])
        self.addCleanup(lambda: (process.kill(), process.wait()))
        time.sleep(3)
        import ctypes
        user32 = ctypes.windll.user32
        user32.FindWindowW.restype = ctypes.c_void_p
        window = user32.FindWindowW("ConsoleWindowClass", None)
        self.assertTrue(window)
        self.assertTrue(self.desktop._is_blocked(window, "python"))

    def test_start_menu_opens_apps_but_takes_no_commands(self):
        self.open_target()
        self.desktop.hotkey(["win"])
        self.addCleanup(self.close_start_menu)
        time.sleep(2)
        self.assertIn(rules.normalize_app(self.desktop.active_app()), rules.LAUNCHER_APPS)
        for action in (lambda: self.desktop.type_text("notepad -x"), lambda: self.desktop.type_text("cmd"),
                       lambda: self.desktop.hotkey(["ctrl", "v"]), lambda: self.desktop.hotkey(["a"])):
            with self.assertRaises(BlockedActionError):
                action()
        self.desktop.hotkey(["escape"])
        time.sleep(1)
        self.addCleanup(lambda: subprocess.run(["taskkill", "/f", "/im", "notepad.exe"], capture_output=True))
        LocalHands(LocalConfig(ROOT), self.desktop, approve=None, brain=FakeBrain())._open_app("Notepad")
        self.assertEqual(self.desktop.active_app().lower(), "notepad")
        self.desktop.type_text("any text -x /y")

    def test_second_switch_cannot_arm(self):
        from antitype.hands.windows_killswitch import WindowsKillSwitch
        second = WindowsKillSwitch(on_trigger=lambda: None)
        self.assertFalse(second.start())
        self.assertFalse(second.armed)

    def test_approval_window_returns_focus(self):
        import ctypes, threading
        from antitype_local.hands import ask_in_window
        self.open_target()
        user32 = ctypes.windll.user32
        user32.FindWindowW.restype = user32.GetForegroundWindow.restype = ctypes.c_void_p
        before = user32.GetForegroundWindow()

        def answer():
            box = user32.FindWindowW("#32770", "Antitype")
            user32.PostMessageW(ctypes.c_void_p(box), 0x0111, 6, 0)
        threading.Timer(1.0, answer).start()
        self.assertTrue(ask_in_window(Step("type", text="hi", thought="test"), "python"))
        self.assertEqual(user32.GetForegroundWindow(), before)


if __name__ == "__main__":
    unittest.main()
