"""Strict configuration for the local-only pipeline."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import re
import tomllib
from urllib.parse import urlsplit


@dataclass(frozen=True)
class LocalConfig:
    root: Path
    port: int = 8790
    model: str = "qwen3:4b"
    endpoint: str = "http://127.0.0.1:11435"
    context_tokens: int = 2048
    max_reply_tokens: int = 128
    keep_alive: int = 120
    system_prompt: str = "You are a helpful local assistant. Respond in English. Keep answers concise. Desktop access is disabled."
    max_history_turns: int = 4
    max_input_chars: int = 2000
    whisper_path: str = "data/local-models/whisper-small"
    whisper_repo: str = "Systran/faster-whisper-small"
    max_recording_seconds: int = 25
    voice_provider: str = "system"
    qwen_path: str = "data/local-models/qwen-tts"
    qwen_repo: str = "Qwen/Qwen3-TTS-12Hz-0.6B-Base"
    reference_audio: str = "data/voice_ref.wav"
    reference_transcript: str = "data/voice_ref.txt"
    min_free_vram_gib: float = 4.5
    max_chunk_chars: int = 140
    max_new_tokens: int = 384
    release_after_turn: bool = True

    def path(self, value: str) -> Path:
        return (self.root / value).resolve()

    def validated(self) -> LocalConfig:
        url = urlsplit(self.endpoint)
        if (url.scheme != "http" or url.hostname != "127.0.0.1" or url.username or url.password
            or url.port is None or url.path not in ("", "/") or url.query or url.fragment):
            raise ValueError("Ollama endpoint must be an explicit loopback URL, e.g. http://127.0.0.1:11435.")
        if not re.fullmatch(r"[A-Za-z0-9_./:-]{1,100}", self.model) or "cloud" in self.model.lower():
            raise ValueError("Choose a local Ollama model, not a cloud model.")
        if self.voice_provider not in {"qwen", "system", "flite", "off"}:
            raise ValueError("Voice provider must be qwen, system, flite, or off.")
        limits = {
            "port": (self.port, 1024, 65535), "context_tokens": (self.context_tokens, 512, 4096),
            "max_reply_tokens": (self.max_reply_tokens, 16, 256), "keep_alive": (self.keep_alive, 0, 300),
            "max_history_turns": (self.max_history_turns, 0, 8), "max_input_chars": (self.max_input_chars, 100, 4000),
            "max_recording_seconds": (self.max_recording_seconds, 3, 30),
            "max_chunk_chars": (self.max_chunk_chars, 32, 220), "max_new_tokens": (self.max_new_tokens, 32, 512),
        }
        for name, (value, low, high) in limits.items():
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{name} must be an integer from {low} through {high}.")
        if type(self.min_free_vram_gib) not in (int, float) or not 3 <= self.min_free_vram_gib <= 12:
            raise ValueError("min_free_vram_gib must be between 3 and 12.")
        if type(self.release_after_turn) is not bool:
            raise ValueError("release_after_turn must be a boolean.")
        if not isinstance(self.system_prompt, str) or not 0 < len(self.system_prompt) <= 4000:
            raise ValueError("system_prompt must be 1–4000 characters.")
        return self


def load_config(path: Path) -> LocalConfig:
    path = path.resolve()
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    fields = {"assistant": {"system_prompt", "max_history_turns", "max_input_chars"},
              "brain": {"endpoint", "model", "context_tokens", "max_reply_tokens", "keep_alive"},
              "speech": {"whisper_path", "whisper_repo", "max_recording_seconds"},
              "voice": {"provider", "qwen_path", "qwen_repo", "reference_audio", "reference_transcript", "min_free_vram_gib", "max_chunk_chars", "max_new_tokens", "release_after_turn"},
              "server": {"port"}}
    values = {}
    for section, content in raw.items():
        if section not in fields or not isinstance(content, dict) or set(content) - fields[section]:
            raise ValueError(f"Unexpected configuration field in {section}.")
        for key, value in content.items():
            values["voice_provider" if section == "voice" and key == "provider" else key] = value
    return replace(LocalConfig(root=path.parent), **values).validated()
