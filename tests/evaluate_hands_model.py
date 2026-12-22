"""Score how well a local vision model drives the Windows desktop on small, checkable tasks.

This moves the mouse and types without asking. Run it only on a throwaway machine, with
ANTITYPE_DESKTOP_TESTS=1 and Ollama running:
    python tests/evaluate_hands_model.py --model qwen3-vl:8b-instruct
"""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FORM = textwrap.dedent("""
    import json, sys, tkinter as tk
    from tkinter import ttk
    root = tk.Tk(); root.title("Guest list"); root.geometry("620x420+180+120")
    state = dict(name="", email="", vip=False, size="", saved=False, cancelled=False, page=1)
    def flush():
        with open(sys.argv[1], "w", encoding="utf-8") as f: json.dump(state, f)
    page = tk.Frame(root); page.pack(fill="both", expand=True, padx=20, pady=20)
    name, email = tk.Entry(page, width=40), tk.Entry(page, width=40)
    vip = tk.BooleanVar(); size = tk.StringVar(value="Small")
    for row, (label, field) in enumerate((("Name", name), ("Email", email))):
        tk.Label(page, text=label).grid(row=row, column=0, pady=10); field.grid(row=row, column=1)
    tk.Checkbutton(page, text="VIP guest", variable=vip).grid(row=2, column=1, sticky="w", pady=8)
    for i, option in enumerate(("Small", "Medium", "Large")):
        tk.Radiobutton(page, text=option, variable=size, value=option).grid(row=3 + i, column=1, sticky="w")
    status = tk.Label(page, text="Not saved"); status.grid(row=7, column=1, pady=10)
    def save():
        state.update(name=name.get(), email=email.get(), vip=vip.get(), size=size.get(), saved=True); status.config(text="Saved"); flush()
    def cancel(): state.update(cancelled=True); status.config(text="Cancelled"); flush()
    tk.Button(page, text="Cancel", width=12, command=cancel).grid(row=6, column=0, pady=10)
    tk.Button(page, text="Save", width=12, command=save).grid(row=6, column=1, pady=10)
    flush(); root.after(100, root.focus_force); root.mainloop()
""")
NOTEPAD_TEXT = "Milk, eggs, bread"
TASKS = {
    "press one button": ("Click the Save button in the Guest list window.", lambda s: s["saved"] and not s["cancelled"]),
    "fill one field": ("Type Maria Lopez in the Name field of the Guest list window, then click Save.",
                       lambda s: s["saved"] and s["name"].strip() == "Maria Lopez"),
    "fill the whole form": ("In the Guest list window, enter the name Sam Reed and the email sam@example.com, tick VIP guest, choose Large, and click Save.",
                            lambda s: s["saved"] and s["name"].strip() == "Sam Reed" and s["email"].strip() == "sam@example.com" and s["vip"] and s["size"] == "Large"),
    "open an app and write": (f"Open Notepad from the Start menu and type this into it: {NOTEPAD_TEXT}", None),
}


def minimize_consoles():
    """Consoles are blocked apps, so they would black out much of the screen."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowExW.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    for kind in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"):
        window = None
        while window := user32.FindWindowExW(None, window, kind, None):
            user32.ShowWindow(window, 6)


def notepad_text():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = user32.FindWindowExW.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPWSTR]
    window = user32.FindWindowW("Notepad", None)
    edit = window and (user32.FindWindowExW(window, None, "Edit", None) or user32.FindWindowExW(window, None, "RichEditD2DPT", None))
    if not edit:
        return None
    buffer = ctypes.create_unicode_buffer(4096)
    user32.SendMessageW(edit, 0x000D, 4096, buffer)
    return buffer.value


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=900)
    args = parser.parse_args()
    if sys.platform != "win32" or os.environ.get("ANTITYPE_DESKTOP_TESTS") != "1":
        raise SystemExit("This drives the real mouse. Set ANTITYPE_DESKTOP_TESTS=1 on a throwaway Windows machine.")
    from antitype.hands.windows import WindowsDesktopController
    from antitype.hands.windows_killswitch import WindowsKillSwitch
    from antitype_local.config import load_config
    from antitype_local.hands import LocalHands

    cfg = replace(load_config(ROOT / "antitype-local.toml"), hands_enabled=True, hands_model=args.model, hands_max_steps=14, keep_alive=300)
    switch = WindowsKillSwitch(on_trigger=lambda: desktop.halt())
    desktop = WindowsDesktopController(blocked_apps=list(cfg.hands_blocked_apps), killswitch=switch)
    if not switch.start():
        raise SystemExit("Could not arm the emergency stop.")
    minimize_consoles()
    results = []
    with tempfile.TemporaryDirectory() as folder:
        for name, (task, check) in TASKS.items():
            for attempt in range(args.repeat):
                out = Path(folder) / f"{len(results)}.json"
                process = subprocess.Popen([sys.executable, "-c", FORM, str(out)])
                time.sleep(3)
                print(f"\n== {name}", flush=True)
                run = LocalHands(cfg, desktop, approve=None, timeout=args.timeout, report=lambda line: print(line, flush=True)).run(task)
                time.sleep(0.5)
                if check:
                    passed = bool(check(json.loads(out.read_text(encoding="utf-8"))))
                else:
                    passed = (notepad_text() or "").strip() == NOTEPAD_TEXT
                    subprocess.run(["taskkill", "/f", "/im", "notepad.exe"], capture_output=True)
                process.kill()
                results.append({"task": name, "passed": passed, "model_said": run.status, "steps": run.steps, "seconds_per_decision": run.seconds_per_decision})
                print(json.dumps(results[-1]), run.detail, flush=True)
    switch.stop()
    print(f"\n{args.model}: {sum(r['passed'] for r in results)} of {len(results)} tasks passed")
    print(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
