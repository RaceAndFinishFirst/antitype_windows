"""Optional extras, one TOML file each in components/. See components/README.md."""
from __future__ import annotations

from dataclasses import dataclass, fields
import importlib.util
from pathlib import Path
import re
import tomllib

from ..audio import find_voice_reference
from ..config import LocalConfig
from ..face import private_folder
from .state import LauncherError


@dataclass(frozen=True)
class Component:
    name: str
    title: str
    description: str = ""
    download_mb: int = 0
    # How much of that is `packages`; the rest is models. Packages need more room once unpacked.
    packages_mb: int = 0
    # Installed by the first setup and switched on, without asking.
    recommended: bool = False
    # Gives something outside this PC, or the assistant itself, more access.
    # Never installed or switched on unless the person does it and accepts `warning`.
    sensitive: bool = False
    warning: str = ""
    needs_nvidia: bool = False
    # Setup, in this order.
    remove_packages: tuple[str, ...] = ()
    packages: tuple[tuple[str, ...], ...] = ()
    commands: tuple[tuple[str, ...], ...] = ()
    scripts: tuple[tuple[str, ...], ...] = ()
    ollama_models: tuple[str, ...] = ()
    # It counts as installed when all of these exist.
    ready_files: tuple[str, ...] = ()
    ready_modules: tuple[str, ...] = ()
    # Things only the person can supply, such as a photo.
    user_files: tuple[str, ...] = ()
    # Needs the recording to clone and its transcript, wherever the voice itself looks for them.
    voice_recording: bool = False
    # Use: a voice in the Voice menu, or extra `serve` arguments when switched on.
    voice: str = ""
    serve_args: tuple[str, ...] = ()
    # Show what `serve` prints from the line starting with this, when there is more than
    # that one line, such as a pairing code.
    announce: str = ""

    def _path(self, cfg: LocalConfig, value: str) -> Path:
        # "{kokoro_path}/model.onnx" follows the location set in antitype-local.toml.
        return cfg.path(re.sub(r"\{(\w+)\}", lambda m: str(getattr(cfg, m[1])), value))

    def files_present(self, cfg: LocalConfig) -> bool:
        def there(value):
            path = self._path(cfg, value)
            return path.is_file() and path.stat().st_size > 0
        return all(there(f) for f in self.ready_files)

    def installed(self, cfg: LocalConfig) -> bool:
        return self.files_present(cfg) and all(importlib.util.find_spec(m) is not None for m in self.ready_modules)

    def missing_user_files(self, cfg: LocalConfig) -> list[Path]:
        missing = [p for p in (self._path(cfg, f) for f in self.user_files) if not p.is_file()]
        if self.voice_recording and find_voice_reference(cfg) is None:
            # Ask for them in the private folder, which OneDrive does not copy.
            missing += [private_folder(cfg) / name for name in ("voice_ref.wav", "voice_ref.txt")]
        return missing

    def enabled(self, settings: dict) -> bool:
        choice = settings.get("extras", {}).get(self.name)
        return choice if isinstance(choice, bool) else self.recommended and not self.sensitive


def _parse(path: Path) -> Component:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    known = {f.name for f in fields(Component)} - {"name"}
    if set(raw) - known:
        raise ValueError(f"unknown setting {', '.join(sorted(set(raw) - known))}")
    values = {}
    for key, value in raw.items():
        kind = Component.__dataclass_fields__[key].type
        if kind.startswith("tuple"):
            nested = kind.startswith("tuple[tuple")
            if not isinstance(value, list) or not all(
                    (isinstance(v, list) and v and all(isinstance(x, str) for x in v)) if nested else isinstance(v, str) for v in value):
                raise ValueError(f"{key} must be a list of {'lists of strings' if nested else 'strings'}")
            value = tuple(tuple(v) if nested else v for v in value)
        elif type(value).__name__ != kind:
            raise ValueError(f"{key} must be a {kind}")
        values[key] = value
    if values.get("packages_mb", 0) > values.get("download_mb", 0):
        raise ValueError("packages_mb is part of download_mb, so it cannot be larger")
    if not values.get("title"):
        raise ValueError("title is missing")
    if values.get("sensitive") and (values.get("recommended") or not values.get("warning")):
        raise ValueError("a sensitive extra needs a warning and cannot be recommended")
    return Component(name=path.stem, **values)


def load_components(root: Path) -> list[Component]:
    found = []
    for path in sorted((root / "components").glob("*.toml")):
        try:
            found.append(_parse(path))
        except (OSError, ValueError, TypeError) as exc:
            raise LauncherError(f"components/{path.name}: {exc}") from exc
    return found


def voice_choices(components: list[Component], cfg: LocalConfig) -> list[Component]:
    return [c for c in components if c.voice and c.installed(cfg)]


def serve_arguments(cfg: LocalConfig, components: list[Component], settings: dict) -> list[str]:
    """Turn the tray choices into arguments for `antitype_local serve`."""
    ready = voice_choices(components, cfg)
    usable = {c.voice for c in ready if not c.missing_user_files(cfg)} | {"system", "off"}
    voice = settings.get("voice", "auto")
    if voice not in usable:
        # Automatic: a voice set by hand in antitype-local.toml wins, then a recommended extra.
        voice = next((c.voice for c in ready if c.recommended and c.voice in usable), "system")
        if cfg.voice_provider != "system":
            voice = cfg.voice_provider
    arguments = ["--no-browser", "--voice", voice]
    if settings.get("preload", True):
        arguments.append("--preload-brain")
    for component in components:
        if component.serve_args and component.enabled(settings) and component.installed(cfg):
            arguments.extend(component.serve_args)
    return arguments
