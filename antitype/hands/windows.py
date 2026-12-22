"""Native Windows DesktopController: GDI screenshots and SendInput, no extra packages.

Same interface as MacDesktopController. Only the primary monitor is captured and driven.
Every action first checks, in this order: the emergency stop, that the normal desktop is
showing (not the lock screen or an administrator prompt), and the blocked apps.
"""

from __future__ import annotations

from collections.abc import Callable
import ctypes
from ctypes import wintypes
import functools
import logging
import math
import threading
import time
from typing import Any, Protocol

from antitype.hands.errors import BlockedAppError, BlockedActionError, DesktopHaltedError
from antitype.hands.windows_rules import (
    BLOCKED_WINDOW_CLASSES,
    DIALOG_CLASS,
    EXTENDED_VKS,
    LAUNCHER_APPS,
    Rect,
    blocked_set,
    encode_png,
    fit_width,
    normalize_app,
    refused_launcher_shortcut,
    refused_launcher_text,
    refused_shortcut,
    resolve_shortcut,
    utf16_units,
    visible_blocked_areas,
)

logger = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

_ULONG_PTR = ctypes.c_size_t
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR),
    ]


class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [("mi", _MouseInput), ("ki", _KeyboardInput)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _InputUnion)]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def _bind(dll: Any, name: str, restype: Any, *argtypes: Any) -> None:
    func = getattr(dll, name)
    func.restype = restype
    func.argtypes = list(argtypes)


# Handles are 64-bit, and ctypes would cut undeclared ones to 32.
_H, _INT, _DWORD, _BOOL = wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, wintypes.BOOL
_bind(user32, "SendInput", wintypes.UINT, wintypes.UINT, ctypes.POINTER(_Input), _INT)
_bind(user32, "SetThreadDpiAwarenessContext", _H, _H)
_bind(user32, "GetForegroundWindow", _H)
_bind(user32, "GetWindowThreadProcessId", _DWORD, _H, ctypes.POINTER(_DWORD))
_bind(user32, "EnumWindows", _BOOL, _WNDENUMPROC, wintypes.LPARAM)
_bind(user32, "EnumChildWindows", _BOOL, _H, _WNDENUMPROC, wintypes.LPARAM)
_bind(user32, "GetClassNameW", _INT, _H, wintypes.LPWSTR, _INT)
_bind(user32, "IsWindowVisible", _BOOL, _H)
_bind(user32, "IsIconic", _BOOL, _H)
_bind(user32, "GetWindowRect", _BOOL, _H, ctypes.POINTER(wintypes.RECT))
_bind(user32, "GetWindowLongW", wintypes.LONG, _H, _INT)
_bind(user32, "WindowFromPoint", _H, wintypes.POINT)
_bind(user32, "GetAncestor", _H, _H, wintypes.UINT)
_bind(user32, "GetCursorPos", _BOOL, ctypes.POINTER(wintypes.POINT))
_bind(user32, "GetSystemMetrics", _INT, _INT)
_bind(user32, "GetDpiForSystem", wintypes.UINT)
_bind(user32, "GetDC", _H, _H)
_bind(user32, "ReleaseDC", _INT, _H, _H)
_bind(user32, "OpenInputDesktop", _H, _DWORD, _BOOL, _DWORD)
_bind(user32, "CloseDesktop", _BOOL, _H)
_bind(user32, "GetUserObjectInformationW", _BOOL, _H, _INT, ctypes.c_void_p, _DWORD, ctypes.POINTER(_DWORD))
_bind(gdi32, "CreateCompatibleDC", _H, _H)
_bind(gdi32, "CreateDIBSection", _H, _H, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), _H, _DWORD)
_bind(gdi32, "SelectObject", _H, _H, _H)
_bind(gdi32, "DeleteObject", _BOOL, _H)
_bind(gdi32, "DeleteDC", _BOOL, _H)
_bind(gdi32, "SetStretchBltMode", _INT, _H, _INT)
_bind(gdi32, "SetBrushOrgEx", _BOOL, _H, _INT, _INT, ctypes.c_void_p)
_bind(gdi32, "StretchBlt", _BOOL, _H, _INT, _INT, _INT, _INT, _H, _INT, _INT, _INT, _INT, _DWORD)
_bind(gdi32, "PatBlt", _BOOL, _H, _INT, _INT, _INT, _INT, _DWORD)
_bind(gdi32, "GdiFlush", _BOOL)
_bind(kernel32, "OpenProcess", _H, _DWORD, _BOOL, _DWORD)
_bind(kernel32, "CloseHandle", _BOOL, _H)
_bind(kernel32, "QueryFullProcessImageNameW", _BOOL, _H, _DWORD, wintypes.LPWSTR, ctypes.POINTER(_DWORD))
_bind(dwmapi, "DwmGetWindowAttribute", ctypes.c_long, _H, _DWORD, ctypes.c_void_p, _DWORD)

_MOVE, _ABSOLUTE = 0x0001, 0x8000
_BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
_WHEEL, _HWHEEL, _WHEEL_DELTA = 0x0800, 0x1000, 120
_KEYUP, _UNICODE, _EXTENDED = 0x0002, 0x0004, 0x0001
_WS_EX_LAYERED, _WS_EX_TRANSPARENT = 0x00080000, 0x00000020
_HALTED = "Desktop input halted by the emergency stop."


class StopSwitch(Protocol):
    @property
    def armed(self) -> bool: ...


def _physical_pixels(method: Callable[..., Any]) -> Callable[..., Any]:
    """Run in real pixels on this thread, so display scaling can't shift clicks."""

    @functools.wraps(method)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        previous = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        try:
            return method(*args, **kwargs)
        finally:
            if previous:
                user32.SetThreadDpiAwarenessContext(previous)

    return wrapper


def _process_name(pid: int) -> str:
    handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = _DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        name = buffer.value.rsplit("\\", 1)[-1]
        return name[:-4] if name.lower().endswith(".exe") else name
    finally:
        kernel32.CloseHandle(handle)


def _window_pid(hwnd: int) -> int:
    pid = _DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _window_app(hwnd: int) -> str:
    """Name of the program behind a window, or '' if Windows won't say."""
    pid = _window_pid(hwnd)
    name = _process_name(pid)
    if normalize_app(name) != "applicationframehost":
        return name
    # Store apps are drawn inside a shared frame. The real program owns a child window.
    inner: list[str] = []

    def visit(child: int, _param: int) -> bool:
        child_pid = _window_pid(child)
        if child_pid != pid:
            inner.append(_process_name(child_pid))
            return False
        return True

    user32.EnumChildWindows(hwnd, _WNDENUMPROC(visit), 0)
    return inner[0] if inner else name


def _window_class(hwnd: int) -> str:
    name = ctypes.create_unicode_buffer(257)
    user32.GetClassNameW(hwnd, name, len(name))
    return name.value.lower()


def _normal_desktop_showing() -> bool:
    """False on the lock screen and while an administrator prompt has the screen."""
    desktop = user32.OpenInputDesktop(0, False, 0x0001)
    if not desktop:
        return False
    try:
        name = ctypes.create_unicode_buffer(256)
        needed = _DWORD()
        if not user32.GetUserObjectInformationW(desktop, 2, name, ctypes.sizeof(name), ctypes.byref(needed)):
            return False
        return name.value.lower() == "default"
    finally:
        user32.CloseDesktop(desktop)


class WindowsDesktopController:
    """Drives the primary Windows display, guarded by a required emergency stop."""

    def __init__(
        self,
        *,
        killswitch: StopSwitch,
        blocked_apps: list[str] | None = None,
        max_width: int = 1280,
        smooth_cursor: bool = True,
    ) -> None:
        self._killswitch = killswitch
        self._blocked = blocked_set(blocked_apps or [])
        self._max_width = max_width
        self._smooth_cursor = smooth_cursor
        self._halted = threading.Event()
        self._input_lock = threading.RLock()
        self._held_keys: list[int] = []
        self._held_buttons: list[str] = []
        self._screenshot_lock = threading.Lock()
        self._last_png: bytes | None = None
        self._last_ts = 0.0
        self._last_app = ""
        self._screen_w = self._screen_h = 1
        self._cap_w = self._cap_h = 1
        self._refresh_screen_metrics()

    # ---- state ---------------------------------------------------------------

    @_physical_pixels
    def _refresh_screen_metrics(self) -> None:
        width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        if width > 0 and height > 0:
            self._screen_w, self._screen_h = width, height
            self._cap_w, self._cap_h = fit_width(width, height, self._max_width)

    @staticmethod
    def permission_status() -> dict[str, bool]:
        return {"interactive_desktop": _normal_desktop_showing()}

    @property
    def is_halted(self) -> bool:
        return self._halted.is_set() or not self._killswitch.armed

    @property
    def display_size(self) -> tuple[int, int]:
        return (self._cap_w, self._cap_h)

    @property
    def backing_scale(self) -> float:
        return user32.GetDpiForSystem() / 96.0

    def halt(self) -> None:
        self._halted.set()
        self._release_held()

    def active_app(self) -> str:
        hwnd = user32.GetForegroundWindow()
        return _window_app(hwnd) if hwnd else ""

    # ---- guards --------------------------------------------------------------

    def _check_halted(self) -> None:
        if self.is_halted:
            self._release_held()
            raise DesktopHaltedError(_HALTED)

    def _is_blocked(self, hwnd: int | None, app: str) -> bool:
        # An unnamed program can't be checked against the list, so it counts as blocked.
        return (
            not hwnd
            or not app
            or normalize_app(app) in self._blocked
            or _window_class(hwnd) in BLOCKED_WINDOW_CLASSES
        )

    @staticmethod
    def _launcher_kind(hwnd: int, app: str) -> str | None:
        """'dialog' or 'launcher' where typed text can start programs, else None."""
        if normalize_app(app) in LAUNCHER_APPS:
            return "launcher"
        return "dialog" if _window_class(hwnd) == DIALOG_CLASS else None

    def _guard(self) -> str:
        return self._guard_front()[1]

    def _guard_front(self) -> tuple[int, str]:
        self._check_halted()
        if not _normal_desktop_showing():
            raise BlockedAppError(
                "The lock screen or an administrator prompt is showing; refusing desktop access."
            )
        # Windows briefly reports no foreground window while switching between programs.
        for _ in range(20):
            if hwnd := user32.GetForegroundWindow():
                break
            time.sleep(0.025)
        front = _window_app(hwnd) if hwnd else ""
        if self._is_blocked(hwnd, front):
            raise BlockedAppError(
                f"Blocked app {front or 'unknown'!r} is frontmost; refusing desktop access."
            )
        return (hwnd, front)

    @staticmethod
    def _window_at(point: tuple[int, int]) -> tuple[int | None, str]:
        hwnd = user32.WindowFromPoint(wintypes.POINT(*point))
        root = (user32.GetAncestor(hwnd, 2) or hwnd) if hwnd else None
        return (root, _window_app(root) if root else "")

    def _guard_point(self, point: tuple[int, int], *, plain_click: bool = True) -> None:
        """Refuse a click that would land on a blocked app, even one in the background."""
        self._guard()
        hwnd, app = self._window_at(point)
        if self._is_blocked(hwnd, app):
            raise BlockedAppError(f"Blocked app {app or 'unknown'!r} is at that position; refusing.")
        if not plain_click and self._launcher_kind(hwnd, app):
            # Their paste menu and drag-and-drop could enter a command unseen.
            raise BlockedActionError(
                "Only plain left clicks are allowed in Start, File Explorer and file dialogs."
            )

    @_physical_pixels
    def target_window(self, x: int | None = None, y: int | None = None) -> tuple[int | None, str]:
        """The window that would receive a click at x, y, or typing if they are left out."""
        if x is None or y is None:
            hwnd = user32.GetForegroundWindow()
            return (hwnd, _window_app(hwnd) if hwnd else "")
        return self._window_at(self._to_physical(x, y))

    # ---- screenshots ---------------------------------------------------------

    def _blocked_areas(self) -> list[Rect]:
        windows: list[tuple[Rect, Rect | None, bool]] = []

        def visit(hwnd: int, _param: int) -> bool:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            cloaked = _DWORD()
            dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            rect = wintypes.RECT()
            if cloaked.value or not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            bounds = (rect.left, rect.top, rect.right, rect.bottom)
            cover: Rect | None = None
            style = user32.GetWindowLongW(hwnd, -20)
            if not style & (_WS_EX_LAYERED | _WS_EX_TRANSPARENT):
                frame = wintypes.RECT()
                if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame)) == 0:
                    # Rounded corners show what is behind them, so leave a margin.
                    cover = (frame.left + 8, frame.top + 8, frame.right - 8, frame.bottom - 8)
            windows.append((bounds, cover, self._is_blocked(hwnd, _window_app(hwnd))))
            return True

        user32.EnumWindows(_WNDENUMPROC(visit), 0)
        return visible_blocked_areas(windows)

    def _capture(self, region: Rect, size: tuple[int, int]) -> bytes:
        """Copy a screen region, black out blocked apps, and return a PNG."""
        left, top, right, bottom = region
        width, height = size
        header = _BitmapInfoHeader(
            biSize=ctypes.sizeof(_BitmapInfoHeader), biWidth=width, biHeight=-height,
            biPlanes=1, biBitCount=32,
        )
        bits = ctypes.c_void_p()
        # Look before and after copying, in case a blocked window moves in between.
        areas = self._blocked_areas()
        screen = user32.GetDC(None)
        memory = gdi32.CreateCompatibleDC(screen)
        bitmap = gdi32.CreateDIBSection(screen, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        try:
            if not screen or not memory or not bitmap:
                raise RuntimeError("Could not allocate a screenshot.")
            previous = gdi32.SelectObject(memory, bitmap)
            try:
                gdi32.SetStretchBltMode(memory, 4)  # HALFTONE
                gdi32.SetBrushOrgEx(memory, 0, 0, None)
                if not gdi32.StretchBlt(
                    memory, 0, 0, width, height,
                    screen, left, top, right - left, bottom - top, 0x00CC0020 | 0x40000000,
                ):
                    raise RuntimeError("Windows refused the screenshot.")
                areas += self._blocked_areas()
                scale_x, scale_y = width / (right - left), height / (bottom - top)
                for area in areas:
                    x0 = math.floor((area[0] - left) * scale_x) - 1
                    y0 = math.floor((area[1] - top) * scale_y) - 1
                    x1 = math.ceil((area[2] - left) * scale_x) + 1
                    y1 = math.ceil((area[3] - top) * scale_y) + 1
                    gdi32.PatBlt(memory, x0, y0, x1 - x0, y1 - y0, 0x00000042)  # BLACKNESS
                gdi32.GdiFlush()
                pixels = ctypes.string_at(bits, width * height * 4)
            finally:
                gdi32.SelectObject(memory, previous)
        finally:
            if bitmap:
                gdi32.DeleteObject(bitmap)
            if memory:
                gdi32.DeleteDC(memory)
            if screen:
                user32.ReleaseDC(None, screen)
        return encode_png(pixels, width, height)

    @_physical_pixels
    def screenshot(self) -> tuple[bytes, float]:
        with self._screenshot_lock:
            front = self._guard()
            self._refresh_screen_metrics()
            data = self._capture((0, 0, self._screen_w, self._screen_h), (self._cap_w, self._cap_h))
            self._guard()
            self._last_png, self._last_ts, self._last_app = data, time.monotonic(), front
            return (data, self.backing_scale)

    def latest_screenshot(self, *, max_age_sec: float = 2.0) -> tuple[bytes, str]:
        """Return a recent screenshot if it is still fresh and safe, or take a new one."""
        front = self._guard()
        with self._screenshot_lock:
            if (
                self._last_png is not None
                and time.monotonic() - self._last_ts <= max_age_sec
                and self._last_app == front
            ):
                return (self._last_png, front)
        data, _scale = self.screenshot()
        return (data, self._last_app or front)

    @_physical_pixels
    def screenshot_crop(self, x0: int, y0: int, x1: int, y1: int) -> bytes:
        """Zoom: capture part of the screen again, at full resolution."""
        with self._screenshot_lock:
            self._guard()
            left, top = self._to_physical(min(x0, x1), min(y0, y1))
            right, bottom = self._to_physical(max(x0, x1), max(y0, y1))
            right, bottom = max(right, left + 1), max(bottom, top + 1)
            size = fit_width(right - left, bottom - top, self._max_width)
            data = self._capture((left, top, right, bottom), size)
            self._guard()
            return data

    # ---- low-level input -----------------------------------------------------

    def _send(self, event: _Input) -> None:
        with self._input_lock:
            self._check_halted()
            if user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_Input)) != 1:
                raise BlockedAppError(
                    "Windows refused the input. The window may be running as administrator."
                )

    @staticmethod
    def _mouse(flags: int, x: int = 0, y: int = 0, data: int = 0) -> _Input:
        event = _Input(type=0)
        event.u.mi = _MouseInput(x, y, data & 0xFFFFFFFF, flags, 0, 0)
        return event

    @staticmethod
    def _key(vk: int, *, up: bool) -> _Input:
        event = _Input(type=1)
        flags = (_KEYUP if up else 0) | (_EXTENDED if vk in EXTENDED_VKS else 0)
        event.u.ki = _KeyboardInput(vk, 0, flags, 0, 0)
        return event

    def _button_down(self, button: str) -> None:
        with self._input_lock:
            self._send(self._mouse(_BUTTONS[button][0]))
            self._held_buttons.append(button)

    def _button_up(self, button: str) -> None:
        with self._input_lock:
            self._send(self._mouse(_BUTTONS[button][1]))
            if button in self._held_buttons:
                self._held_buttons.remove(button)

    def _press(self, vk: int) -> None:
        with self._input_lock:
            self._send(self._key(vk, up=False))
            self._held_keys.append(vk)

    def _release_held(self) -> None:
        """Let go of everything this controller holds. Always allowed, also once halted."""
        with self._input_lock:
            events = [self._key(vk, up=True) for vk in reversed(self._held_keys)]
            events += [self._mouse(_BUTTONS[button][1]) for button in self._held_buttons]
            self._held_keys.clear()
            self._held_buttons.clear()
            for event in events:
                user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_Input))

    def _to_physical(self, x: int, y: int) -> tuple[int, int]:
        px = int(x * self._screen_w / self._cap_w)
        py = int(y * self._screen_h / self._cap_h)
        return (max(0, min(self._screen_w - 1, px)), max(0, min(self._screen_h - 1, py)))

    def _move_physical(self, x: int, y: int) -> None:
        # SendInput takes 0-65535 across the primary display. Aim for the pixel's centre.
        nx = ((2 * x + 1) * 65536) // (2 * self._screen_w)
        ny = ((2 * y + 1) * 65536) // (2 * self._screen_h)
        self._send(self._mouse(_MOVE | _ABSOLUTE, nx, ny))

    @staticmethod
    def _cursor_physical() -> tuple[int, int]:
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        return (point.x, point.y)

    def _glide(self, end: tuple[int, int], *, min_duration: float = 0.08, max_duration: float = 0.38) -> None:
        x0, y0 = self._cursor_physical()
        distance = math.hypot(end[0] - x0, end[1] - y0)
        if self._smooth_cursor and distance >= 3.0:
            duration = min(max_duration, min_duration + distance / 3500.0)
            steps = max(6, round(duration * 75.0))
            started = time.perf_counter()
            for i in range(1, steps):
                t = i / steps
                eased = t * t * t * (t * (t * 6.0 - 15.0) + 10.0)
                self._move_physical(
                    round(x0 + (end[0] - x0) * eased), round(y0 + (end[1] - y0) * eased)
                )
                time.sleep(max(0.0, started + i * duration / steps - time.perf_counter()))
        self._move_physical(*end)

    # ---- actions -------------------------------------------------------------

    @_physical_pixels
    def cursor_position(self) -> tuple[int, int]:
        x, y = self._cursor_physical()
        return (round(x * self._cap_w / self._screen_w), round(y * self._cap_h / self._screen_h))

    def _target(self, x: int | None, y: int | None) -> tuple[int, int]:
        return self._cursor_physical() if x is None or y is None else self._to_physical(x, y)

    @_physical_pixels
    def move(self, x: int, y: int) -> None:
        self._guard()
        self._glide(self._to_physical(x, y))

    @_physical_pixels
    def mouse_down(self, x: int | None = None, y: int | None = None) -> None:
        point = self._target(x, y)
        self._guard_point(point, plain_click=False)
        self._glide(point)
        self._guard_point(point, plain_click=False)
        self._button_down("left")

    @_physical_pixels
    def mouse_up(self, x: int | None = None, y: int | None = None) -> None:
        point = self._target(x, y)
        try:
            self._guard_point(point, plain_click=False)
            self._glide(point)
            self._guard_point(point, plain_click=False)
            self._button_up("left")
        finally:
            self._release_held()

    @_physical_pixels
    def click(
        self,
        x: int | None = None,
        y: int | None = None,
        *,
        button: str = "left",
        double: bool = False,
        clicks: int = 1,
    ) -> None:
        name = button.lower()
        if name not in _BUTTONS:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        point = self._target(x, y)
        plain = name == "left"
        self._guard_point(point, plain_click=plain)
        self._glide(point)
        time.sleep(0.03)
        for i in range(2 if double else max(1, clicks)):
            if i:
                time.sleep(0.03)
            # Checked per click: the first one may have opened a blocked app.
            self._guard_point(point, plain_click=plain)
            try:
                self._button_down(name)
                time.sleep(0.015)
                self._button_up(name)
            finally:
                self._release_held()

    @_physical_pixels
    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        start, end = self._to_physical(x1, y1), self._to_physical(x2, y2)
        self._guard_point(start, plain_click=False)
        self._guard_point(end, plain_click=False)
        self._glide(start)
        time.sleep(0.03)
        self._guard_point(start, plain_click=False)
        try:
            self._button_down("left")
            time.sleep(0.03)
            self._glide(end, min_duration=0.14, max_duration=0.45)
            time.sleep(0.03)
            self._guard_point(end, plain_click=False)
            self._button_up("left")
        finally:
            self._release_held()

    @_physical_pixels
    def type_text(self, text: str) -> None:
        """Type any Unicode text, whatever the keyboard layout."""
        kind = self._launcher_kind(*self._guard_front())
        if kind:
            refused = refused_launcher_text(text, dialog=kind == "dialog")
            if refused:
                raise BlockedActionError(refused)
            # Replace what is there, so this text is all that Enter can act on.
            self._hold(["ctrl", "a"], 0.025, checked=True)
            time.sleep(0.1)
        for char in text.replace("\r\n", "\n").replace("\r", "\n"):
            if char in "\n\t":
                self.hotkey(["return" if char == "\n" else "tab"])
                continue
            # Checked per character: focus can jump to another app at any moment.
            if self._launcher_kind(*self._guard_front()) != kind:
                raise BlockedActionError("The active window changed while typing, so typing stopped.")
            for unit in utf16_units(char):
                for up in (False, True):
                    event = _Input(type=1)
                    event.u.ki = _KeyboardInput(0, unit, _UNICODE | (_KEYUP if up else 0), 0, 0)
                    self._send(event)
            time.sleep(0.008)

    def _hold(self, keys: list[str], seconds: float, *, checked: bool = False) -> None:
        modifiers, main = resolve_shortcut(keys)
        refused = refused_shortcut(modifiers, main)
        if refused:
            raise BlockedActionError(f"{refused} is never pressed by desktop control.")
        if main is None:
            return
        front = self._guard_front()
        if not checked and self._launcher_kind(*front) and refused_launcher_shortcut(modifiers, main):
            raise BlockedActionError(
                "Only Enter, Escape, Tab, arrow and Windows keys are pressed in Start, "
                "File Explorer and file dialogs."
            )
        try:
            for vk in (*modifiers, main):
                self._press(vk)
            deadline = time.perf_counter() + seconds
            while (left := deadline - time.perf_counter()) > 0:
                self._check_halted()
                time.sleep(min(0.05, left))
        finally:
            self._release_held()

    @_physical_pixels
    def hotkey(self, keys: list[str]) -> None:
        self._hold(keys, 0.025)
        time.sleep(0.10 if len(keys) > 1 else 0.04)

    @_physical_pixels
    def hold_key(self, keys: list[str], duration: float) -> None:
        self._hold(keys, min(5.0, max(0.05, duration)))

    @_physical_pixels
    def scroll(self, x: int | None = None, y: int | None = None, dx: int = 0, dy: int = 0) -> None:
        point = self._target(x, y)
        self._guard_point(point)
        self._glide(point)
        self._guard_point(point)
        if dy:
            self._send(self._mouse(_WHEEL, data=int(dy) * _WHEEL_DELTA))
        if dx:
            self._send(self._mouse(_HWHEEL, data=int(dx) * _WHEEL_DELTA))
