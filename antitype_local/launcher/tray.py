"""The tray icon. Controller holds the behaviour; run_tray() draws it with pystray."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import threading
import time
import webbrowser

from ..web_settings import clear_overrides, overrides
from .components import Component, load_components, serve_arguments, voice_choices
from .install import read_config
from .session import Session
from .state import LauncherError, settings_file, show_request, stop_request

LOG = logging.getLogger(__name__)
COLOURS = {"ready": "#35c98a", "starting": "#f0b429", "stopped": "#8a93a3", "problem": "#e5534b"}
LABELS = {"ready": "Antitype is running", "starting": "Antitype is starting...", "stopped": "Antitype is stopped",
          "problem": "Antitype has stopped working"}


def icon_image(state: str):
    """A small robot face; its eyes show the state."""
    from PIL import Image, ImageDraw
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    colour = COLOURS[state]
    draw.line((32, 4, 32, 16), fill="#dfe6f0", width=4)
    draw.ellipse((27, 1, 37, 11), fill=colour)
    draw.rounded_rectangle((4, 14, 60, 60), radius=14, fill="#1d2636", outline="#dfe6f0", width=4)
    for left in (16, 38):
        draw.ellipse((left, 27, left + 10, 37), fill=colour)
    draw.line((22, 48, 42, 48), fill="#dfe6f0", width=4)
    return image


class Controller:
    def __init__(self, root: Path, changed=lambda: None, notify=lambda text: None,
                 announce=lambda text: None, session_type=Session):
        self.root = root
        self.settings = settings_file(root)
        self.components = load_components(root)
        self.cfg = read_config(root)
        self.state = "stopped"
        self.session: Session | None = None
        self._changed, self._notify, self._announce, self._session_type = changed, notify, announce, session_type
        self._busy = threading.Lock()
        self.closing = threading.Event()

    def _set(self, state: str) -> None:
        self.state = state
        self._changed()

    def start(self, show: bool = True) -> None:
        with self._busy:
            if self.closing.is_set():
                return
            if self.session is None or not self.session.alive():
                self._stop()
                self._set("starting")
                try:
                    # Read again, so edits to the settings file count.
                    self.cfg = read_config(self.root)
                    session = self._session_type(self.root, self.cfg, serve_arguments(self.cfg, self.components, self.settings.read()))
                    session.start()
                except (LauncherError, OSError) as exc:
                    LOG.error("Start failed: %s", exc)
                    self._set("problem")
                    self._notify(str(exc))
                    return
                self.session = session
                self._set("ready")
                chosen = self.settings.read()
                for component in self.components:
                    text = session.announcement(component.announce) if component.announce and component.enabled(chosen) else ""
                    if text:
                        self._announce(f"{component.title}\n\n{text}")
            url = self.session.url
        if show:
            webbrowser.open(url)

    def _stop(self) -> None:
        session, self.session = self.session, None
        if session:
            session.stop()

    def stop(self) -> None:
        with self._busy:
            self._stop()
            self._set("stopped")

    def close(self) -> None:
        self.closing.set()
        self.stop()

    def _apply(self, **values) -> None:
        self.settings.update(**values)
        self._changed()
        if self.session:
            self.stop()
            self._notify("Restarting with the new setting. Reload the page when the icon turns green.")
            self.start(show=False)

    def choose_voice(self, voice: str) -> None:
        clear_overrides(self.cfg, {"voice_provider"})
        self._apply(voice=voice)

    def switch_extra(self, component: Component, on: bool) -> None:
        if component.name in ("face", "live-captions"):
            clear_overrides(self.cfg, {"face_enabled" if component.name == "face" else "preview_provider"})
        self._apply(extras={**self.settings.read().get("extras", {}), component.name: on})
        if on and self.state == "problem":
            # start() has already shown the reason. Go back to what worked.
            self._apply(extras={**self.settings.read().get("extras", {}), component.name: False})
            self.start(show=False)

    def voice(self) -> str:
        return overrides(self.cfg).get("voice_provider", self.settings.read().get("voice", "auto"))

    def extra_enabled(self, component: Component) -> bool:
        saved = overrides(self.cfg)
        if component.name == "face" and "face_enabled" in saved:
            return saved["face_enabled"]
        if component.name == "live-captions" and "preview_provider" in saved:
            return saved["preview_provider"] == "sherpa"
        return component.enabled(self.settings.read())

    def voices(self) -> list[tuple[str, str]]:
        return [("auto", "Best available"), *((c.voice, c.title) for c in voice_choices(self.components, self.cfg)),
                ("system", "Windows voice"), ("off", "No voice, text only")]

    def watch(self) -> None:
        """Notice a crash, a second double-click, and `Antitype.cmd stop`."""
        request, show = stop_request(self.root), show_request(self.root)
        while not self.closing.wait(1):
            if request.exists():
                request.unlink(missing_ok=True)
                self.close()
                return
            if show.exists():
                show.unlink(missing_ok=True)
                threading.Thread(target=self.start, daemon=True).start()
            if self._busy.acquire(blocking=False):
                try:
                    if self.session and not self.session.alive():
                        self._stop()
                        self._set("problem")
                        self._notify("Antitype stopped unexpectedly. Choose Start to try again, or open the log folder for details.")
                finally:
                    self._busy.release()


def run_tray(root: Path, show: bool = True) -> None:
    import pystray
    from pystray import Menu, MenuItem as Item
    from . import shell

    stop_request(root).unlink(missing_ok=True)
    show_request(root).unlink(missing_ok=True)

    def changed():
        icon.icon = icon_image(control.state)
        icon.title = LABELS[control.state]
        icon.update_menu()

    def notify(text):
        try:
            icon.notify(text[:250], "Antitype")
        except Exception:  # A missed balloon must not stop the app.
            LOG.exception("Notification failed")

    def announce(text):
        # Ctrl+C copies the text of a Windows message box.
        threading.Thread(target=shell.message, args=(text + "\n\nPress Ctrl+C to copy this.",), daemon=True).start()

    control = Controller(root, lambda: changed(), notify, announce)

    def later(work, *arguments):
        """Keep the menu responsive: starting can take a minute."""
        def guarded():
            try:
                work(*arguments)
            except Exception as exc:
                LOG.exception("Menu action failed")
                notify(str(exc))
        threading.Thread(target=guarded, daemon=True).start()

    def leave_for(*arguments):
        # Setup and updates replace files that this process has open.
        shell.open_console(root, *arguments)

    def extra_clicked(component):
        if not component.installed(control.cfg):
            if component.sensitive and not shell.message(f"{component.title}\n\n{component.warning}\n\nInstall it? It stays off until you switch it on.", question=True):
                return
            leave_for("setup", "--with", component.name)
            return
        missing = component.missing_user_files(control.cfg)
        on = not control.extra_enabled(component)
        if on and missing:
            shell.message(f"{component.title} still needs:\n\n" + "\n".join(map(str, missing)))
            return
        if on and component.sensitive and not shell.message(f"{component.title}\n\n{component.warning}\n\nSwitch it on?", question=True):
            return
        control.switch_extra(component, on)

    def voice_clicked(name):
        for component in control.components:
            missing = component.missing_user_files(control.cfg) if component.voice == name else []
            if missing:
                shell.message(f"{component.title} still needs:\n\n" + "\n".join(map(str, missing)))
                return
        control.choose_voice(name)

    def startup_clicked():
        link = shell.startup_shortcut()
        if link.exists():
            link.unlink()
        else:
            shell.make_shortcut(root, "Startup", "-m antitype_local.launcher tray --quiet")
        changed()

    def action(work, value):
        # pystray counts a function's parameters, so a default argument won't do.
        return lambda: later(work, value)

    def voice_items():
        for name, title in control.voices():
            yield Item(title, action(voice_clicked, name), radio=True,
                       checked=lambda _, n=name: control.voice() == n)

    def extra_items():
        for component in control.components:
            installed = component.installed(control.cfg)
            if installed and not component.serve_args:
                continue  # Nothing to switch: it is a voice, or it works by itself.
            title = component.title if installed else f"Install: {component.title}"
            yield Item(title, action(extra_clicked, component),
                       checked=(lambda _, c=component: control.extra_enabled(c)) if installed else None)

    def running(_):
        return control.state == "ready"

    menu = Menu(
        Item(lambda _: LABELS[control.state], None, enabled=False),
        Item("Open Antitype", lambda: later(control.start), default=True, enabled=lambda _: control.state != "starting"),
        Item("Stop", lambda: later(control.stop), visible=running),
        Item("Start", lambda: later(control.start), visible=lambda _: control.state in ("stopped", "problem")),
        Menu.SEPARATOR,
        Item("Voice", Menu(voice_items)),
        Item("Extras", Menu(extra_items)),
        Item("Start with Windows", lambda: later(startup_clicked), checked=lambda _: shell.startup_shortcut().exists()),
        Menu.SEPARATOR,
        Item("Check for updates", lambda: later(leave_for, "update")),
        Item("Open log folder", lambda: later(os.startfile, root / "data" / "logs")),
        Item("Quit", lambda: later(control.close)),
    )
    icon = pystray.Icon("Antitype", icon_image("stopped"), LABELS["stopped"], menu)

    def begin(_):
        icon.visible = True

        def watch():
            control.watch()
            icon.stop()
        threading.Thread(target=watch, daemon=True).start()
        later(control.start, show)

    try:
        icon.run(begin)
    finally:
        control.close()


def request_stop(root: Path, running, timeout: float = 150) -> None:
    """Ask a running tray icon to close, and wait until it has."""
    if not running(root):
        return
    stop_request(root).touch()
    deadline = time.monotonic() + timeout
    while running(root):
        if time.monotonic() > deadline:
            raise LauncherError("Antitype is still running. Right-click its icon near the clock, choose Quit, then try again.")
        time.sleep(0.5)
