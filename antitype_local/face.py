"""Optional lifelike face: owns the renderer process and buffers its frames for the browser.

The robot avatar needs none of this. Every failure here ends in state "failed", and the
browser then keeps showing the robot and still plays the reply's audio.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading

from .config import LocalConfig
from .face_worker import read_message, write_message

LOG = logging.getLogger(__name__)
WORKER = Path(__file__).with_name("face_worker.py")
MAX_BATCH_FRAMES = 25
MAX_QUEUED_JOBS = 32
WAIT_SECONDS = 1.0


def face_python(cfg: LocalConfig) -> Path:
    folder = cfg.path(cfg.face_env)
    return folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def private_folder(cfg: LocalConfig) -> Path:
    """Where pictures of the user belong: outside the project, which OneDrive may copy to the cloud."""
    local = os.environ.get("LOCALAPPDATA")
    return Path(local) / "Antitype" if local else cfg.path("data")


def find_photo(cfg: LocalConfig) -> Path | None:
    """The private photo outside the project folder first, then the project's own, or None."""
    places = (private_folder(cfg) / "face.jpg", cfg.path(cfg.face_photo))
    return next((path for path in places if path.is_file()), None)


def face_command(cfg: LocalConfig, *extra: str) -> list[str]:
    python = face_python(cfg)
    if not python.is_file():
        raise RuntimeError("The lifelike face is not installed. Run setup-face-windows.ps1.")
    if not (cfg.path(cfg.face_weights) / "MANIFEST.json").is_file():
        raise RuntimeError("The lifelike face models are missing. Run setup-face-windows.ps1.")
    # -P: this script's folder must not shadow the packages it imports.
    command = [str(python), "-P", "-u", str(WORKER), "--renderer", cfg.face_renderer, "--size", str(cfg.face_size)]
    photo = find_photo(cfg)
    if photo is not None:
        command += ["--photo", str(photo)]
    if (cfg.face_motion == "half" or (cfg.face_motion == "auto" and cfg.voice_provider == "qwen")) and "--half-rate" not in extra:
        # The cloned voice needs the same GPU. Rendering every frame leaves silences inside its replies.
        command.append("--half-rate")
    return command + list(extra)


def face_environment(cfg: LocalConfig) -> dict[str, str]:
    return {**os.environ, "AMPIXA_TH_WEIGHTS": str(cfg.path(cfg.face_weights)), "HF_HUB_OFFLINE": "1",
            "PYTHONUTF8": "1"}


class _Job:
    def __init__(self):
        self.first = 0          # index of frames[0]; earlier frames were already delivered
        self.frames: list[bytes] = []
        self.total = None
        self.done = False
        self.error = None


class Face:
    def __init__(self, cfg: LocalConfig, *, command: list[str] | None = None):
        self.cfg = cfg
        self._command = command
        self._changed = threading.Condition()
        self._write_lock = threading.Lock()
        self._process = None
        self._state = "off"
        self._reason = None
        self._info: dict = {}
        self._idle: list[bytes] = []
        self._idle_done = False
        self._jobs: dict[int, _Job] = {}
        self._next_job = 1

    def start(self) -> None:
        """Start rendering in the background. Never raises: the robot is always available."""
        with self._changed:
            if self._process is not None:
                return
            self._state = "starting"
        try:
            process = subprocess.Popen(self._command or face_command(self.cfg), stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, env=face_environment(self.cfg),
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, RuntimeError) as exc:
            self._fail(str(exc))
            return
        self._process = process
        threading.Thread(target=self._receive, args=(process,), name="antitype-face", daemon=True).start()

    def _fail(self, reason: str) -> None:
        with self._changed:
            if self._state in ("failed", "off"):
                return
            self._state, self._reason = "failed", reason
            self._jobs.clear()
            self._changed.notify_all()
        LOG.warning("Lifelike face unavailable, using the robot: %s", reason)

    def _receive(self, process) -> None:
        try:
            while (message := read_message(process.stdout)) is not None:
                self._handle(*message)
        except (OSError, ValueError, KeyError, struct.error) as exc:
            LOG.warning("Face renderer sent invalid data: %s", type(exc).__name__)
            process.kill()
        self._fail("The face renderer stopped.")

    def _handle(self, kind: bytes, body: bytes) -> None:
        if kind == b"E":
            error = json.loads(body)
            if "job" not in error:
                self._fail(str(error["error"]))
                return
        with self._changed:
            if kind == b"R":
                self._info = json.loads(body)
            elif kind == b"I":
                self._idle.append(body)
            elif kind == b"A":
                self._idle_done, self._state = True, "ready"
            elif kind == b"F":
                job = self._jobs.get(struct.unpack(">I", body[:4])[0])
                if job is not None:
                    job.frames.append(body[4:])
            elif kind in (b"J", b"D", b"E"):
                value = json.loads(body)
                job = self._jobs.get(value["job"])
                if job is not None:
                    if kind == b"J":
                        job.total = value["total"]
                    else:
                        job.done, job.error = True, value.get("error")
                if kind == b"D":
                    self._info["backend"] = value["backend"]
            self._changed.notify_all()

    def status(self) -> dict:
        with self._changed:
            return {"state": self._state, "reason": self._reason, "idle_frames": len(self._idle), **self._info}

    def submit(self, wav: bytes) -> int | None:
        """Queue one WAV. Jobs render in order. None means: use the robot for this reply."""
        with self._changed:
            if self._state != "ready" or len(self._jobs) >= MAX_QUEUED_JOBS:
                return None
            number = self._next_job
            self._next_job += 1
            self._jobs[number] = _Job()
        return number if self._send(b"S", struct.pack(">I", number) + wav) else None

    def cancel(self, through: int | None = None) -> None:
        """Drop queued and running speech up to and including one job, or all of it."""
        with self._changed:
            dropped = [number for number in self._jobs if through is None or number <= through]
            if not dropped:
                return
            for number in dropped:
                del self._jobs[number]
            self._changed.notify_all()
        self._send(b"C", struct.pack(">I", max(dropped)))

    def _send(self, kind: bytes, body: bytes = b"") -> bool:
        try:
            with self._write_lock:
                write_message(self._process.stdin, kind, body)
            return True
        except (OSError, ValueError):
            self._fail("The face renderer stopped.")
            return False

    def idle(self, start: int) -> tuple[dict, list[bytes]]:
        with self._changed:
            frames = self._idle[start:start + MAX_BATCH_FRAMES] if self._idle_done else []
            return {"total": len(self._idle), "done": self._idle_done}, frames

    def frames(self, number: int, start: int) -> tuple[dict, list[bytes]]:
        """Return frames from start, waiting briefly for new ones. Frames before start are released."""
        with self._changed:
            def pending():
                job = self._jobs.get(number)
                return job is not None and not job.done and job.first + len(job.frames) <= start
            self._changed.wait_for(lambda: not pending(), timeout=WAIT_SECONDS)
            job = self._jobs.get(number)
            if job is None or start < job.first:
                return {"total": None, "done": True, "error": "This speech is no longer available."}, []
            drop = min(start - job.first, len(job.frames))
            del job.frames[:drop]
            job.first += drop
            frames = job.frames[:MAX_BATCH_FRAMES] if start == job.first else []
            finished = job.done and len(frames) == len(job.frames)
            if job.done and not job.frames:
                del self._jobs[number]
            return {"total": job.total, "done": finished, "error": job.error}, frames

    def stop(self) -> None:
        process = self._process
        if process is None:
            return
        with self._changed:
            self._state = "off"
            self._jobs.clear()
            self._changed.notify_all()
        self._send(b"X")
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def run_check(cfg: LocalConfig, output: Path, wav: Path | None, half_rate: bool = False) -> int:
    """Measure speed on this PC; the report is printed as JSON."""
    extra = ["--check", str(output.resolve())] + (["--wav", str(wav.resolve())] if wav else []) + (["--half-rate"] if half_rate else [])
    return subprocess.run(face_command(cfg, *extra), env=face_environment(cfg), stdout=sys.stdout).returncode
