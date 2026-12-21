"""Serialized, bounded conversation pipeline; all conversation and audio stay in memory."""
from __future__ import annotations

import logging
import threading
import time
from .config import LocalConfig
from .audio import WhisperSTT, QwenVoice, SystemVoice, FliteVoice, offline_environment
from .brain import OllamaBrain

LOG = logging.getLogger(__name__)


class BusyError(RuntimeError):
    pass


class Conversation:
    def __init__(self, cfg: LocalConfig, *, brain=None, stt=None, voice=None):
        self.cfg = cfg.validated()
        offline_environment()
        self.brain = brain if brain is not None else OllamaBrain(cfg)
        self.stt = stt if stt is not None else WhisperSTT(cfg)
        self.voice = voice if voice is not None else ({"qwen": QwenVoice, "system": SystemVoice, "flite": FliteVoice}[cfg.voice_provider](cfg) if cfg.voice_provider != "off" else None)
        self.history: list[dict[str, str]] = []
        self.lock = threading.Lock()

    def turn(self, *, text: str | None = None, audio: bytes | None = None, speak: bool = True) -> dict:
        if (text is None) == (audio is None):
            raise ValueError("Provide exactly one of message or recording.")
        if not self.lock.acquire(blocking=False):
            raise BusyError("A local turn is already running. Wait for it to finish.")
        try:
            tick = time.perf_counter()
            if audio is not None:
                text = self.stt.transcribe(audio)
            stt_ms = round((time.perf_counter() - tick)*1000) if audio is not None else 0
            if not isinstance(text, str) or not text.strip() or len(text) > self.cfg.max_input_chars:
                raise ValueError(f"Enter 1–{self.cfg.max_input_chars} characters.")
            text = text.strip()
            messages = [{"role":"system", "content": self.cfg.system_prompt}, *self.history,
                        {"role":"user", "content": text}]
            started = time.perf_counter()
            answer = self.brain.reply(messages)
            llm_ms = round((time.perf_counter() - started)*1000)
            history = self.history + [{"role":"user", "content":text}, {"role":"assistant", "content":answer}]
            n = self.cfg.max_history_turns * 2
            self.history = history[-n:] if n else []
            wave = None
            warning = None
            started = time.perf_counter()
            if speak and self.voice is not None:
                try:
                    wave = self.voice.synthesize(answer)
                except (RuntimeError, ValueError, ImportError, OSError, TimeoutError) as exc:
                    warning = f"Text response is ready, but speech failed: {exc}"
                    LOG.warning("Voice synthesis failed: %s", type(exc).__name__)
            return {"transcript": text, "reply": answer, "audio": wave, "warning": warning,
                    "timing": {"stt_ms": stt_ms, "brain_ms": llm_ms, "voice_ms": round((time.perf_counter()-started)*1000), "total_ms": round((time.perf_counter()-tick)*1000)}}
        finally:
            self.lock.release()

    def reset(self) -> None:
        if not self.lock.acquire(blocking=False):
            raise BusyError("Wait for the current turn before resetting.")
        try:
            self.history.clear()
        finally:
            self.lock.release()
