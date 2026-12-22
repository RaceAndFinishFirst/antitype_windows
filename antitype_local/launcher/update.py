"""Get the newest version from GitHub. Runs only when the person asks for it.

data/ and .venv-local are never touched, so models, recordings and settings stay.
Every replaced file is kept in data/backups/.
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import io
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import zipfile

from .state import LauncherError, install_file

REPO = "RaceAndFinishFirst/antitype_windows"
ZIP_URL = f"https://codeload.github.com/{REPO}/zip/refs/heads/main"
RAW_URL = f"https://raw.githubusercontent.com/{REPO}"
VERSION = "scripts/version.txt"
MAX_BYTES = 200 * 1024 * 1024
# Edited by hand, so an edited copy is kept instead of being replaced.
SETTINGS = ("antitype-local.toml", "antitype.toml")
PRIVATE = ("data", ".venv-local", ".venv-face", ".venv", ".git", ".env")
# Unedited copies of the two files above from before version.txt existed.
OLD_SETTINGS = frozenset("""
007e9705ab3b915a6c1e8730bf3e878d781eaaadcc70678895a43dd4c91b5f21
0c3277a2a3c52381d78183374b7d9afcc18dd01c39371a5458236fcc8dee8e25
0f50c1cf373d10dfcf454a2335469f4ab9faf5ee883d17534734e0e1ea93ab98
12282357ab9ee2ea24a1038e181a15515ebe57a8f35bd823a9e912530585750a
1417ade2cb57e6d26bc424d732455bc5f9d84b3500ca5f3aca80a16cf7fe7c77
1ddb5486798952c185832e77f59a47c6e6b23f488703265e564d2e4078483e87
32a44fd05f462b3cf4994576e79d015187c09c264cf5b59062ec8a8e6a1c1d08
3b967369325de2bce638a85d82e3aafff43802b47184f8c918eec2f7077faaab
423c2aa6acd73a3b3fb14566087519a18e51ee46651501890be62b86f48a8e33
467d1ff4756b6eeb16ee1f14ca06ade65280806c7ce5a4a0aafd3464f6a9d246
49c5e6340a0f317a24e853f72c5e8c3afe870beddcb9a707932d77e189c6361b
56357b6bd65998af840a8a18c091151b665cdb8191beacc0290aa21239fda0a9
5bb46c2bd8b00a36188bdfa73781d96b48189fdc28bb58cd5f2fe49710b4abbf
5cf001958546180bd594773954e4a9b5c842b66bfa39fa6d1c7ee35d38da2693
8222c8e08a288e2a8eb9c2fecfc4dfe411018f06e318ce45111bb7b66c2d897e
894738a1e7d3599156aaa0d87d14e963fae1669beeb3fb07cb09ffe96a463704
90d25424852768d0decc593ae2de3c04e77b3ef74d4d86a78e9de24d919dae0b
b0422a933acd546e9e6e46cabff5536ae44da75bfaccc70a1980758062b0cc0e
b79305ff659c7fbd45cffe5e367cedd69b9dfeab0c9f4e8a3d0ab924665900e3
c0476bda282912642588a795bf4c89af0198f4f627e6762272564306634b5cd3
c6f2d35b62cdb8c01e51b6925da7441c858d1bab9336c6dcf69a4d322965639f
cd227083567e13f2788a5b70e00a5087de9f8491d9aebe5684a4fd0629dccf4e
f3e0dff7aa198d53253ea738a3485aa135e854f2813f4608bd4fbad4f59249c4
""".split())


def digest(content: bytes) -> str:
    # Windows line endings alone are not an edit.
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def download(url: str) -> bytes:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "antitype-updater"}), timeout=60) as reply:
            content = reply.read(MAX_BYTES + 1)
    except (OSError, urllib.error.URLError) as exc:
        raise LauncherError(f"Could not reach GitHub: {exc}") from exc
    if len(content) > MAX_BYTES:
        raise LauncherError("The download from GitHub is larger than expected, so nothing was changed.")
    return content


def read_archive(content: bytes) -> tuple[str, dict[str, bytes]]:
    """Return the commit and the files, refusing anything outside the app's own folder."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            commit = archive.comment.decode("ascii", "replace")
            entries = [i for i in archive.infolist() if not i.is_dir()]
            if sum(i.file_size for i in entries) > MAX_BYTES:
                raise LauncherError("The download from GitHub is larger than expected, so nothing was changed.")
            files = {}
            for entry in entries:
                parts = PurePosixPath(entry.filename).parts[1:]
                name = "/".join(parts)
                if (not parts or ".." in parts or "\\" in name or ":" in name or PureWindowsPath(name).anchor
                        or parts[0].casefold() in PRIVATE):
                    raise LauncherError("The download from GitHub has an unexpected file, so nothing was changed.")
                files[name] = archive.read(entry)
    except zipfile.BadZipFile as exc:
        raise LauncherError("The download from GitHub was damaged. Try again.") from exc
    if "Antitype.cmd" not in files or "antitype_local/launcher/__main__.py" not in files:
        raise LauncherError("The download from GitHub is not a complete copy of Antitype, so nothing was changed.")
    return commit, files


def installed_commit(root: Path) -> str:
    try:
        text = (root / VERSION).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""
    return text if len(text) == 40 and all(c in "0123456789abcdef" for c in text) else ""


def _edited(root: Path, name: str, current: bytes, shipped: dict[str, str]) -> bool:
    if name in shipped:
        return digest(current) != shipped[name]
    if digest(current) in OLD_SETTINGS:
        return False
    commit = installed_commit(root)
    if commit:
        try:
            return digest(download(f"{RAW_URL}/{commit}/{name}")) != digest(current)
        except LauncherError:
            pass
    return True


def apply(root: Path, files: dict[str, bytes]) -> tuple[list[str], list[str]]:
    """Swap in the new files. Returns (changed, settings files kept as they were)."""
    state = install_file(root)
    shipped = state.read().get("files", {})
    changed, kept = {}, []
    for name, content in files.items():
        target = root / name
        if target.is_file():
            current = target.read_bytes()
            if digest(current) == digest(content):
                continue
            if name in SETTINGS and _edited(root, name, current, shipped):
                kept.append(name)
                continue
        changed[name] = content
    # Files the last update brought that are gone now. Anything edited since is left alone.
    removed = [n for n, d in shipped.items()
               if n not in files and n not in SETTINGS and (root / n).is_file() and digest((root / n).read_bytes()) == d]

    base = root / "data" / "backups" / time.strftime("%Y%m%d-%H%M%S")
    backup = next(p for p in (base, *(base.with_name(f"{base.name}-{n}") for n in range(2, 100))) if not p.exists())
    incoming = backup / "incoming"
    for name, content in changed.items():
        path = incoming / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    touched: list[str] = []
    try:
        for name in [*changed, *removed]:
            target, saved = root / name, backup / "files" / name
            touched.append(name)
            if target.exists():
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, saved)
            if name in changed:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(incoming / name, target)
            else:
                target.unlink()
    except OSError as exc:
        for name in touched:
            saved = backup / "files" / name
            if saved.exists():
                shutil.copy2(saved, root / name)
            else:
                (root / name).unlink(missing_ok=True)
        raise LauncherError(f"A file could not be replaced, so the old version was put back: {exc}") from exc
    shutil.rmtree(incoming, ignore_errors=True)
    state.update(files={name: digest(content) for name, content in files.items()})
    return [*changed, *removed], kept


def _git(root: Path, *arguments: str) -> str:
    result = subprocess.run(["git", *arguments], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise LauncherError(f"Git could not update this copy: {(result.stderr or result.stdout).strip()}")
    return result.stdout.strip()


def update(root: Path, stop_app: Callable[[], None] = lambda: None) -> bool:
    """Return whether anything changed. The app is only stopped when there is something to change."""
    print("Looking for a newer version on GitHub...", flush=True)
    if (root / ".git").exists():
        # A developer's copy: move forward only, and never over local work.
        if _git(root, "branch", "--show-current") != "main":
            raise LauncherError("This copy is a Git checkout that isn't on the main branch, so it was left alone.")
        _git(root, "fetch", "origin", "main")
        if _git(root, "rev-list", "--count", "HEAD..FETCH_HEAD") == "0":
            print("You already have the newest version.")
            return False
        stop_app()
        _git(root, "merge", "--ff-only", "FETCH_HEAD")
        print("Updated.")
        return True
    commit, files = read_archive(download(ZIP_URL))
    if commit and commit == installed_commit(root):
        print("You already have the newest version.")
        return False
    stop_app()
    changed, kept = apply(root, files)
    for name in kept:
        print(f"Kept your edited {name}.")
    print(f"Updated {len(changed)} files. The old ones are in {root / 'data' / 'backups'}." if changed else "You already have the newest version.")
    return bool(changed)
