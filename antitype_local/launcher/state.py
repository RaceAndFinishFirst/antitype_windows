"""Small JSON files under data/, and a lock that a crash cannot leave behind."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class LauncherError(RuntimeError):
    """A problem worded for the person using the app."""


class JsonFile:
    def __init__(self, path: Path):
        self.path = path

    def read(self) -> dict:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def update(self, **values) -> dict:
        merged = {**self.read(), **values}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        partial = self.path.with_suffix(".tmp")
        partial.write_text(json.dumps(merged, indent=2), encoding="utf-8")
        os.replace(partial, self.path)
        return merged


def settings_file(root: Path) -> JsonFile:
    """What the person chose in the tray menu."""
    return JsonFile(root / "data" / "launcher-settings.json")


def install_file(root: Path) -> JsonFile:
    """What setup and updates have finished."""
    return JsonFile(root / "data" / "launcher-install.json")


@contextmanager
def try_lock(path: Path):
    """Yield True when this process now holds the lock. Windows frees it if we crash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def tray_lock(root: Path) -> Path:
    return root / "data" / "run" / "tray.lock"


def stop_request(root: Path) -> Path:
    """The tray icon closes when this file appears."""
    return root / "data" / "run" / "stop"


def show_request(root: Path) -> Path:
    """The tray icon starts the assistant if needed and opens the page when this file appears."""
    return root / "data" / "run" / "show"


def tray_running(root: Path) -> bool:
    with try_lock(tray_lock(root)) as free:
        return not free
