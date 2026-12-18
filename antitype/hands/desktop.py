"""Native macOS DesktopController via Quartz CGEvent, AppKit, and screencapture."""

from __future__ import annotations

import logging
from pathlib import Path
import subprocess
import tempfile
import threading
import time

import AppKit
import ApplicationServices
import Quartz

logger = logging.getLogger(__name__)


class DesktopHaltedError(RuntimeError):
    """Raised when the emergency kill-switch has halted desktop input."""


class BlockedAppError(RuntimeError):
    """Raised when the frontmost macOS app is in safety.blocked_apps."""


# macOS US virtual keycodes for common keys
_KEYCODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28,
    "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36,
    "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43,
    "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50,
    "backspace": 51, "delete": 51, "escape": 53, "esc": 53,
    "f5": 96, "f6": 97, "f7": 98, "f3": 99, "f8": 100, "f9": 101, "f11": 103,
    "f10": 109, "f12": 111, "home": 115, "page_up": 116, "pageup": 116,
    "forward_delete": 117, "f4": 118, "end": 119, "f2": 120,
    "page_down": 121, "pagedown": 121, "f1": 122,
    "left": 123, "right": 124, "down": 125, "up": 126,
}

_MODIFIER_FLAGS: dict[str, int] = {
    "cmd": Quartz.kCGEventFlagMaskCommand,
    "command": Quartz.kCGEventFlagMaskCommand,
    "super": Quartz.kCGEventFlagMaskCommand,
    "super_l": Quartz.kCGEventFlagMaskCommand,
    "super_r": Quartz.kCGEventFlagMaskCommand,
    "meta": Quartz.kCGEventFlagMaskCommand,
    "meta_l": Quartz.kCGEventFlagMaskCommand,
    "meta_r": Quartz.kCGEventFlagMaskCommand,
    "ctrl": Quartz.kCGEventFlagMaskControl,
    "control": Quartz.kCGEventFlagMaskControl,
    "control_l": Quartz.kCGEventFlagMaskControl,
    "control_r": Quartz.kCGEventFlagMaskControl,
    "alt": Quartz.kCGEventFlagMaskAlternate,
    "alt_l": Quartz.kCGEventFlagMaskAlternate,
    "alt_r": Quartz.kCGEventFlagMaskAlternate,
    "option": Quartz.kCGEventFlagMaskAlternate,
    "shift": Quartz.kCGEventFlagMaskShift,
    "shift_l": Quartz.kCGEventFlagMaskShift,
    "shift_r": Quartz.kCGEventFlagMaskShift,
}


class MacDesktopController:
    """Drives the host macOS desktop directly with Retina coordinate normalization and safety guards."""

    def __init__(
        self,
        *,
        blocked_apps: list[str] | None = None,
        max_width: int = 1280,
    ) -> None:
        self._blocked_apps = {a.strip().lower() for a in (blocked_apps or []) if a.strip()}
        self._max_width = max_width
        self._halted = threading.Event()
        self._last_screenshot_bytes: bytes | None = None
        self._event_source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)

        screen = AppKit.NSScreen.mainScreen()
        frame = screen.frame().size
        self._screen_w = float(frame.width)
        self._screen_h = float(frame.height)
        self._backing_scale = float(screen.backingScaleFactor())

        # Initialized to logical size (scaled down to max_width); updated on every screenshot
        if self._screen_w > self._max_width:
            ratio = self._max_width / self._screen_w
            self._cap_w = int(round(self._screen_w * ratio))
            self._cap_h = int(round(self._screen_h * ratio))
        else:
            self._cap_w = int(round(self._screen_w))
            self._cap_h = int(round(self._screen_h))

    @staticmethod
    def permission_status() -> dict[str, bool]:
        return {
            "accessibility": bool(ApplicationServices.AXIsProcessTrusted()),
            "screen_recording": bool(Quartz.CGPreflightScreenCaptureAccess()),
        }

    @property
    def is_halted(self) -> bool:
        return self._halted.is_set()

    @property
    def display_size(self) -> tuple[int, int]:
        return (self._cap_w, self._cap_h)

    @property
    def backing_scale(self) -> float:
        return self._backing_scale

    def halt(self) -> None:
        self._halted.set()

    def active_app(self) -> str:
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return str(app.localizedName()) if app is not None else ""

    def _guard(self) -> None:
        if self._halted.is_set():
            raise DesktopHaltedError("Desktop input halted by emergency kill-switch.")
        front = self.active_app()
        if front.strip().lower() in self._blocked_apps:
            raise BlockedAppError(
                f"Blocked app {front!r} is frontmost; refusing desktop input."
            )

    def _to_logical(self, x: int, y: int) -> tuple[float, float]:
        lx = max(0.0, min(self._screen_w - 1.0, float(x) * self._screen_w / max(1, self._cap_w)))
        ly = max(0.0, min(self._screen_h - 1.0, float(y) * self._screen_h / max(1, self._cap_h)))
        return (lx, ly)

    def screenshot(self) -> tuple[bytes, float]:
        if self._halted.is_set():
            raise DesktopHaltedError("Desktop input halted by emergency kill-switch.")
        with tempfile.TemporaryDirectory(prefix="antitype_cap_") as tmpdir:
            out_path = Path(tmpdir) / "screen.jpg"
            proc = subprocess.run(
                ["/usr/sbin/screencapture", "-x", "-C", "-t", "jpg", str(out_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0 or not out_path.is_file():
                raise RuntimeError(
                    f"screencapture failed (rc={proc.returncode}): {proc.stderr.strip()}. "
                    "Grant Screen Recording permission in System Settings -> Privacy & Security."
                )

            # Resize so longest edge <= max_width for fast Claude vision + exact coord mapping
            subprocess.run(
                ["/usr/bin/sips", "-Z", str(self._max_width), str(out_path)],
                capture_output=True,
                check=False,
            )
            dims = subprocess.run(
                ["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", str(out_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            for line in dims.stdout.splitlines():
                if "pixelWidth:" in line:
                    self._cap_w = int(line.split(":", 1)[1].strip())
                elif "pixelHeight:" in line:
                    self._cap_h = int(line.split(":", 1)[1].strip())

            data = out_path.read_bytes()
            self._last_screenshot_bytes = data
            return (data, self._backing_scale)

    def cursor_position(self) -> tuple[int, int]:
        pt = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        cx = int(round(float(pt.x) * self._cap_w / max(1.0, self._screen_w)))
        cy = int(round(float(pt.y) * self._cap_h / max(1.0, self._screen_h)))
        return (cx, cy)

    def screenshot_crop(self, x0: int, y0: int, x1: int, y1: int) -> bytes:
        if self._last_screenshot_bytes is None:
            self.screenshot()
        assert self._last_screenshot_bytes is not None
        ns_data = AppKit.NSData.dataWithBytes_length_(
            self._last_screenshot_bytes, len(self._last_screenshot_bytes)
        )
        src = Quartz.CGImageSourceCreateWithData(ns_data, None)
        cg_img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
        img_w = Quartz.CGImageGetWidth(cg_img)
        img_h = Quartz.CGImageGetHeight(cg_img)
        rx0 = max(0, min(img_w - 1, int(x0)))
        ry0 = max(0, min(img_h - 1, int(y0)))
        rx1 = max(rx0 + 1, min(img_w, int(x1)))
        ry1 = max(ry0 + 1, min(img_h, int(y1)))
        rect = Quartz.CGRectMake(rx0, ry0, rx1 - rx0, ry1 - ry0)
        cropped = Quartz.CGImageCreateWithImageInRect(cg_img, rect)
        rep = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(cropped)
        jpg = rep.representationUsingType_properties_(
            AppKit.NSBitmapImageFileTypeJPEG, {AppKit.NSImageCompressionFactor: 0.85}
        )
        return bytes(jpg)

    def move(self, x: int, y: int) -> None:
        self._guard()
        pt = self._to_logical(x, y)
        ev = Quartz.CGEventCreateMouseEvent(
            self._event_source, Quartz.kCGEventMouseMoved, pt, Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def mouse_down(self, x: int | None = None, y: int | None = None) -> None:
        self._guard()
        if x is None or y is None:
            x, y = self.cursor_position()
        pt = self._to_logical(x, y)
        ev = Quartz.CGEventCreateMouseEvent(
            self._event_source, Quartz.kCGEventLeftMouseDown, pt, Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def mouse_up(self, x: int | None = None, y: int | None = None) -> None:
        self._guard()
        if x is None or y is None:
            x, y = self.cursor_position()
        pt = self._to_logical(x, y)
        ev = Quartz.CGEventCreateMouseEvent(
            self._event_source, Quartz.kCGEventLeftMouseUp, pt, Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def click(
        self,
        x: int | None = None,
        y: int | None = None,
        *,
        button: str = "left",
        double: bool = False,
        clicks: int = 1,
    ) -> None:
        self._guard()
        if x is None or y is None:
            x, y = self.cursor_position()
        pt = self._to_logical(x, y)
        btn = button.lower()
        if btn == "right":
            down_t, up_t, cg_btn = (
                Quartz.kCGEventRightMouseDown,
                Quartz.kCGEventRightMouseUp,
                Quartz.kCGMouseButtonRight,
            )
        elif btn == "middle":
            down_t, up_t, cg_btn = (
                Quartz.kCGEventOtherMouseDown,
                Quartz.kCGEventOtherMouseUp,
                Quartz.kCGMouseButtonCenter,
            )
        else:
            down_t, up_t, cg_btn = (
                Quartz.kCGEventLeftMouseDown,
                Quartz.kCGEventLeftMouseUp,
                Quartz.kCGMouseButtonLeft,
            )

        self.move(x, y)
        time.sleep(0.02)
        count = 2 if double else max(1, clicks)
        for i in range(1, count + 1):
            self._guard()
            ev_down = Quartz.CGEventCreateMouseEvent(self._event_source, down_t, pt, cg_btn)
            ev_up = Quartz.CGEventCreateMouseEvent(self._event_source, up_t, pt, cg_btn)
            if count > 1:
                Quartz.CGEventSetIntegerValueField(ev_down, Quartz.kCGMouseEventClickState, i)
                Quartz.CGEventSetIntegerValueField(ev_up, Quartz.kCGMouseEventClickState, i)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_down)
            time.sleep(0.015)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_up)
            if i < count:
                time.sleep(0.03)

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self._guard()
        p1 = self._to_logical(x1, y1)
        p2 = self._to_logical(x2, y2)
        self.move(x1, y1)
        time.sleep(0.02)
        ev_down = Quartz.CGEventCreateMouseEvent(
            self._event_source, Quartz.kCGEventLeftMouseDown, p1, Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_down)
        time.sleep(0.03)
        ev_drag = Quartz.CGEventCreateMouseEvent(
            self._event_source, Quartz.kCGEventLeftMouseDragged, p2, Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_drag)
        time.sleep(0.03)
        ev_up = Quartz.CGEventCreateMouseEvent(
            self._event_source, Quartz.kCGEventLeftMouseUp, p2, Quartz.kCGMouseButtonLeft
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_up)

    def type_text(self, text: str) -> None:
        """Type Unicode text layout-independently (works on German QWERTZ, US QWERTY, umlauts)."""
        self._guard()
        for ch in text:
            self._guard()
            if ch == "\n":
                self.hotkey(["return"])
                continue
            if ch == "\t":
                self.hotkey(["tab"])
                continue
            ev_down = Quartz.CGEventCreateKeyboardEvent(self._event_source, 0, True)
            ev_up = Quartz.CGEventCreateKeyboardEvent(self._event_source, 0, False)
            Quartz.CGEventSetFlags(ev_down, 0)
            Quartz.CGEventSetFlags(ev_up, 0)
            Quartz.CGEventKeyboardSetUnicodeString(ev_down, len(ch), ch)
            Quartz.CGEventKeyboardSetUnicodeString(ev_up, len(ch), ch)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_down)
            time.sleep(0.008)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_up)
            time.sleep(0.015)

    def hotkey(self, keys: list[str]) -> None:
        self._guard()
        flags = 0
        key_name: str | None = None
        for raw in keys:
            k = raw.strip().lower()
            if k in _MODIFIER_FLAGS:
                flags |= _MODIFIER_FLAGS[k]
            else:
                key_name = k
        if key_name is None:
            return
        keycode = _KEYCODES.get(key_name)
        if keycode is None:
            if len(key_name) == 1:
                self.type_text(key_name)
                return
            raise ValueError(f"Unsupported key name: {key_name!r}")

        ev_down = Quartz.CGEventCreateKeyboardEvent(self._event_source, keycode, True)
        ev_up = Quartz.CGEventCreateKeyboardEvent(self._event_source, keycode, False)
        Quartz.CGEventSetFlags(ev_down, flags)
        Quartz.CGEventSetFlags(ev_up, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_down)
        time.sleep(0.03)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_up)
        time.sleep(0.25 if (flags & Quartz.kCGEventFlagMaskCommand) else 0.08)

    def scroll(
        self, x: int | None = None, y: int | None = None, dx: int = 0, dy: int = 0
    ) -> None:
        self._guard()
        if x is not None and y is not None:
            self.move(x, y)
            time.sleep(0.02)
        ev = Quartz.CGEventCreateScrollWheelEvent(
            self._event_source, Quartz.kCGScrollEventUnitLine, 2, int(dy), int(dx)
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
