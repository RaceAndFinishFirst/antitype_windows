"""Optional local GPU and Ollama residency telemetry. No usage or prompt logging."""
from __future__ import annotations

import csv
import ctypes
import sys
import shutil
import subprocess
import threading
import time
from .brain import OllamaBrain


def sample_gpu() -> dict | None:
    """Report measured NVIDIA GPU 0 usage, including other applications, in MiB."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    command = [exe, "--id=0", "--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2, check=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            return None
        name, used, total, utilization = next(csv.reader(result.stdout.splitlines(), skipinitialspace=True))
        used, total = int(used), int(total)
        if not 0 <= used <= total or total <= 0:
            return None
        util = int(utilization) if utilization.strip().isdigit() else None
        if util is not None and not 0 <= util <= 100:
            util = None
        return {"name":name, "used_mib":used, "total_mib":total, "utilization_pct":util}
    except (OSError, subprocess.TimeoutExpired, ValueError, StopIteration, csv.Error):
        return None


def sample_ram() -> dict | None:
    """Windows physical memory usage (all apps), with no process names or paths."""
    if sys.platform != "win32":
        return None
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                    ("total_phys", ctypes.c_uint64), ("avail_phys", ctypes.c_uint64),
                    ("total_page", ctypes.c_uint64), ("avail_page", ctypes.c_uint64),
                    ("total_virtual", ctypes.c_uint64), ("avail_virtual", ctypes.c_uint64),
                    ("avail_extended", ctypes.c_uint64)]
    info = MemoryStatus()
    info.length = ctypes.sizeof(info)
    try:
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
            return None
        total, available = info.total_phys, info.avail_phys
        if not 0 <= available <= total or total < 1048576:
            return None
        return {"used_mib": (total - available) // 1048576, "total_mib": total // 1048576}
    except (AttributeError, OSError, ValueError):
        return None


def sample_model(brain: OllamaBrain) -> dict:
    """Residency from the trusted loopback Ollama server; never starts a model."""
    try:
        models = brain._request("/api/ps", timeout=2).get("models")
        if not isinstance(models, list):
            return {"state":"unavailable"}
        for entry in models:
            if not isinstance(entry, dict):
                continue
            if brain.cfg.model in (entry.get("name"), entry.get("model")):
                if entry.get("remote_host") or entry.get("remote_model"):
                    return {"state":"unavailable"}
                vram = entry.get("size_vram")
                return {"state":"loaded", "vram_bytes":vram if type(vram) is int and vram >= 0 else None}
        return {"state":"not_loaded"}
    except (RuntimeError, OSError, ValueError):
        return {"state":"unavailable"}


class Telemetry:
    """Cache read-only samples so multiple tabs cannot launch concurrent probes."""
    def __init__(self, config):
        self.brain = OllamaBrain(config)
        self._lock = threading.Lock()
        self._sampled_at = None
        self._snapshot = {"gpu":None, "ram":None, "model":{"state":"unavailable"}}

    def snapshot(self) -> dict:
        if self._sampled_at is not None and time.monotonic() - self._sampled_at < 2:
            return self._snapshot
        if not self._lock.acquire(blocking=False):
            return self._snapshot
        try:
            if self._sampled_at is None or time.monotonic() - self._sampled_at >= 2:
                self._snapshot = {"gpu":sample_gpu(), "ram":sample_ram(), "model":sample_model(self.brain)}
                self._sampled_at = time.monotonic()
            return self._snapshot
        finally:
            self._lock.release()
