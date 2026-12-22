"""Process-isolated optional Kokoro CPU synthesis.

The native sherpa runtime may terminate its own process for invalid models
or token counts. A persistent spawned worker confines that failure to TTS.
The pipe carries only bounded UTF-8 text and validated PCM WAV bytes.
"""
from __future__ import annotations

import multiprocessing as mp
from multiprocessing.connection import Connection
from queue import Empty, Queue
import threading
import weakref

from .audio import offline_environment, read_wav
from .config import LocalConfig
from .kokoro import KOKORO_SAMPLE_RATE, MAX_AUDIO_SECONDS, MAX_TEXT_CHARS, KokoroVoice

MAX_COMMAND_BYTES = 1 + MAX_TEXT_CHARS * 4
MAX_WAV_BYTES = MAX_AUDIO_SECONDS * KOKORO_SAMPLE_RATE * 2 + 65536
MAX_RESPONSE_BYTES = MAX_WAV_BYTES + 1
MAX_ERROR_BYTES = 1024
SYNTHESIS_TIMEOUT_SECONDS = 90.0


def _worker(connection: Connection, cfg: LocalConfig) -> None:
    """Spawn-safe entry point; no runtime network access."""
    offline_environment()
    voice = KokoroVoice(cfg)
    try:
        while True:
            try:
                request = connection.recv_bytes(MAX_COMMAND_BYTES)
            except (EOFError, OSError):
                break
            if request == b"X":
                break
            if not request.startswith(b"S"):
                break
            try:
                text = request[1:].decode("utf-8")
                if not text.strip() or len(text) > MAX_TEXT_CHARS:
                    raise ValueError("Invalid local speech text.")
                audio = voice.synthesize(text)
                if not isinstance(audio, bytes) or not 0 < len(audio) <= MAX_WAV_BYTES:
                    raise RuntimeError("Invalid Kokoro speech output.")
                reply = b"W" + audio
            except Exception as exc:
                # Never transfer traceback, arbitrary objects, or unbounded messages.
                voice.release()
                reply = b"E" + str(exc).encode("utf-8", errors="replace")[:MAX_ERROR_BYTES]
            try:
                connection.send_bytes(reply)
            except (BrokenPipeError, EOFError, OSError):
                break
    finally:
        voice.release()
        connection.close()


def _stop(state: dict, *, graceful: bool = False) -> None:
    """Drop the current worker and close both handles, even after hard failure."""
    connection = state.pop("connection", None)
    process = state.pop("process", None)
    if connection is not None:
        if graceful and process is not None and process.is_alive():
            # Called only while idle under the parent lock; a one-byte request fits
            # the local pipe and the healthy worker is waiting for it.
            try:
                connection.send_bytes(b"X")
            except (BrokenPipeError, EOFError, OSError):
                pass
        connection.close()
    if process is not None:
        if graceful:
            process.join(timeout=1)
        if process.is_alive():
            process.terminate()
            process.join(timeout=1)
        if process.is_alive():
            process.kill()
            process.join(timeout=1)
        if not process.is_alive():
            process.close()


def _exchange(connection: Connection, request: bytes, result: Queue) -> None:
    # Blocking pipe reads/writes are isolated from the caller so even a partial
    # frame or a hung native worker cannot extend the synthesis deadline.
    try:
        connection.send_bytes(request)
        result.put((True, connection.recv_bytes(MAX_RESPONSE_BYTES)))
    except (BrokenPipeError, EOFError, OSError, ValueError) as exc:
        result.put((False, exc))


class IsolatedKokoroVoice:
    """A persistent English voice worker with bounded command/result and deadline."""

    def __init__(self, cfg: LocalConfig, *, timeout: float = SYNTHESIS_TIMEOUT_SECONDS,
                 worker_target=_worker):
        if type(timeout) not in (int, float) or not 0 < timeout <= 180:
            raise ValueError("Kokoro worker timeout must be between 0 and 180 seconds.")
        self.cfg = cfg
        self.timeout = float(timeout)
        self._worker_target = worker_target
        self._ctx = mp.get_context("spawn")
        self._lock = threading.Lock()
        self._state: dict = {}
        # Resource cleanup even when a caller drops the provider without release.
        # The child is also daemonized for normal interpreter shutdown.
        self._finalizer = weakref.finalize(self, _stop, self._state)

    @property
    def worker_pid(self) -> int | None:
        process = self._state.get("process")
        return process.pid if process is not None else None

    def _ensure_worker(self) -> Connection:
        process = self._state.get("process")
        if process is not None and process.is_alive():
            return self._state["connection"]
        _stop(self._state)
        parent, child = self._ctx.Pipe(duplex=True)
        process = self._ctx.Process(
            target=self._worker_target, args=(child, self.cfg),
            name="antitype-kokoro", daemon=True,
        )
        try:
            process.start()
        except Exception:
            parent.close()
            try:
                process.close()
            except ValueError:
                pass
            raise
        finally:
            child.close()
        self._state.update(connection=parent, process=process)
        return parent

    def synthesize(self, text: str) -> bytes:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("No speech text provided.")
        request = b"S" + text[:MAX_TEXT_CHARS].encode("utf-8")
        if len(request) > MAX_COMMAND_BYTES:
            raise ValueError("Local speech request exceeds its size limit.")
        with self._lock:
            connection = self._ensure_worker()
            result: Queue = Queue(maxsize=1)
            receiver = threading.Thread(
                target=_exchange, args=(connection, request, result),
                name="antitype-kokoro-ipc", daemon=True,
            )
            receiver.start()
            try:
                ok, response = result.get(timeout=self.timeout)
                if not ok:
                    raise RuntimeError("Local Kokoro worker exited or lost its connection.") from response
                if response.startswith(b"E") and len(response) <= MAX_ERROR_BYTES + 1:
                    raise RuntimeError("Local Kokoro worker failed: " + response[1:].decode("utf-8", errors="replace"))
                if not response.startswith(b"W") or not 1 < len(response) <= MAX_RESPONSE_BYTES:
                    raise RuntimeError("Invalid response from local Kokoro worker.")
                wav = response[1:]
                _, rate = read_wav(wav, MAX_AUDIO_SECONDS, force_16k=False)
                if rate != KOKORO_SAMPLE_RATE:
                    raise RuntimeError("Unexpected sample rate from local Kokoro worker.")
                return wav
            except Empty as exc:
                _stop(self._state)
                raise RuntimeError("Local Kokoro synthesis timed out; worker stopped.") from exc
            except Exception:
                _stop(self._state)
                raise
            finally:
                # Closing/killing the worker unblocks a pending read. Avoid
                # unbounded joining if a broken OS handle delays completion.
                receiver.join(timeout=1)

    def release(self) -> None:
        """Explicitly shut down the worker; a later turn can create a new one."""
        with self._lock:
            _stop(self._state, graceful=True)
