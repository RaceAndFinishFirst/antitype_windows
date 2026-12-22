"""Commands behind Antitype.cmd. Double-clicking it runs `open`."""
from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import webbrowser

from .components import load_components
from .install import read_config, ready_to_start, setup
from .session import child_environment, console_python, is_antitype
from .state import ROOT, LauncherError, install_file, show_request, tray_lock, tray_running, try_lock


def _open(quiet: bool = False) -> None:
    """Show the page if it is already up; otherwise make sure the tray icon runs."""
    from . import shell
    cfg = read_config(ROOT)
    if is_antitype(cfg.port):
        if not quiet:
            webbrowser.open(f"http://127.0.0.1:{cfg.port}")
        return
    if tray_running(ROOT):
        if not quiet:
            show_request(ROOT).touch()
            print("Antitype is starting.")
        return
    shell.open_tray(ROOT)
    print("Antitype is starting. Look for its robot icon near the clock.")


def _setup(arguments) -> None:
    from .tray import request_stop
    with try_lock(ROOT / "data" / "run" / "setup.lock") as free:
        if not free:
            raise LauncherError("Setup is already running in another window.")
        setup(ROOT, load_components(ROOT), arguments.extras, arguments.yes, lambda: request_stop(ROOT, tray_running))
        state = install_file(ROOT)
        if sys.platform == "win32" and not arguments.no_shortcuts and not state.read().get("shortcuts"):
            from . import shell
            try:
                for folder in ("Desktop", "Programs"):
                    shell.make_shortcut(ROOT, folder)
                state.update(shortcuts=True)
                print("Added Antitype to your desktop and Start menu.")
            except (OSError, subprocess.SubprocessError):
                print("The desktop shortcut could not be made. Double-click Antitype.cmd to start instead.")


def _tray(quiet: bool) -> None:
    from . import shell
    from .tray import run_tray
    logs = ROOT / "data" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=logs / "launcher.log", filemode="w", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        if not ready_to_start(ROOT):
            shell.open_console(ROOT)
            return
        with try_lock(tray_lock(ROOT)) as free:
            if free:
                run_tray(ROOT, show=not quiet)
        if not free:
            _open(quiet)
    except Exception as exc:
        # There is no window to print to.
        logging.exception("The tray icon stopped")
        shell.message(str(exc))
        raise SystemExit(1) from exc


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="Antitype.cmd", description="Install, start and update Antitype")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("open", help="Install if needed, then start (the default)")
    install = sub.add_parser("setup", help="Install what is missing, then start")
    install.add_argument("--with", dest="extras", action="append", default=[], metavar="EXTRA", help="Also install this extra from components/")
    install.add_argument("--yes", action="store_true", help="Don't ask before downloading")
    install.add_argument("--no-shortcuts", action="store_true")
    install.add_argument("--no-start", action="store_true")
    renew = sub.add_parser("update", help="Get the newest version from GitHub")
    renew.add_argument("--no-start", action="store_true")
    renew.add_argument("--yes", action="store_true", help="Don't wait for a key press if it fails")
    sub.add_parser("stop", help="Close Antitype")
    sub.add_parser("status", help="Say whether Antitype is running")
    tray = sub.add_parser("tray", help="Run the tray icon")
    tray.add_argument("--quiet", action="store_true", help="Don't open the browser")
    argv = sys.argv[1:] if argv is None else argv
    arguments = parser.parse_args(argv or ["open"])
    try:
        if arguments.command == "open":
            if not ready_to_start(ROOT):
                _setup(install_defaults(parser))
            _open()
        elif arguments.command == "setup":
            _setup(arguments)
            if not arguments.no_start:
                _open()
        elif arguments.command == "update":
            from .tray import request_stop
            from .update import update
            update(ROOT, lambda: request_stop(ROOT, tray_running))
            # A new process, so the new version decides what it needs.
            command = [console_python(), "-m", "antitype_local.launcher", "setup", "--yes"]
            if arguments.no_start:
                command.append("--no-start")
            return subprocess.run(command, cwd=ROOT, env=child_environment()).returncode
        elif arguments.command == "stop":
            from .tray import request_stop
            request_stop(ROOT, tray_running)
            print("Antitype is stopped.")
        elif arguments.command == "status":
            running = is_antitype(read_config(ROOT).port)
            print("Antitype is running." if running else "Antitype is not running.")
            return 0 if running else 1
        elif arguments.command == "tray":
            _tray(arguments.quiet)
    except LauncherError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled. Nothing was lost; double-click Antitype to continue.")
        return 1
    return 0


def install_defaults(parser: argparse.ArgumentParser) -> argparse.Namespace:
    return parser.parse_args(["setup"])


if __name__ == "__main__":
    raise SystemExit(main())
