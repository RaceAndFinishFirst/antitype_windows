"""Shortcuts, new windows and message boxes on Windows."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from .session import CREATE_NO_WINDOW, child_environment

# Paths travel as environment variables, so no path can be read as PowerShell code.
_SHORTCUT = """
$ErrorActionPreference = 'Stop'
$path = Join-Path ([Environment]::GetFolderPath($env:ANTITYPE_FOLDER)) 'Antitype.lnk'
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
if ($link.TargetPath -and (Split-Path -Leaf $link.TargetPath) -ne 'pythonw.exe') { exit 0 }
$link.TargetPath = $env:ANTITYPE_TARGET
$link.Arguments = $env:ANTITYPE_ARGUMENTS
$link.WorkingDirectory = $env:ANTITYPE_ROOT
$link.IconLocation = $env:ANTITYPE_ICON
$link.Description = 'Start Antitype'
$link.Save()
"""


def windowless_python() -> str:
    return str(Path(sys.executable).with_name("pythonw.exe"))


def make_shortcut(root: Path, folder: str, arguments: str = "-m antitype_local.launcher tray") -> None:
    """folder is a Windows special folder name: Desktop, Programs or Startup."""
    from .tray import icon_image
    icon = root / "data" / "antitype.ico"
    if not icon.exists():
        icon_image("ready").save(icon, sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    env = child_environment(ANTITYPE_FOLDER=folder, ANTITYPE_TARGET=windowless_python(), ANTITYPE_ARGUMENTS=arguments,
                            ANTITYPE_ROOT=str(root), ANTITYPE_ICON=str(icon))
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _SHORTCUT], env=env, check=True,
                   stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, timeout=60)


def startup_shortcut() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup/Antitype.lnk"


def open_tray(root: Path) -> None:
    subprocess.Popen([windowless_python(), "-m", "antitype_local.launcher", "tray"], cwd=root, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def open_console(root: Path, *arguments: str) -> None:
    """Run a launcher command in its own visible window."""
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                      str(root / "scripts" / "antitype.ps1"), *arguments], cwd=root,
                     creationflags=subprocess.CREATE_NEW_CONSOLE)


def message(text: str, question: bool = False) -> bool:
    import ctypes
    # Yes/No with No as the default, or a plain notice. Always on top.
    flags = (0x4 | 0x30 | 0x100) if question else 0x40
    return ctypes.windll.user32.MessageBoxW(None, text, "Antitype", flags | 0x40000) == 6
