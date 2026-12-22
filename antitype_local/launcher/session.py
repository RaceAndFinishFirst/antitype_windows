"""Runs the private Ollama server and the assistant, and stops both cleanly."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

from ..config import LocalConfig
from .state import LauncherError

WINDOWS = os.name == "nt"
CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000


def console_python() -> str:
    """python.exe, also when we are running under the windowless pythonw.exe."""
    path = Path(sys.executable)
    return str(path.with_name("python.exe")) if path.name.lower() == "pythonw.exe" else str(path)


def child_environment(**extra: str) -> dict[str, str]:
    return {**os.environ, "PYTHONUTF8": "1", **extra}


class ProcessGroup:
    """Programs that Windows ends together, even if the launcher itself crashes."""

    def __init__(self):
        self.processes: list[subprocess.Popen] = []
        self.job = _create_job() if WINDOWS else None

    def start(self, command: list[str], log: Path, cwd: Path, env: dict[str, str]) -> subprocess.Popen:
        log.parent.mkdir(parents=True, exist_ok=True)
        if log.exists():
            os.replace(log, log.with_suffix(".previous.log"))
        with log.open("ab") as out:
            # Suspended until it is in the job, so nothing it starts can escape.
            process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                       stderr=subprocess.STDOUT,
                                       creationflags=CREATE_NO_WINDOW | CREATE_SUSPENDED if WINDOWS else 0)
        if WINDOWS:
            try:
                _adopt(self.job, process)
            except OSError:
                process.kill()
                raise
        self.processes.append(process)
        return process

    def stop(self) -> None:
        if WINDOWS and self.job:
            _kernel().TerminateJobObject(self.job, 1)
            _kernel().CloseHandle(self.job)
            self.job = None
        for process in self.processes:
            if not WINDOWS and process.poll() is None:
                process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
        self.processes.clear()


def _kernel():
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel


def _create_job():
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = _kernel()
    job = kernel.CreateJobObjectW(None, None)
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())
    return job


def _adopt(job, process: subprocess.Popen) -> None:
    import ctypes
    from ctypes import wintypes
    handle = wintypes.HANDLE(int(process._handle))
    if not _kernel().AssignProcessToJobObject(job, handle):
        raise ctypes.WinError(ctypes.get_last_error())
    resume = ctypes.WinDLL("ntdll").NtResumeProcess
    resume.argtypes = [wintypes.HANDLE]
    if resume(handle) != 0:
        raise OSError("Windows did not let the new program start.")


def port_in_use(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def is_antitype(port: int) -> bool:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/api/status")
        return connection.getresponse().headers.get("Server", "").startswith("AntitypeLocal")
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def find_ollama() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    # A program that was just installed is not on this process's PATH yet.
    for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles", "")):
        for candidate in (Path(base) / "Programs" / "Ollama" / "ollama.exe", Path(base) / "Ollama" / "ollama.exe"):
            if base and candidate.is_file():
                return str(candidate)
    return None


def start_ollama(group: ProcessGroup, cfg: LocalConfig, logs: Path) -> dict[str, str]:
    """Start the same private, cloud-disabled server as ollama-local.ps1. Returns its environment."""
    exe = find_ollama()
    if not exe:
        raise LauncherError("Ollama is not installed. Run setup from the tray menu or double-click Antitype.cmd.")
    port = urlsplit(cfg.endpoint).port
    if port_in_use(port):
        raise LauncherError(f"Another program is using port {port}. If Antitype is open in a PowerShell window, close that window first.")
    env = child_environment(OLLAMA_HOST=f"127.0.0.1:{port}", OLLAMA_NO_CLOUD="1", OLLAMA_NUM_PARALLEL="1",
                            OLLAMA_MAX_LOADED_MODELS="1", OLLAMA_NOPRUNE="1")
    # Websites this PC lets use Ollama must not reach this private server.
    env.pop("OLLAMA_ORIGINS", None)
    process = group.start([exe, "serve"], logs / "ollama.log", Path(exe).parent, env)
    # A cold start has taken about a minute on a busy PC.
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            connection.request("GET", "/api/tags")
            response = connection.getresponse()
            if response.status == 200 and "models" in json.loads(response.read()):
                return env
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            connection.close()
        time.sleep(0.3)
    raise LauncherError("Ollama did not start. See ollama.log in the log folder.")


class Session:
    """One running assistant."""

    def __init__(self, root: Path, cfg: LocalConfig, arguments: list[str]):
        self.root, self.cfg, self.arguments = root, cfg, arguments
        self.url = f"http://127.0.0.1:{cfg.port}"
        self.logs = root / "data" / "logs"
        self.group: ProcessGroup | None = None

    def start(self) -> None:
        if port_in_use(self.cfg.port):
            raise LauncherError(f"Another program is using port {self.cfg.port}. If Antitype is open in a PowerShell window, close that window first.")
        self.group = ProcessGroup()
        try:
            start_ollama(self.group, self.cfg, self.logs)
            server = self.group.start([console_python(), "-m", "antitype_local", "serve", *self.arguments],
                                      self.logs / "antitype.log", self.root, child_environment())
            deadline = time.monotonic() + 90
            while not is_antitype(self.cfg.port):
                if server.poll() is not None or time.monotonic() > deadline:
                    raise LauncherError(self._last_error() or "Antitype did not start. See antitype.log in the log folder.")
                time.sleep(0.3)
        except BaseException:
            self.stop()
            raise

    def announcement(self, start: str) -> str:
        """The block a feature printed at startup, if it goes beyond its first line."""
        try:
            lines = (self.logs / "antitype.log").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        first = next((i for i, line in enumerate(lines) if line.startswith(start)), None)
        if first is None:
            return ""
        end = next((i for i in range(first, len(lines)) if lines[i].startswith(("Antitype Local:", "INFO:", "WARNING:", "ERROR:"))), len(lines))
        return "\n".join(lines[first:end]) if end - first > 1 else ""

    def _last_error(self) -> str:
        """The message __main__.py prints for problems it understands."""
        try:
            lines = (self.logs / "antitype.log").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        return next((line.removeprefix("Antitype: ") for line in reversed(lines) if line.startswith("Antitype: ")), "")

    def alive(self) -> bool:
        return self.group is not None and all(p.poll() is None for p in self.group.processes)

    def stop(self) -> None:
        group, self.group = self.group, None
        if group:
            group.stop()
