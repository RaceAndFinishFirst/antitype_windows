"""Local enrollment. Never enters the chat pipeline or a hosted provider."""
from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path
import struct
import tempfile

import numpy as np

from .audio import enrollment_path, has_voice_reference, read_wav, pcm_wav
from .face import find_photo, private_folder
from .launcher.state import try_lock

MAX_VOICE_SECONDS = 25
MAX_VOICE_BYTES = 810_000
PREVIOUS_VOICE = "voice-reference.previous.json"
MAX_JPEG = 600_000
ROUTES = {"/api/clone/voice", "/api/clone/photo", "/api/clone/voice/restore"}


def snapshot(cfg):
    return {"voice_saved": has_voice_reference(cfg), "voice_previous": (private_folder(cfg) / PREVIOUS_VOICE).is_file(), "photo_saved": find_photo(cfg) is not None,
            "voice_active": cfg.voice_provider == "qwen", "face_active": cfg.face_enabled}


def _decode(value, max_bytes):
    if not isinstance(value, str) or not value or len(value) > 4 * ((max_bytes + 2) // 3):
        raise ValueError("Missing or oversized sample.")
    try:
        data = base64.b64decode(value, validate=True)
    except binascii.Error as exc:
        raise ValueError("Invalid sample encoding.") from exc
    if not 0 < len(data) <= max_bytes:
        raise ValueError("Missing or oversized sample.")
    return data


def _atomic(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, draft = tempfile.mkstemp(prefix=".enrollment-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(draft, path)
    finally:
        Path(draft).unlink(missing_ok=True)


def _jpeg(data: bytes) -> bytes:
    """Accept bounded, baseline camera/canvas JPEGs without private metadata.

    This checks the framing, dimensions and single scan; the face renderer
    subsequently decodes the portrait and checks whether a face is usable.
    """
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise ValueError("Expected a complete JPEG photo.")
    offset, dimensions = 2, None
    clean = bytearray(data[:2])
    while offset + 4 <= len(data):
        start = offset
        if data[offset] != 255:
            break
        marker = data[offset + 1]
        size = int.from_bytes(data[offset + 2:offset + 4], "big")
        offset += size + 2
        if size < 2 or offset > len(data):
            break
        if marker == 0xc0:
            if dimensions is not None or size != 17 or data[start + 4] != 8:
                break
            height, width = struct.unpack_from(">HH", data, start + 5)
            if not 256 <= min(width, height) <= max(width, height) <= 1024 or data[start + 9] != 3:
                raise ValueError("Choose a clear color photo at least 256 pixels across.")
            dimensions = (width, height)
        elif marker == 0xda:
            if dimensions is None or size != 12 or data[start + 4] != 3 or offset >= len(data) - 2:
                break
            # A canvas JPEG has one interleaved scan, byte-stuffed 0xff and optional restart markers.
            scan = data[offset:-2]
            i = 0
            while (i := scan.find(b"\xff", i)) != -1:
                if i + 1 >= len(scan) or scan[i + 1] not in (0, *range(0xd0, 0xd8)):
                    raise ValueError("Invalid JPEG photo scan.")
                i += 2
            clean.extend(data[start:])
            return bytes(clean)
        elif marker not in (0xdb, 0xc4, 0xdd, 0xfe, *range(0xe0, 0xf0)):
            break
        # Strip EXIF, comments, GPS and other optional application metadata;
        # preserve JFIF to indicate ordinary color interpretation.
        if marker not in (0xfe, *range(0xe1, 0xf0)) and (marker != 0xe0 or data[start + 4:start + 9] == b"JFIF\0"):
            clean.extend(data[start:offset])
    raise ValueError("Invalid or unsupported JPEG photo. Try taking the selfie again.")


def save(cfg, route, payload):
    if route == "/api/clone/voice":
        if set(payload) != {"recording", "transcript", "authorized"} or payload["authorized"] is not True:
            raise ValueError("Confirm permission and supply the recording and exact words.")
        text = payload["transcript"]
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 1000:
            raise ValueError("Enter the exact words spoken (up to 1,000 characters).")
        wav = _decode(payload["recording"], MAX_VOICE_BYTES)
        pcm, rate = read_wav(wav, MAX_VOICE_SECONDS)
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        if len(samples) < rate * 3:
            raise ValueError("Record at least 3 seconds; 8–12 seconds is recommended.")
        if np.sqrt(np.mean(samples ** 2)) < .003:
            raise ValueError("Recording is too quiet. Move closer to the microphone and try again.")
        if np.mean(np.abs(samples) >= .99) > .1:
            raise ValueError("Recording is clipping. Lower the microphone level and try again.")
        # Re-encode canonical WAV so arbitrary extra chunks are never retained.
        body = {"recording": base64.b64encode(pcm_wav(pcm, rate)).decode("ascii"), "transcript": text.strip()}
        target = enrollment_path(cfg)
        with try_lock(target.with_suffix(".lock")) as acquired:
            if not acquired:
                raise RuntimeError("Voice sample is being saved. Try again in a moment.")
            # Keep one previous *browser-enrolled* reference, privately, before
            # replacing it. Never copy a manual recording from a project folder.
            if target.is_file():
                with target.open("rb") as old:
                    previous = old.read(1_400_001)
                if len(previous) <= 1_400_000:
                    _atomic(target.with_name(PREVIOUS_VOICE), previous)
            _atomic(target, json.dumps(body, ensure_ascii=False).encode("utf-8"))
    elif route == "/api/clone/voice/restore":
        if set(payload) != {"authorized"} or payload["authorized"] is not True:
            raise ValueError("Confirm that you want to restore the previous reference.")
        target = enrollment_path(cfg)
        with try_lock(target.with_suffix(".lock")) as acquired:
            if not acquired:
                raise RuntimeError("Voice sample is being saved. Try again in a moment.")
            old = target.with_name(PREVIOUS_VOICE)
            if not old.is_file():
                raise ValueError("No previous browser-enrolled sample is available.")
            with old.open("rb") as source:
                previous = source.read(1_400_001)
            if len(previous) > 1_400_000:
                raise ValueError("Previous voice sample exceeds its limit.")
            # Validate the stored sample again before overwriting the active one.
            body = json.loads(previous)
            if not isinstance(body, dict) or set(body) != {"recording", "transcript"} or not isinstance(body["transcript"], str) or not 1 <= len(body["transcript"].strip()) <= 1000:
                raise ValueError("Previous voice sample is invalid.")
            pcm, rate = read_wav(_decode(body["recording"], MAX_VOICE_BYTES), MAX_VOICE_SECONDS)
            if len(pcm) < rate * 2 * 3:
                raise ValueError("Previous voice sample is too short.")
            _atomic(target, previous)
    elif route == "/api/clone/photo":
        if set(payload) != {"photo", "authorized"} or payload["authorized"] is not True:
            raise ValueError("Confirm permission and supply a photo.")
        _atomic(private_folder(cfg) / "face.jpg", _jpeg(_decode(payload["photo"], MAX_JPEG)))
    else:
        raise ValueError("Unknown enrollment action.")
    return snapshot(cfg)
