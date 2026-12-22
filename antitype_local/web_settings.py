"""Typed, per-install browser preferences. Never changes credentials, paths,
network, computer control, providers outside the local profile, or a live engine.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile

from .audio import has_voice_reference
from .brain import OllamaBrain
from .config import LocalConfig
from .face import find_photo
from .launcher.components import load_components
from .launcher.state import try_lock

LOG = logging.getLogger(__name__)
FIELDS = {
    "model": str, "voice_provider": str, "kokoro_speaker": str, "preview_provider": str,
    "face_enabled": bool, "face_size": int, "face_renderer": str, "face_motion": str,
    "max_reply_tokens": int, "context_tokens": int, "max_history_turns": int,
    "end_silence_ms": int, "max_recording_seconds": int, "keep_alive": int,
    "whisper_threads": int, "max_chunk_chars": int,
    "preload_brain": bool, "release_after_turn": bool,
}
ROUTES = {"/api/settings/save", "/api/settings/reset"}
FILE_NAME = "web-settings.json"


def path(cfg):
    return cfg.root / "data" / FILE_NAME


def _validate(cfg, values):
    if not isinstance(values, dict) or set(values) - FIELDS.keys():
        raise ValueError("Unexpected settings. Only the local model controls can be changed.")
    if any(type(value) is not FIELDS[key] for key, value in values.items()):
        raise ValueError("Invalid settings value type.")
    return replace(cfg, **values).validated()


def _read(cfg):
    target = path(cfg)
    try:
        with target.open("rb") as source:
            raw = source.read(16385)
    except FileNotFoundError:
        return {}, "missing", False
    revision = hashlib.sha256(raw).hexdigest()
    try:
        if len(raw) > 16384:
            raise ValueError("Oversized preferences.")
        values = json.loads(raw)
        _validate(cfg, values)
        return values, revision, False
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return {}, revision, True


def apply_saved(cfg: LocalConfig) -> LocalConfig:
    try:
        values, _, damaged = _read(cfg)
        if damaged:
            raise ValueError
        return _validate(cfg, values)
    except (ValueError, OSError):
        LOG.warning("Ignored invalid saved browser settings; using launch defaults. Reset them on the settings page.")
        return cfg


def overrides(cfg):
    """Used by tray menu to show the next-start selection."""
    try:
        return _read(cfg)[0]
    except OSError:
        return {}


def _write(cfg, values):
    target = path(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, draft = tempfile.mkstemp(prefix=".web-settings-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(values, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(draft, target)
    finally:
        Path(draft).unlink(missing_ok=True)


def clear_overrides(cfg, keys):
    if not path(cfg).exists():
        return
    with try_lock(path(cfg).with_suffix(".lock")) as acquired:
        if not acquired:
            raise RuntimeError("Settings are being saved. Try again in a moment.")
        values, _, damaged = _read(cfg)
        if not damaged and any(key in values for key in keys):
            _write(cfg, {key: value for key, value in values.items() if key not in keys})


def _options(cfg):
    components = {c.name: c for c in load_components(cfg.root)}
    def installed(name):
        try:
            return name in components and components[name].installed(cfg)
        except (OSError, ValueError, ImportError):
            return False
    return {"system": True, "off": True, "flite": bool(shutil.which("ffmpeg")),
            "kokoro": installed("kokoro"), "qwen": installed("voice-clone") and has_voice_reference(cfg),
            "qwen_installed": installed("voice-clone"), "voice_sample": has_voice_reference(cfg),
            "sherpa": installed("live-captions"), "face": installed("face")}


def _models(cfg):
    """Only surface installed models with local weights, not cloud aliases."""
    try:
        rows = OllamaBrain(cfg)._request("/api/tags", timeout=3).get("models", [])
        names = set()
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or row.get("remote_model") or row.get("remote_host"):
                continue
            name = row.get("name") or row.get("model")
            if type(row.get("size")) is not int or row["size"] <= 0 or not isinstance(name, str):
                continue
            try:
                replace(cfg, model=name).validated()
            except ValueError:
                continue
            names.add(name)
        return sorted(names)[:100], True
    except (ValueError, RuntimeError, OSError):
        return [], False


def _fields(cfg):
    return {key:getattr(cfg, key) for key in FIELDS}


def snapshot(cfg, defaults=None, models=True):
    defaults = defaults or cfg
    values, revision, damaged = _read(defaults)
    pending = _validate(defaults, values)
    names, reachable = _models(cfg) if models else ([], False)
    return {"active": _fields(cfg), "pending": _fields(pending), "overrides": sorted(values),
            "revision": revision, "damaged": damaged, "restart_required": _fields(cfg) != _fields(pending),
            "models": names, "models_reachable": reachable, "ready": _options(cfg),
            "photo": find_photo(cfg) is not None}


def change(cfg, route, payload, defaults=None):
    defaults = defaults or cfg
    expected = {"revision", "changes"} if route == "/api/settings/save" else {"revision"}
    if route not in ROUTES or set(payload) != expected or not isinstance(payload["revision"], str):
        raise ValueError("Invalid settings request.")
    with try_lock(path(cfg).with_suffix(".lock")) as acquired:
        if not acquired:
            raise RuntimeError("Settings are being saved. Try again in a moment.")
        old, revision, damaged = _read(defaults)
        if payload["revision"] != revision:
            raise ValueError("Settings changed in another window. Reopen Settings and try again.")
        if route == "/api/settings/reset":
            path(cfg).unlink(missing_ok=True)
            return {"reset":True, "revision":"missing", "pending":_fields(defaults), "active":_fields(cfg)}
        if damaged:
            raise ValueError("Reset the damaged browser settings before saving again.")
        changes = payload["changes"]
        candidate = _validate(defaults, {**old, **changes}) if isinstance(changes, dict) else _validate(defaults, changes)
        ready = _options(cfg)
        previous = _validate(defaults, old)
        if candidate.model != previous.model:
            # Show verifies model metadata before it can become a startup preference.
            names, reachable = _models(cfg)
            if not reachable or candidate.model not in names:
                raise ValueError("Choose a model already installed locally in Ollama.")
            try:
                OllamaBrain(candidate).ensure_local_model()
            except RuntimeError as exc:
                raise ValueError("The selected model could not be verified as local.") from exc
        for field, name in (("voice_provider", candidate.voice_provider), ("preview_provider", candidate.preview_provider)):
            if getattr(candidate, field) != getattr(previous, field) and name != "whisper" and not ready.get(name):
                raise ValueError("Install this local component in the tray first (and save an authorized reference for Qwen).")
        if candidate.face_enabled and not previous.face_enabled and not ready["face"]:
            raise ValueError("Install Lifelike face from Extras in the tray first.")
        _write(cfg, {**old, **changes})
    return snapshot(cfg, defaults)


def portrait(cfg):
    photo = find_photo(cfg)
    if not photo:
        raise ValueError("No portrait saved. Add one in Set up my clone.")
    with photo.open("rb") as file:
        data = file.read(8_000_001)
    if len(data) > 8_000_000:
        raise ValueError("Portrait exceeds the preview size limit.")
    if data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
        return data, "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "image/png"
    raise ValueError("Preview requires a JPEG or PNG portrait.")
