"""Typed loader for antitype.toml and .env secrets."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
import logging
import os
from pathlib import Path
import sys
import tomllib
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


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
    clone_mode: str = "icl"
    streaming_interval: float = 0.32
    sample_rate: int = 24000
    max_tokens: int = 1024
    device: str = "cuda:0"
    min_free_vram_gib: float = 5.0
    max_chunk_chars: int = 160


@dataclass(frozen=True)
class SttConfig:
    model: str = "mlx-community/whisper-large-v3-turbo"
    vad_silence_ms: int = 350
    device: str = "cpu"
    compute_type: str = "int8"


@dataclass(frozen=True)
class AvatarConfig:
    api_key_env: str = "ANAM_API_KEY"
    avatar_id: str = ""
    avatar_model: str = "cara-4.1-express"
    expressivity: float | None = None
    preset_style: str = ""
    custom_style_prompt: str = ""
    resume_false_interruption: bool = False
    allow_interruptions: bool = True


@dataclass(frozen=True)
class UiConfig:
    hologram_ambient_interval_sec: float = 5.0
    body_masked_scan: bool = True
    show_hud: bool = True


@dataclass(frozen=True)
class SafetyConfig:
    blocked_apps: list[str] = field(default_factory=lambda: ["1Password", "Keychain Access"])


@dataclass(frozen=True)
class HandsConfig:
    # Windows only: desktop control stays off until this is switched on in the config.
    enabled: bool = False


@dataclass(frozen=True)
class AntitypeConfig:
    livekit: LiveKitConfig
    anthropic: AnthropicConfig
    voice: VoiceConfig
    stt: SttConfig
    avatar: AvatarConfig
    ui: UiConfig
    safety: SafetyConfig
    windows_hands: HandsConfig = field(default_factory=HandsConfig)
    base_dir: Path = field(default_factory=lambda: Path.cwd())
    config_path: Path = field(default_factory=lambda: Path("antitype.toml"))

    def resolve_path(self, raw: str | Path) -> Path:
        p = Path(raw).expanduser()
        if p.is_absolute():
            return p
        return self.base_dir / p


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def resolve_config_path(path: Path | None = None) -> Path:
    """Locate antitype.toml via explicit flag, env var, CWD, or repo-root fallback."""
    if path is not None:
        return path.expanduser()
    env_cfg = os.environ.get("ANTITYPE_CONFIG", "").strip()
    if env_cfg:
        return Path(env_cfg).expanduser()
    env_home = os.environ.get("ANTITYPE_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser() / "antitype.toml"
    cwd_cfg = Path("antitype.toml")
    if cwd_cfg.is_file():
        return cwd_cfg
    repo_cfg = _repo_root() / "antitype.toml"
    if repo_cfg.is_file():
        return repo_cfg
    return cwd_cfg


def _build_section(cls: type[_T], section: str, values: dict[str, Any]) -> _T:
    known = {f.name for f in fields(cls)}  # type: ignore[arg-type]
    unknown = set(values) - known
    if unknown:
        logger.warning(
            "Ignoring unknown config keys in [%s]: %s",
            section,
            ", ".join(sorted(unknown)),
        )
    return cls(**{k: v for k, v in values.items() if k in known})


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
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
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
    path: Path | None = None,
    *,
    dotenv_path: Path | None = None,
) -> AntitypeConfig:
    resolved_cfg = resolve_config_path(path)
    if not resolved_cfg.is_file():
        raise FileNotFoundError(
            f"Config file not found: {resolved_cfg}. "
            "Run from the Antitype directory or pass --config / set ANTITYPE_CONFIG."
        )
    base_dir = resolved_cfg.resolve().parent
    resolved_dotenv = dotenv_path if dotenv_path is not None else (base_dir / ".env")
    load_dotenv_file(resolved_dotenv)
    raw = tomllib.loads(resolved_cfg.read_text(encoding="utf-8"))
    voice = raw.get("voice", {})
    stt = raw.get("stt", {})
    safety = raw.get("safety", {})
    if sys.platform == "win32":
        # The platform-specific checkpoints are not interchangeable with MLX files.
        voice = {
            **voice,
            "model": "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
            "max_tokens": 384,
            **raw.get("windows", {}).get("voice", {}),
        }
        stt = {
            **stt,
            "model": "Systran/faster-whisper-small",
            **raw.get("windows", {}).get("stt", {}),
        }
        safety = {**safety, **raw.get("windows", {}).get("safety", {})}
    return AntitypeConfig(
        livekit=_build_section(LiveKitConfig, "livekit", raw.get("livekit", {})),
        anthropic=_build_section(AnthropicConfig, "anthropic", raw.get("anthropic", {})),
        voice=_build_section(VoiceConfig, "voice", voice),
        stt=_build_section(SttConfig, "stt", stt),
        avatar=_build_section(AvatarConfig, "avatar", raw.get("avatar", {})),
        ui=_build_section(UiConfig, "ui", raw.get("ui", {})),
        safety=_build_section(SafetyConfig, "safety", safety),
        windows_hands=_build_section(
            HandsConfig, "windows.hands", raw.get("windows", {}).get("hands", {})
        ),
        base_dir=base_dir,
        config_path=resolved_cfg.resolve(),
    )
