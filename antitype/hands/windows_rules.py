"""Platform-independent rules behind Windows desktop control: names, keys, masking, PNG.

Nothing here touches the desktop, so it can be tested on any operating system.
"""

from __future__ import annotations

from collections.abc import Iterable
import re
import struct
import zlib

Rect = tuple[int, int, int, int]  # left, top, right, bottom

# Programs that run whatever is typed into them.
COMMAND_APPS = (
    "bash", "cmd", "conhost", "cscript", "mintty", "mmc", "mshta", "OpenConsole", "powershell",
    "powershell_ise", "pwsh", "regedit", "Taskmgr", "WindowsTerminal", "wscript", "wsl", "wt",
)
# Refused for input and blacked out of screenshots, whatever the config says: the above,
# and Windows' own password, sign-in and security screens.
ALWAYS_BLOCKED = (
    *COMMAND_APPS,
    "consent",
    "CredentialUIBroker",
    "LockApp",
    "LogonUI",
    "SecHealthUI",
    "SecurityHealthSystray",
)

# A console window reports the program running in it, such as python or ssh, so
# consoles are recognized by the kind of window instead.
BLOCKED_WINDOW_CLASSES = frozenset(
    {"consolewindowclass", "cascadia_hosting_window_class", "pseudoconsolewindow", "mintty"}
)
# Start, search, the Run box and File Explorer can all start programs from typed text.
LAUNCHER_APPS = frozenset(
    {"explorer", "searchapp", "searchhost", "searchui", "shellexperiencehost", "startmenuexperiencehost"}
)
# Standard dialogs. The ones for opening and saving files have an address bar too.
DIALOG_CLASS = "#32770"
_PLAIN_NAME = re.compile(r"[^\W_]+(?: [^\W_]+)*")
_FILE_NAME = re.compile(r"\w+(?:[ .-]\w+)*")
# Files that run when opened. Saving one would be a way to write a command.
_RUNNABLE_ENDINGS = frozenset(
    "appinstaller appref-ms application appx appxbundle bat chm cmd com cpl exe gadget hta inf jar js jse "
    "lnk msc msi msix msixbundle msp pif ps1 ps1xml psc1 psd1 psm1 py pyc pyw pyz rb reg scf scr sct sh "
    "url vb vbe vbs ws wsc wsf wsh xll".split()
)

VK: dict[str, int] = {
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"},
    **{f"f{n}": 0x6F + n for n in range(1, 13)},
    "backspace": 0x08, "tab": 0x09, "return": 0x0D, "enter": 0x0D, "escape": 0x1B,
    "esc": 0x1B, "space": 0x20, "page_up": 0x21, "pageup": 0x21, "page_down": 0x22,
    "pagedown": 0x22, "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26,
    "right": 0x27, "down": 0x28, "insert": 0x2D, "delete": 0x2E, "forward_delete": 0x2E,
}
VK_MENU = 0x12
MODIFIERS: dict[str, int] = {
    **dict.fromkeys(("ctrl", "control", "control_l", "control_r"), 0x11),
    **dict.fromkeys(("alt", "alt_l", "alt_r", "option"), VK_MENU),
    **dict.fromkeys(("shift", "shift_l", "shift_r"), 0x10),
    **dict.fromkeys(
        ("win", "windows", "super", "super_l", "super_r", "meta", "meta_l", "meta_r",
         "cmd", "command"),
        0x5B,
    ),
}
# Keys that need KEYEVENTF_EXTENDEDKEY, or Windows reads them as numeric keypad keys.
EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B})

# Run box, administrator menu, lock screen, and the emergency stop's own keys.
_REFUSED_SHORTCUTS = {
    (frozenset({0x5B}), VK["r"]): "Win+R (Run box)",
    (frozenset({0x5B}), VK["x"]): "Win+X (administrator menu)",
    (frozenset({0x5B}), VK["l"]): "Win+L (lock screen)",
    (frozenset({0x5B}), VK["v"]): "Win+V (clipboard history)",
    (frozenset({0x11, 0x10}), VK["escape"]): "Ctrl+Shift+Esc (Task Manager)",
    (frozenset({0x11, VK_MENU}), VK["backspace"]): "Ctrl+Alt+Backspace (emergency stop)",
}


def normalize_app(name: str) -> str:
    """Make 'Proton Pass', 'ProtonPass.exe' and 'protonpass' compare equal."""
    clean = "".join(name.lower().split())
    return clean.removesuffix(".exe")


def blocked_set(names: Iterable[str]) -> frozenset[str]:
    return frozenset(filter(None, (normalize_app(n) for n in (*ALWAYS_BLOCKED, *names))))


def resolve_shortcut(keys: list[str]) -> tuple[list[int], int | None]:
    """Return (modifier codes, main key code). A lone modifier is the main key."""
    modifiers: list[int] = []
    main: int | None = None
    for raw in keys:
        key = raw.strip().lower()
        if key in MODIFIERS:
            if MODIFIERS[key] not in modifiers:
                modifiers.append(MODIFIERS[key])
        elif key in VK:
            if main is not None:
                raise ValueError(f"Only one main key is supported per shortcut: {keys!r}")
            main = VK[key]
        else:
            raise ValueError(f"Unsupported key name: {key!r}")
    if main is None and len(modifiers) == 1:
        return ([], modifiers[0])
    return (modifiers, main)


def refused_shortcut(modifiers: list[int], main: int | None) -> str | None:
    held = frozenset(modifiers)
    for (required, key), label in _REFUSED_SHORTCUTS.items():
        if key == main and required <= held:
            return label
    return None


_LAUNCHER_KEYS = frozenset(
    {MODIFIERS["win"], *(VK[k] for k in ("enter", "escape", "tab", "left", "up", "right", "down",
                                         "home", "end", "pageup", "pagedown"))}
)


def refused_launcher_text(text: str, *, dialog: bool) -> str | None:
    """Only plain names may be typed where text can start a program with arguments."""
    pattern = _FILE_NAME if dialog else _PLAIN_NAME
    if len(text) > 100 or not pattern.fullmatch(text):
        kind = "a plain file name" if dialog else "a plain app name of letters, digits and spaces"
        return f"Only {kind} can be typed here."
    words = {normalize_app(word) for word in re.split(r"[ .-]", text)}
    if any(part.lower().strip() in _RUNNABLE_ENDINGS for part in text.split(".")[1:]):
        return "Scripts and programs can't be saved or opened by name."
    if words & {normalize_app(name) for name in COMMAND_APPS}:
        return "That name belongs to a blocked app."
    return None


def refused_launcher_shortcut(modifiers: list[int], main: int | None) -> bool:
    """No pasting, editing or single letters, which could build up a command unseen."""
    return main is not None and (bool(modifiers) or main not in _LAUNCHER_KEYS)


def utf16_units(text: str) -> list[int]:
    raw = text.encode("utf-16-le", "surrogatepass")
    return [unit for (unit,) in struct.iter_unpack("<H", raw)]


def subtract(rect: Rect, hole: Rect) -> list[Rect]:
    """The parts of `rect` not covered by `hole`."""
    left, top, right, bottom = rect
    x0, y0 = max(left, hole[0]), max(top, hole[1])
    x1, y1 = min(right, hole[2]), min(bottom, hole[3])
    if x0 >= x1 or y0 >= y1:
        return [rect]
    parts = [
        (left, top, right, y0),
        (left, y1, right, bottom),
        (left, y0, x0, y1),
        (x1, y0, right, y1),
    ]
    return [p for p in parts if p[0] < p[2] and p[1] < p[3]]


def visible_blocked_areas(windows: Iterable[tuple[Rect, Rect | None, bool]]) -> list[Rect]:
    """Areas of blocked windows that can be seen.

    `windows` runs front to back as (outer bounds, area that certainly hides what is
    behind it or None, blocked).
    """
    covers: list[Rect] = []
    areas: list[Rect] = []
    for bounds, cover, blocked in windows:
        if blocked:
            parts = [bounds]
            for hole in covers:
                parts = [piece for part in parts for piece in subtract(part, hole)]
            areas.extend(parts)
        if cover is not None and cover[0] < cover[2] and cover[1] < cover[3]:
            covers.append(cover)
    return areas


def fit_width(width: int, height: int, max_width: int) -> tuple[int, int]:
    if width <= max_width:
        return (width, height)
    return (max_width, max(1, round(height * max_width / width)))


def encode_png(bgra: bytes | bytearray, width: int, height: int) -> bytes:
    """Encode top-down 32-bit BGRA pixels as an RGB PNG, without an imaging library."""
    if len(bgra) != width * height * 4:
        raise ValueError("Pixel data does not match the image size.")
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = bgra[2::4], bgra[1::4], bgra[0::4]
    stride = width * 3
    rows = b"".join(b"\0" + rgb[y * stride : (y + 1) * stride] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 3))
        + chunk(b"IEND", b"")
    )
