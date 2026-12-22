"""Serialized, bounded conversation pipeline. Audio stays in RAM; only Personal saves text."""
from __future__ import annotations

import logging
import re
import threading
import time
from .config import LocalConfig
from .audio import WhisperSTT, QwenVoice, SystemVoice, FliteVoice, offline_environment, read_wav
from .brain import OllamaBrain
from .kokoro import KokoroVoice
from .personal import Personal, style_prompt, style_text

LOG = logging.getLogger(__name__)
PARTIAL_MIN_INTERVAL_SECONDS = 0.5
PRELOAD_WAIT_SECONDS = 145
_NO_SPEECH_ERRORS = {"No audible speech detected.", "No speech detected. Try again."}


def _valid_recording_id(recording_id) -> bool:
    return isinstance(recording_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", recording_id) is not None


class BusyError(RuntimeError):
    pass


class Conversation:
    def __init__(self, cfg: LocalConfig, *, brain=None, stt=None, voice=None, preview_stt=None, personal: Personal | None = None):
        self.cfg = cfg.validated()
        offline_environment()
        self.brain = brain if brain is not None else OllamaBrain(cfg)
        self.stt = stt if stt is not None else WhisperSTT(cfg)
        self.voice = voice if voice is not None else ({"qwen": QwenVoice, "system": SystemVoice, "flite": FliteVoice, "kokoro": KokoroVoice}[cfg.voice_provider](cfg) if cfg.voice_provider != "off" else None)
        self.preview_stt = None
        if cfg.preview_provider == "sherpa":
            if preview_stt is None:
                from .streaming_stt import SherpaPreview
                preview_stt = SherpaPreview(cfg.path(cfg.sherpa_path), cfg.max_recording_seconds,
                                             cfg.max_input_chars, num_threads=cfg.sherpa_threads)
            self.preview_stt = preview_stt
        self.personal = personal
        self.history: list[dict[str, str]] = []
        self.lock = threading.Lock()
        self._progress_lock = threading.Lock()
        self._phase = "idle"
        self._turn_started = None
        self._partial_not_before = 0.0
        self._preload_lock = threading.Lock()
        self._preload_finished = threading.Event()
        self._preload_finished.set()
        self._preload_started = None
        self._preload_info = {"state":"disabled", "elapsed_ms":0, "load_ms":None}

    def _set_phase(self, phase: str) -> None:
        with self._progress_lock:
            if phase == "idle":
                self._turn_started = None
            elif self._turn_started is None:
                self._turn_started = time.perf_counter()
            self._phase = phase

    def progress(self) -> dict:
        """Small thread-safe status only; never waits for the inference lock."""
        with self._progress_lock:
            elapsed = 0 if self._turn_started is None else round((time.perf_counter() - self._turn_started)*1000)
            return {"phase":self._phase, "elapsed_ms":elapsed}

    def preload_status(self) -> dict:
        """Startup operation result, not a claim of current model residency."""
        with self._preload_lock:
            info = dict(self._preload_info)
            if info["state"] == "loading" and self._preload_started is not None:
                info["elapsed_ms"] = round((time.perf_counter() - self._preload_started)*1000)
            return info

    def start_preload(self) -> bool:
        """Opt-in, once per launch, before serving requests on dedicated Ollama.

        CPU transcription can still run while Ollama loads weights. The final
        brain call waits on _preload_finished under the normal inference lock;
        no second LLM request can run concurrently with this preload.
        """
        if not self.cfg.preload_brain or not self.lock.acquire(blocking=False):
            return False
        try:
            with self._preload_lock:
                if self._preload_info["state"] != "disabled":
                    return False
                if self.cfg.voice_provider == "qwen" or self.cfg.keep_alive == 0:
                    self._preload_info.update(state="skipped", reason=("CUDA voice cloning requires free VRAM." if self.cfg.voice_provider == "qwen" else "Model retention is disabled."))
                    return False
                self._preload_started = time.perf_counter()
                self._preload_info.update(state="loading")
                self._preload_finished.clear()
                try:
                    threading.Thread(target=self._run_preload, name="antitype-brain-preload", daemon=True).start()
                except RuntimeError:
                    self._preload_info.update(state="failed", reason="Could not start the local preload worker.")
                    self._preload_finished.set()
                    return False
                return True
        finally:
            self.lock.release()

    def _run_preload(self) -> None:
        state, load_ms, reason = "failed", None, None
        try:
            load_ms = self.brain.preload()
            state = "ready"
        except (ValueError, RuntimeError, ImportError, OSError) as exc:
            reason = str(exc) or "Local model preload failed."
        except Exception as exc:
            # No prompts are sent by preload. Report failure without claiming
            # the model is resident; the first turn can still try.
            reason = "Local model preload failed."
            LOG.warning("Unexpected preload error: %s", type(exc).__name__)
        finally:
            with self._preload_lock:
                self._preload_info.update(state=state, load_ms=load_ms,
                    elapsed_ms=round((time.perf_counter() - self._preload_started)*1000))
                if reason:
                    self._preload_info["reason"] = reason
                self._preload_finished.set()

    def preview(self, audio: bytes, *, recording_id: str | None = None, sequence: int | None = None) -> str:
        """Transcribe a bounded recording snapshot, without creating a conversation turn.

        Whisper is reused under the same inference lock as final turns. A preview
        is a complete, revisable hypothesis, not text to append to history.
        """
        if not isinstance(audio, bytes):
            raise ValueError("recording must be PCM16 WAV bytes.")
        if (self.preview_stt is not None or recording_id is not None or sequence is not None) and (
                not _valid_recording_id(recording_id) or type(sequence) is not int or not 1 <= sequence <= 1000):
            raise ValueError("Preview requires a valid recording_id and integer sequence (1-1000).")
        if not self.lock.acquire(blocking=False):
            raise BusyError("Local inference is already running. Wait for it to finish.")
        try:
            # Validate even if a substitute speech recognizer has been injected.
            try:
                pcm, _ = read_wav(audio, self.cfg.max_recording_seconds)
            except RuntimeError as exc:
                # wave's chunk parser raises RuntimeError for an invalid seek
                # beyond the containing RIFF chunk. That's malformed input,
                # not a failure of speech inference.
                raise ValueError("Invalid WAV audio.") from exc
            now = time.monotonic()
            if now < self._partial_not_before:
                raise BusyError("Wait briefly before requesting another transcription preview.")
            self._partial_not_before = now + PARTIAL_MIN_INTERVAL_SECONDS
            if self.preview_stt is None and not any(pcm):
                # Exact digital silence needs neither model loading nor inference.
                return ""
            self._set_phase("transcribing")
            try:
                if self.preview_stt is not None:
                    # Feed even silent snapshots: the streaming provider tracks
                    # append-only samples and must not skip a recording lifecycle.
                    text = self.preview_stt.preview_pcm(pcm, recording_id=recording_id, sequence=sequence)
                else:
                    text = self.stt.transcribe(audio)
            except ValueError as exc:
                # Whisper uses these for valid WAVs with no recognized speech.
                # Malformed recordings and other validation errors remain errors.
                if str(exc) in _NO_SPEECH_ERRORS:
                    return ""
                raise
            if not isinstance(text, str):
                raise RuntimeError("Local transcription returned an invalid preview.")
            return text.strip()[:self.cfg.max_input_chars]
        finally:
            self._set_phase("idle")
            self.lock.release()

    def reset_preview(self, recording_id: str) -> None:
        """Best-effort cancellation of the matching online preview stream."""
        if not _valid_recording_id(recording_id):
            raise ValueError("Invalid recording_id.")
        if not self.lock.acquire(blocking=False):
            raise BusyError("Local inference is already running. Wait for it to finish.")
        try:
            if self.preview_stt is not None:
                self.preview_stt.reset(recording_id)
        finally:
            self.lock.release()

    def _clear_preview(self) -> None:
        """Do not let optional preview cleanup block an authoritative turn."""
        if self.preview_stt is not None:
            try:
                self.preview_stt.reset()
            except (ValueError, RuntimeError, OSError) as exc:
                LOG.warning("Preview cleanup failed: %s", type(exc).__name__)

    def _messages(self, text: str) -> list[dict[str, str]]:
        """The prompt for one turn: system prompt, history, and the new user message."""
        if self.personal is not None:
            return self.personal.messages(self.history, text)
        return [{"role":"system", "content": self.cfg.system_prompt}, *self.history, {"role":"user", "content": text}]

    def turn(self, *, text: str | None = None, audio: bytes | None = None, speak: bool = True) -> dict:
        if (text is None) == (audio is None):
            raise ValueError("Provide exactly one of message or recording.")
        if not self.lock.acquire(blocking=False):
            raise BusyError("A local turn is already running. Wait for it to finish.")
        try:
            tick = time.perf_counter()
            self._clear_preview()
            self._set_phase("transcribing" if audio is not None else "thinking")
            if audio is not None:
                text = self.stt.transcribe(audio)
            stt_ms = round((time.perf_counter() - tick)*1000) if audio is not None else 0
            if not isinstance(text, str) or not text.strip() or len(text) > self.cfg.max_input_chars:
                raise ValueError(f"Enter 1–{self.cfg.max_input_chars} characters.")
            text = text.strip()
            messages = self._messages(text)
            started = time.perf_counter()
            preload_wait_ms = 0
            if not self._preload_finished.is_set():
                self._set_phase("loading_model")
                if not self._preload_finished.wait(PRELOAD_WAIT_SECONDS):
                    raise BusyError("Local model preload is still running. Please wait and try again.")
                preload_wait_ms = round((time.perf_counter() - started)*1000)
            self._set_phase("thinking")
            answer = self.brain.reply(messages)
            llm_ms = round((time.perf_counter() - started)*1000)
            history = self.history + [{"role":"user", "content":text}, {"role":"assistant", "content":answer}]
            n = self.cfg.max_history_turns * 2
            self.history = history[-n:] if n else []
            if self.personal is not None:
                self.personal.record(text, answer)
            wave = None
            warning = None
            started = time.perf_counter()
            if speak and self.voice is not None:
                self._set_phase("synthesizing")
                try:
                    wave = self.voice.synthesize(answer)
                except (RuntimeError, ValueError, ImportError, OSError, TimeoutError) as exc:
                    warning = f"Text response is ready, but speech failed: {exc}"
                    LOG.warning("Voice synthesis failed: %s", type(exc).__name__)
            return {"transcript": text, "reply": answer, "audio": wave, "warning": warning,
                    "timing": {"stt_ms": stt_ms, "brain_ms": llm_ms, "preload_wait_ms": preload_wait_ms, "voice_ms": round((time.perf_counter()-started)*1000), "total_ms": round((time.perf_counter()-tick)*1000)}}
        finally:
            self._set_phase("idle")
            self.lock.release()

    def draft_style(self, samples: str) -> str:
        """Describe a writing style from samples, outside the conversation and its history."""
        messages = style_prompt(samples)
        if not self.lock.acquire(blocking=False):
            raise BusyError("Wait for the current turn before drafting a style.")
        try:
            if not self._preload_finished.wait(PRELOAD_WAIT_SECONDS):
                raise BusyError("Local model preload is still running. Please wait and try again.")
            self._set_phase("thinking")
            return style_text(self.brain.reply(messages))
        finally:
            self._set_phase("idle")
            self.lock.release()

    def reset(self) -> None:
        if not self.lock.acquire(blocking=False):
            raise BusyError("Wait for the current turn before resetting.")
        try:
            self._clear_preview()
            self.history.clear()
        finally:
            self.lock.release()
