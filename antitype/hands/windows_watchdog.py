"""Emergency stop helper. Runs as its own process, started by WindowsKillSwitch.

It owns the Ctrl+Alt+Backspace hotkey, so the stop works even if the main program is
stuck: it signals the stop, and if the main program does not confirm within two
seconds, it ends that program. It then releases any mouse button or modifier key left
down. It depends on nothing but the standard library.

Usage (internal): python windows_watchdog.py PARENT_PID EVENT_PREFIX
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys

ACK_TIMEOUT_MS = 2000
_WM_HOTKEY = 0x0312
_VK_BACK = 0x08
_CTRL_ALT = 0x0001 | 0x0002
_SHIFT, _WIN, _NOREPEAT = 0x0004, 0x0008, 0x4000
_INFINITE = 0xFFFFFFFF


def main(parent_pid: int, prefix: str) -> int:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32.OpenEventW.restype = wintypes.HANDLE
    kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT,
    ]
    user32.MsgWaitForMultipleObjects.argtypes = [
        wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD, wintypes.DWORD,
    ]
    user32.MsgWaitForMultipleObjects.restype = wintypes.DWORD
    user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
    user32.mouse_event.argtypes = [wintypes.DWORD] * 4 + [ctypes.c_size_t]

    def release_stuck_input() -> None:
        for key, flag in ((0x01, 0x0004), (0x02, 0x0010), (0x04, 0x0040)):
            if user32.GetAsyncKeyState(key) & 0x8000:
                user32.mouse_event(flag, 0, 0, 0, 0)
        for key in (0x10, 0x11, 0x12, 0x5B):
            if user32.GetAsyncKeyState(key) & 0x8000:
                user32.keybd_event(key, 0, 0x0002, 0)

    sync_modify = 0x00100000 | 0x0002
    events = {
        name: kernel32.OpenEventW(sync_modify, False, f"{prefix}-{name}")
        for name in ("ready", "stop", "ack", "exit")
    }
    # SYNCHRONIZE | PROCESS_TERMINATE
    parent = kernel32.OpenProcess(0x00100000 | 0x0001, False, parent_pid)
    if not parent or not all(events.values()):
        return 2
    if not user32.RegisterHotKey(None, 1, _CTRL_ALT | _NOREPEAT, _VK_BACK):
        return 3
    # The same keys still have to work while the program itself is holding Shift or Win.
    for hotkey_id, extra in ((2, _SHIFT), (3, _WIN), (4, _SHIFT | _WIN)):
        user32.RegisterHotKey(None, hotkey_id, _CTRL_ALT | extra | _NOREPEAT, _VK_BACK)
    kernel32.SetEvent(events["ready"])

    handles = (wintypes.HANDLE * 2)(events["exit"], parent)
    message = wintypes.MSG()
    while True:
        woke = user32.MsgWaitForMultipleObjects(2, handles, False, _INFINITE, 0x04FF)
        if woke == 0:
            return 0
        if woke != 2:  # the main program ended, or the wait itself failed
            release_stuck_input()
            return 0
        while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
            if message.message != _WM_HOTKEY:
                continue
            kernel32.SetEvent(events["stop"])
            if kernel32.WaitForSingleObject(events["ack"], ACK_TIMEOUT_MS) != 0:
                kernel32.TerminateProcess(parent, 1)
                kernel32.WaitForSingleObject(parent, ACK_TIMEOUT_MS)
            release_stuck_input()


if __name__ == "__main__":
    raise SystemExit(main(int(sys.argv[1]), sys.argv[2]))
