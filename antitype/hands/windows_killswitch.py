"""Ctrl+Alt+Backspace emergency stop for Windows, held by a separate process."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
from ctypes import wintypes
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import uuid

logger = logging.getLogger(__name__)

STOP_KEYS = "Ctrl+Alt+Backspace"
_WATCHDOG = Path(__file__).with_name("windows_watchdog.py")


class WindowsKillSwitch:
    """Starts the watchdog process and reports whether input is still allowed.

    `armed` is read before every single input event. It is false once the stop keys are
    pressed, and also if the watchdog is not running, so losing the stop means losing
    control of the desktop too.
    """

    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self._on_trigger = on_trigger
        self._events: dict[str, int] = {}
        self._process: subprocess.Popen[bytes] | None = None
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32.CreateEventW.restype = wintypes.HANDLE
        self._k32.CreateEventW.argtypes = [
            wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR,
        ]
        self._k32.SetEvent.argtypes = [wintypes.HANDLE]
        self._k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._k32.WaitForSingleObject.restype = wintypes.DWORD
        self._k32.WaitForMultipleObjects.argtypes = [
            wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD,
        ]
        self._k32.WaitForMultipleObjects.restype = wintypes.DWORD

    def _is_set(self, name: str) -> bool:
        return self._k32.WaitForSingleObject(self._events[name], 0) == 0

    @property
    def triggered(self) -> bool:
        return bool(self._events) and self._is_set("stop")

    @property
    def active(self) -> bool:
        return self._process is not None and self._process.poll() is None

    @property
    def armed(self) -> bool:
        return self.active and not self.triggered

    def start(self, *, timeout: float = 15.0) -> bool:
        if self._process is not None:
            return self.armed
        prefix = f"Local\\antitype-{uuid.uuid4().hex}"
        for name in ("ready", "stop", "ack", "exit"):
            handle = self._k32.CreateEventW(None, True, False, f"{prefix}-{name}")
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            self._events[name] = handle
        self._process = subprocess.Popen(
            [sys.executable, "-I", str(_WATCHDOG), str(os.getpid()), prefix],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        waited = 0.0
        while waited < timeout and self._process.poll() is None:
            if self._k32.WaitForSingleObject(self._events["ready"], 100) == 0:
                threading.Thread(target=self._listen, name="windows-killswitch", daemon=True).start()
                logger.info("Emergency stop armed: %s.", STOP_KEYS)
                return True
            waited += 0.1
        logger.error(
            "Could not arm the %s emergency stop. Another program may already use those keys.",
            STOP_KEYS,
        )
        self.stop()
        return False

    def _listen(self) -> None:
        handles = (wintypes.HANDLE * 2)(self._events["stop"], self._events["exit"])
        if self._k32.WaitForMultipleObjects(2, handles, False, 0xFFFFFFFF) != 0:
            return
        logger.critical("EMERGENCY STOP (%s): desktop input halted.", STOP_KEYS)
        try:
            self._on_trigger()
        except Exception:
            logger.exception("Error inside emergency stop callback")
        finally:
            self._k32.SetEvent(self._events["ack"])

    def stop(self) -> None:
        """Disarm. The controller refuses all input from here on."""
        process, self._process = self._process, None
        if process is None:
            return
        self._k32.SetEvent(self._events["exit"])
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
