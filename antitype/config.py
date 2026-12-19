"""Typed loader for antitype.toml and .env secrets."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import tomllib


@dataclass(frozen=True)
class LiveKitConfig:
    url_env: str = "LIVEKIT_URL"
    api_key_env: str = "LIVEKIT_API_KEY"
    api_secret_env: str = "LIVEKIT_API_SECRET"
    room_name: str = "antitype-demo"


@dataclass(frozen=True)
class AnthropicConfig:
    api_key_env: str = "ANTHROPIC_API_KEY"
    model: str = "claude-sonnet-5-5"
    brain_effort: str = "low"
    hands_effort: str = "medium"
    computer_toolset: str = "computer_toolset_20260801"


@dataclass(frozen=True)
class VoiceConfig:
    model: str = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
    ref_audio: str = "data/voice_ref.wav"
    ref_text_path: str = "data/voice_ref.txt"
    streaming_interval: float = 0.32
    sample_rate: int = 24000
    max_tokens: int = 1024


@dataclass(frozen=True)
class SttConfig:
    model: str = "mlx-community/whisper-large-v3-turbo"
    vad_silence_ms: int = 500


@dataclass(frozen=True)
class AvatarConfig:
    provider: str = "anam"
    api_key_env: str = "ANAM_API_KEY"
    avatar_id: str = ""
    avatar_model: str = "cara-4.1-express"
    resume_false_interruption: bool = False
    allow_interruptions: bool = True


@dataclass(frozen=True)
class UiConfig:
    hologram_ambient_interval_sec: float = 5.0
    body_masked_scan: bool = True
    show_hud: bool = True


@dataclass(frozen=True)
class SafetyConfig:
    kill_switch: str = "cmd+shift+escape"
    allow_shell_tool: bool = False
    blocked_apps: list[str] = field(default_factory=lambda: ["1Password", "Keychain Access"])


@dataclass(frozen=True)
class AntitypeConfig:
    livekit: LiveKitConfig
    anthropic: AnthropicConfig
    voice: VoiceConfig
    stt: SttConfig
    avatar: AvatarConfig
    ui: UiConfig
    safety: SafetyConfig


def load_dotenv_file(path: Path = Path(".env")) -> None:
    """Load KEY=VALUE pairs from .env without overriding existing environment variables."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def resolve_env(env_name: str, *, required: bool = True) -> str:
    value = os.environ.get(env_name, "").strip()
    if required and not value:
        raise RuntimeError(
            f"Missing required environment variable {env_name!r}. "
            "Set it in your shell or in .env (see .env.example)."
        )
    return value


def load_config(
    path: Path = Path("antitype.toml"),
    *,
    dotenv_path: Path = Path(".env"),
) -> AntitypeConfig:
    load_dotenv_file(dotenv_path)
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    return AntitypeConfig(
        livekit=LiveKitConfig(**raw.get("livekit", {})),
        anthropic=AnthropicConfig(**raw.get("anthropic", {})),
        voice=VoiceConfig(**raw.get("voice", {})),
        stt=SttConfig(**raw.get("stt", {})),
        avatar=AvatarConfig(**raw.get("avatar", {})),
        ui=UiConfig(**raw.get("ui", {})),
        safety=SafetyConfig(**raw.get("safety", {})),
    )
