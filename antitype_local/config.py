"""Strict configuration for the local-only pipeline."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath
import re
import tomllib
from urllib.parse import urlsplit


@dataclass(frozen=True)
class LocalConfig:
    root: Path
    port: int = 8790
    model: str = "qwen3:4b-instruct"
    endpoint: str = "http://127.0.0.1:11435"
    context_tokens: int = 2048
    max_reply_tokens: int = 128
    keep_alive: int = 120
    preload_brain: bool = False
    system_prompt: str = "You are a helpful local assistant. Respond in English. Keep answers concise. Desktop access is disabled."
    max_history_turns: int = 4
    max_input_chars: int = 2000
    whisper_path: str = "data/local-models/whisper-small"
    whisper_repo: str = "Systran/faster-whisper-small"
    whisper_threads: int = 0  # 0 chooses by the number of processor cores
    max_recording_seconds: int = 25
    # How long a pause ends your turn in hands-free mode.
    end_silence_ms: int = 700
    preview_provider: str = "whisper"
    sherpa_path: str = "data/local-models/sherpa-zipformer-en"
    sherpa_threads: int = 2
    voice_provider: str = "system"
    qwen_path: str = "data/local-models/qwen-tts"
    qwen_repo: str = "Qwen/Qwen3-TTS-12Hz-0.6B-Base"
    kokoro_path: str = "data/local-models/kokoro-multi-lang-v1_0"
    kokoro_speaker: str = "af_heart"
    kokoro_threads: int = 2
    reference_audio: str = "data/voice_ref.wav"
    reference_transcript: str = "data/voice_ref.txt"
    min_free_vram_gib: float = 4.5
    max_chunk_chars: int = 140
    max_new_tokens: int = 384
    release_after_turn: bool = False
    hands_enabled: bool = False
    hands_model: str = "qwen3-vl:8b-instruct"
    hands_max_steps: int = 15
    hands_blocked_apps: tuple[str, ...] = ("1Password", "Bitwarden", "Dashlane", "KeePass", "KeePassXC", "LastPass", "Proton Pass")
    face_enabled: bool = False
    face_photo: str = "data/face.jpg"
    face_env: str = ".venv-face"
    face_weights: str = "data/local-models/talkinghead"
    face_renderer: str = "auto"
    face_size: int = 640
    face_motion: str = "auto"  # auto, full rendering, or every other frame

    @property
    def voice_needs_whole_gpu(self) -> bool:
        """Cloning on a small GPU: the language model and the voice take turns in memory."""
        return self.voice_provider == "qwen" and self.release_after_turn

    def path(self, value: str) -> Path:
        return (self.root / value).resolve()

    def validated(self) -> LocalConfig:
        url = urlsplit(self.endpoint)
        if (url.scheme != "http" or url.hostname != "127.0.0.1" or url.username or url.password
            or url.port is None or url.path not in ("", "/") or url.query or url.fragment):
            raise ValueError("Ollama endpoint must be an explicit loopback URL, e.g. http://127.0.0.1:11435.")
        for model in (self.model, self.hands_model):
            if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_./:-]{1,100}", model) or "cloud" in model.lower():
                raise ValueError("Choose a local Ollama model, not a cloud model.")
        if type(self.hands_enabled) is not bool:
            raise ValueError("hands enabled must be a boolean.")
        if not isinstance(self.hands_blocked_apps, tuple) or not all(isinstance(a, str) and a.strip() for a in self.hands_blocked_apps):
            raise ValueError("hands blocked_apps must be a list of program names.")
        if self.voice_provider not in ("qwen", "system", "flite", "kokoro", "off"):
            raise ValueError("Voice provider must be qwen, system, flite, kokoro, or off.")
        if self.preview_provider not in ("whisper", "sherpa"):
            raise ValueError("Preview provider must be whisper or sherpa.")
        if self.kokoro_speaker not in ("af_heart", "af_bella", "am_michael", "am_onyx", "bf_emma"):
            raise ValueError("Choose a supported Kokoro English speaker preset.")
        # Optional model locations are explicitly staged under this project, never UNC shares or URLs.
        for name in ("sherpa_path", "kokoro_path", "face_photo", "face_env", "face_weights"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value or len(value) > 256:
                raise ValueError(f"{name} must be a local relative path.")
            windows_path = PureWindowsPath(value)
            if (windows_path.anchor or not windows_path.parts or ".." in windows_path.parts or ":" in value
                    or (name == "kokoro_path" and "," in value)
                    or not self.path(value).is_relative_to(self.root.resolve())
                    or self.path(value) == self.root.resolve()):
                raise ValueError(f"{name} must stay inside the project directory.")
        if self.path(self.sherpa_path) == self.path(self.kokoro_path):
            raise ValueError("Sherpa and Kokoro must use separate model directories.")
        if type(self.face_enabled) is not bool:
            raise ValueError("face enabled must be a boolean.")
        if self.face_renderer not in ("auto", "torch"):
            raise ValueError("Face renderer must be auto or torch.")
        if self.face_motion not in ("auto", "full", "half"):
            raise ValueError("Face motion must be auto, full, or half.")
        if type(self.preload_brain) is not bool:
            raise ValueError("preload_brain must be a boolean.")
        limits = {
            "port": (self.port, 1024, 65535), "context_tokens": (self.context_tokens, 512, 4096),
            "max_reply_tokens": (self.max_reply_tokens, 16, 256), "keep_alive": (self.keep_alive, 0, 300),
            "max_history_turns": (self.max_history_turns, 0, 8), "max_input_chars": (self.max_input_chars, 100, 4000),
            "max_recording_seconds": (self.max_recording_seconds, 3, 30),
            "end_silence_ms": (self.end_silence_ms, 300, 2000),
            "max_chunk_chars": (self.max_chunk_chars, 32, 220), "max_new_tokens": (self.max_new_tokens, 32, 512),
            "hands_max_steps": (self.hands_max_steps, 1, 50),
            "whisper_threads": (self.whisper_threads, 0, 32),
            "sherpa_threads": (self.sherpa_threads, 1, 8), "kokoro_threads": (self.kokoro_threads, 1, 8),
            "face_size": (self.face_size, 256, 1024),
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
              "brain": {"endpoint", "model", "context_tokens", "max_reply_tokens", "keep_alive", "preload_brain"},
              "speech": {"whisper_path", "whisper_repo", "whisper_threads", "max_recording_seconds", "end_silence_ms", "preview_provider", "sherpa_path", "sherpa_threads"},
              "voice": {"provider", "qwen_path", "qwen_repo", "reference_audio", "reference_transcript", "min_free_vram_gib", "max_chunk_chars", "max_new_tokens", "release_after_turn", "kokoro_path", "kokoro_speaker", "kokoro_threads"},
              "hands": {"enabled", "model", "max_steps", "blocked_apps"},
              "face": {"enabled", "photo", "env", "weights", "renderer", "size", "motion"},
              "server": {"port"}}
    values = {}
    for section, content in raw.items():
        if section not in fields or not isinstance(content, dict) or set(content) - fields[section]:
            raise ValueError(f"Unexpected configuration field in {section}.")
        for key, value in content.items():
            if section == "hands":
                key = f"hands_{key}"
                value = tuple(value) if isinstance(value, list) else value
            if section == "face":
                key = "face_" + key
            values["voice_provider" if section == "voice" and key == "provider" else key] = value
    return replace(LocalConfig(root=path.parent), **values).validated()
