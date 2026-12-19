"""On-the-fly macOS webcam capture -> Anam One-Shot Avatar API (POST /v1/avatars)."""

from __future__ import annotations

import logging
import mimetypes
from pathlib import Path
import re
import subprocess
import time
from typing import Any

import requests
import tomlkit

logger = logging.getLogger(__name__)

ANAM_API_BASE = "https://api.anam.ai"
LAST_SNAP_ID_PATH = Path("data/last_snap_avatar_id.txt")
DEFAULT_SNAP_IMAGE_PATH = Path("data/avatar_snap.jpg")


def list_cameras() -> list[tuple[str, str]]:
    """List available macOS AVFoundation webcam devices (excluding screen capture)."""
    proc = subprocess.run(
        ["ffmpeg", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
        capture_output=True,
        text=True,
        check=False,
    )
    cameras: list[tuple[str, str]] = []
    in_video = False
    for line in proc.stderr.splitlines():
        if "AVFoundation video devices:" in line:
            in_video = True
            continue
        if "AVFoundation audio devices:" in line:
            break
        if not in_video:
            continue
        m = re.search(r"\[(\d+)\]\s+(.+)$", line)
        if not m:
            continue
        idx, name = m.group(1), m.group(2).strip()
        if "capture screen" in name.lower():
            continue
        cameras.append((idx, name))
    return cameras


def capture_webcam_photo(
    output_path: Path = DEFAULT_SNAP_IMAGE_PATH,
    *,
    camera: str = "0",
    countdown: int = 3,
) -> Path:
    """Capture a crisp, auto-exposure-settled JPEG frame from the macOS webcam."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    print(
        "\nFraming tip: look at the camera, relaxed neutral expression, closed mouth, "
        "hands out of frame, head + shoulders visible."
    )
    for sec in range(max(0, countdown), 0, -1):
        print(f"  Capturing in {sec}…", flush=True)
        time.sleep(1.0)
    print("  Hold still — warming up camera white balance (2s)…", flush=True)

    # Capture native Apple CoreVideo bgr0 (matches Photo Booth / OBS color pipeline;
    # avoids ffmpeg's uyvy422 default which lifts blacks to washed-out purple/green).
    # Discard the first 60 warmup frames (~2.0s) so USB webcam auto-white-balance settles.
    vf_filter = "select=eq(n\\,60)"
    attempts = [
        [
            "ffmpeg",
            "-y",
            "-f",
            "avfoundation",
            "-framerate",
            "30",
            "-video_size",
            "1920x1080",
            "-pixel_format",
            "bgr0",
            "-i",
            f"{camera}:none",
            "-vf",
            vf_filter,
            "-vframes",
            "1",
            "-q:v",
            "2",
            str(output_path),
        ],
        [
            "ffmpeg",
            "-y",
            "-f",
            "avfoundation",
            "-framerate",
            "30",
            "-pixel_format",
            "bgr0",
            "-i",
            f"{camera}:none",
            "-vf",
            vf_filter,
            "-vframes",
            "1",
            "-q:v",
            "2",
            str(output_path),
        ],
        [
            "ffmpeg",
            "-y",
            "-f",
            "avfoundation",
            "-framerate",
            "30",
            "-i",
            f"{camera}:none",
            "-vf",
            vf_filter,
            "-vframes",
            "1",
            "-q:v",
            "2",
            str(output_path),
        ],
    ]

    last_err = ""
    for cmd in attempts:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0 and output_path.is_file() and output_path.stat().st_size > 0:
            logger.info(
                "Captured webcam photo: %s (%d bytes)",
                output_path,
                output_path.stat().st_size,
            )
            return output_path
        last_err = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else f"rc={proc.returncode}"

    raise RuntimeError(
        f"Failed to capture webcam photo from camera {camera!r}: {last_err}. "
        "Check camera index with `antitype snap-avatar --list-cameras` and macOS Camera permissions."
    )


def create_anam_avatar(
    image_path: Path,
    *,
    api_key: str,
    display_name: str = "Antitype Clone",
    image_processing: str = "auto",
    poll_timeout_s: float = 180.0,
) -> dict[str, Any]:
    """Upload a single photo to Anam POST /v1/avatars and poll until ready."""
    if not image_path.is_file():
        raise FileNotFoundError(f"Avatar source image not found: {image_path}")

    headers = {"Authorization": f"Bearer {api_key}"}
    mime = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"

    logger.info("Uploading %s to Anam One-Shot Avatar API...", image_path)
    with image_path.open("rb") as fh:
        resp = requests.post(
            f"{ANAM_API_BASE}/v1/avatars",
            headers=headers,
            data={"displayName": display_name, "imageProcessing": image_processing},
            files={"imageFile": (image_path.name, fh, mime)},
            timeout=60,
        )

    if not resp.ok:
        raise RuntimeError(
            f"Anam POST /v1/avatars failed (HTTP {resp.status_code}): {resp.text}"
        )

    created = resp.json()
    avatar_id = str(created.get("id", "")).strip()
    if not avatar_id:
        raise RuntimeError(f"Anam POST /v1/avatars returned no id: {created}")

    logger.info("Created Anam avatar %s; polling until ready...", avatar_id)
    deadline = time.perf_counter() + poll_timeout_s
    while time.perf_counter() < deadline:
        check = requests.get(
            f"{ANAM_API_BASE}/v1/avatars/{avatar_id}",
            headers=headers,
            timeout=20,
        )
        if check.ok:
            info = check.json()
            status = str(info.get("status", "")).lower()
            if status in {"failed", "error", "rejected"}:
                raise RuntimeError(f"Anam avatar {avatar_id} failed: {info}")
            if status in {"ready", "active", "completed"} or (
                status not in {"pending", "processing", "creating", "queued"}
                and (
                    info.get("activeVersion")
                    or info.get("landscapeImageUrl")
                    or info.get("imageUrl")
                )
            ):
                logger.info("Anam avatar %s is ready!", avatar_id)
                return info
        time.sleep(2.0)

    logger.warning(
        "Timed out waiting for Anam avatar %s status after %.0fs; returning created ID anyway.",
        avatar_id,
        poll_timeout_s,
    )
    return created


def delete_anam_avatar(
    avatar_id: str, *, api_key: str, hard: bool = False
) -> bool:
    """Delete an ephemeral Anam avatar by ID."""
    url = f"{ANAM_API_BASE}/v1/avatars/{avatar_id}"
    if hard:
        url += "?hard=true"
    try:
        resp = requests.delete(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=20,
        )
        if resp.ok:
            logger.info("Cleaned up previous Anam snapshot avatar %s.", avatar_id)
            return True
        logger.warning(
            "Could not delete previous Anam avatar %s (HTTP %s): %s",
            avatar_id,
            resp.status_code,
            resp.text[:200],
        )
    except Exception as exc:
        logger.warning("Could not delete previous Anam avatar %s: %s", avatar_id, exc)
    return False


def save_avatar_id_to_config(
    avatar_id: str, config_path: Path = Path("antitype.toml")
) -> None:
    """Update [avatar].avatar_id in antitype.toml while preserving all comments/formatting."""
    doc = tomlkit.parse(config_path.read_text(encoding="utf-8"))
    if "avatar" not in doc:
        doc["avatar"] = tomlkit.table()
    doc["avatar"]["avatar_id"] = avatar_id
    config_path.write_text(tomlkit.dumps(doc), encoding="utf-8")


def snap_and_register_avatar(
    *,
    api_key: str,
    camera: str = "0",
    countdown: int = 3,
    image_path: Path | None = None,
    display_name: str = "Antitype Clone",
    save_to_config: bool = True,
    keep_previous: bool = False,
    config_path: Path = Path("antitype.toml"),
) -> str:
    """Capture (or read) a photo, create a one-shot Anam avatar, and optionally save/cleanup."""
    src_image = (
        image_path
        if image_path is not None
        else capture_webcam_photo(
            DEFAULT_SNAP_IMAGE_PATH, camera=camera, countdown=countdown
        )
    )
    info = create_anam_avatar(
        src_image, api_key=api_key, display_name=display_name
    )
    new_id = str(info["id"])

    prev_id = (
        LAST_SNAP_ID_PATH.read_text(encoding="utf-8").strip()
        if LAST_SNAP_ID_PATH.is_file()
        else ""
    )
    if not keep_previous and prev_id and prev_id != new_id:
        delete_anam_avatar(prev_id, api_key=api_key, hard=True)

    LAST_SNAP_ID_PATH.parent.mkdir(parents=True, exist_ok=True)
    LAST_SNAP_ID_PATH.write_text(new_id + "\n", encoding="utf-8")

    if save_to_config and config_path.is_file():
        save_avatar_id_to_config(new_id, config_path=config_path)
        logger.info("Saved avatar_id=%s to %s", new_id, config_path)

    return new_id
