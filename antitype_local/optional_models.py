"""Explicit, verified setup of optional local voice and streaming model assets.

Never imported by inference paths for downloading. Staged files are kept in the
ignored data directory and only promoted after validation; existing models are
never overwritten.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import hashlib
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import tarfile
import tempfile

from .config import LocalConfig

KOKORO_RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-multi-lang-v1_0.tar.bz2"
KOKORO_SHA256 = "60703707bc05ccd48d60e1eb723f38b07d6e474795a0b6a588d7220400e0f7a4"
KOKORO_BYTES = 349_886_476
KOKORO_DIRECTORY = "kokoro-multi-lang-v1_0"


def sha256_file(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _inside(root: Path, path: Path) -> Path:
    """Resolve existing symlinks/junctions before any staging or promotion."""
    root = root.resolve()
    path = path.resolve()
    if path == root or not path.is_relative_to(root):
        raise ValueError("Optional model path must remain inside the project.")
    return path


@contextmanager
def optional_setup_lock(cfg: LocalConfig):
    """Prevent concurrent setup commands sharing resumable partial paths.

    The OS releases the lock if the installer exits; the empty lock file is
    intentionally kept in the ignored cache so no user files are deleted.
    """
    cache = _inside(cfg.root, cfg.root / "data" / "local-models" / ".antitype-downloads")
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / "setup.lock"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Unexpected optional setup lock path.")
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another Antitype optional model setup is running; wait for it to finish.") from exc
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _download_kokoro(archive: Path) -> None:
    """Resume only within our dedicated partial-download location and verify bytes."""
    if archive.is_symlink() or (archive.exists() and not archive.is_file()):
        raise ValueError("Unexpected Kokoro archive path; refusing to overwrite it.")
    if archive.exists() and archive.stat().st_size >= KOKORO_BYTES:
        if archive.stat().st_size == KOKORO_BYTES and sha256_file(archive) == KOKORO_SHA256:
            return
        raise ValueError(f"Existing Kokoro archive has the wrong size or SHA-256. Preserve or move it aside: {archive}")
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        raise RuntimeError("curl is required for the optional Kokoro model download.")
    print("Downloading verified Kokoro release (about 350 MB; interrupted downloads can resume).", flush=True)
    result = subprocess.run([curl, "--disable", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
                             "--retry", "3", "--retry-delay", "2", "--connect-timeout", "15", "--max-time", "900",
                             "--max-filesize", str(KOKORO_BYTES),
                             "--continue-at", "-", "--output", str(archive), KOKORO_RELEASE], check=False)
    if result.returncode:
        raise RuntimeError(f"Kokoro download incomplete (curl exit {result.returncode}); rerun setup to resume.")
    if not archive.is_file() or archive.stat().st_size != KOKORO_BYTES or sha256_file(archive) != KOKORO_SHA256:
        raise ValueError(f"Kokoro archive did not match the verified release; it was not extracted: {archive}")


def _extract_kokoro(archive: Path, staging: Path) -> Path:
    """Extract only regular files/directories from a bounded single-root archive."""
    entries: set[str] = set()
    total = 0
    with tarfile.open(archive, "r:bz2") as tar:
        for count, member in enumerate(tar, 1):
            name = member.name
            p = PurePosixPath(name)
            windows = PureWindowsPath(name)
            if (count > 30_000 or p.is_absolute() or not p.parts or p.parts[0] != KOKORO_DIRECTORY
                    or ".." in p.parts or "\\" in name or ":" in name or windows.anchor
                    or any(PureWindowsPath(part).is_reserved() or part.endswith((".", " ")) for part in p.parts)
                    or not (member.isdir() or member.isreg())):
                raise ValueError("Unsafe or unexpected entry in Kokoro archive.")
            key = "/".join(p.parts).casefold()
            if key in entries:
                raise ValueError("Duplicate Kokoro archive entry.")
            entries.add(key)
            total += member.size
            if member.size < 0 or total > 2 * 1024**3:
                raise ValueError("Kokoro archive exceeded extraction limits.")
            _inside(staging, staging.joinpath(*p.parts))
            tar.extract(member, path=staging, filter="data")
    return _inside(staging, staging / KOKORO_DIRECTORY)


def _promote(root: Path, source: Path, target: Path) -> None:
    source = _inside(root, source)
    target = _inside(root, target)
    if target.exists() or not source.is_dir():
        raise ValueError(f"Cannot install optional model over existing path: {target}")
    # Same filesystem on Windows. No replacing an existing installation.
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)


def prefetch_kokoro(cfg: LocalConfig) -> Path:
    from .kokoro import check_kokoro_assets

    root = cfg.root.resolve()
    target = _inside(root, cfg.path(cfg.kokoro_path))
    if target.exists():
        check_kokoro_assets(cfg)
        print(f"Existing Kokoro assets present (original archive integrity not rechecked): {target}", flush=True)
        return target
    cache = _inside(root, root / "data" / "local-models" / ".antitype-downloads")
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / "kokoro-multi-lang-v1_0.tar.bz2.part"
    _download_kokoro(archive)
    # Random staging directory; no existing user files are cleared on failure.
    with tempfile.TemporaryDirectory(prefix="kokoro-stage-", dir=cache) as folder:
        staging = _inside(root, Path(folder))
        try:
            prepared = _extract_kokoro(archive, staging)
        except (tarfile.TarError, EOFError) as exc:
            raise RuntimeError("The verified Kokoro archive could not be extracted.") from exc
        check_kokoro_assets(replace(cfg, kokoro_path=prepared.relative_to(root).as_posix()))
        _promote(root, prepared, target)
    print(f"Verified Kokoro assets installed: {target}", flush=True)
    return target


def prefetch_sherpa(cfg: LocalConfig) -> Path:
    from .streaming_stt import SHERPA_REPO, SHERPA_REVISION, SHERPA_FILES, check_sherpa_assets

    root = cfg.root.resolve()
    target = _inside(root, cfg.path(cfg.sherpa_path))
    if target.exists():
        check_sherpa_assets(target)
        print(f"Existing Sherpa assets verified: {target}", flush=True)
        return target
    stage = _inside(root, root / "data" / "local-models" / ".antitype-downloads" / "sherpa-stage")
    stage.mkdir(parents=True, exist_ok=True)
    from huggingface_hub import snapshot_download

    print("Downloading pinned Sherpa English INT8 model (about 73 MB).", flush=True)
    snapshot_download(repo_id=SHERPA_REPO, revision=SHERPA_REVISION, token=False, local_dir=str(stage),
                      allow_patterns=[*SHERPA_FILES.values(), "README.md", "LICENSE", "LICENSE*"])
    check_sherpa_assets(stage)
    _promote(root, stage, target)
    print(f"Verified Sherpa assets installed: {target}", flush=True)
    return target
