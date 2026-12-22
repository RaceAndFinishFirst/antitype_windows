import base64, subprocess, sys, time
sys.path.insert(0, ".")
from antitype.hands.windows import WindowsDesktopController
from antitype.hands.windows_killswitch import WindowsKillSwitch
w = subprocess.Popen([sys.executable, "-c", "import tkinter as t; r=t.Tk(); r.after(200, r.focus_force); r.mainloop()"]); time.sleep(3)
k = WindowsKillSwitch(on_trigger=lambda: None); d = WindowsDesktopController(killswitch=k, max_width=800); assert k.start()
def shot(n):
    print(f"@@{n}|{d.active_app()}|{base64.b64encode(d.screenshot()[0]).decode()}", flush=True)
d.hotkey(["win"]); time.sleep(2); shot("a-win")
d.type_text("Notepad"); time.sleep(2); shot("a-typed2s"); time.sleep(6); shot("a-typed8s")
d.hotkey(["enter"]); time.sleep(3); shot("a-enter")
d.hotkey(["escape"]); time.sleep(1); d.hotkey(["escape"]); time.sleep(1); shot("b-esc")
d.hotkey(["win"]); time.sleep(2)
d._launcher_kind = lambda *a: None
d.type_text("Notepad"); time.sleep(4); shot("b-plain"); d.hotkey(["enter"]); time.sleep(3); shot("b-enter")
k.stop()
w.kill()
