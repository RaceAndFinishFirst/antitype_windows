"""Start the real app for a test, watching what it connects to.

python run_app.py NETWORK_LOG [--real-speech] -- <arguments of python -m antitype_local>

Every attempt by the app's own Python code to reach, look up or listen on
anything but this computer is refused and written to NETWORK_LOG. Native code
and helper programs are not seen here; on Windows, network-guard.ps1 covers them.
"""
from __future__ import annotations

import ipaddress
import logging
from pathlib import Path
import sys
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]


def is_this_computer(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def watch_network(log: Path) -> None:
    def hook(event: str, args: tuple) -> None:
        if event in ("socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"):
            address = args[1]
            if not isinstance(address, tuple):  # no address, or a Unix socket path
                return
            host = address[0]
        elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
            host = args[0]
        else:
            return
        if not is_this_computer(host):
            with log.open("a", encoding="utf-8") as file:
                file.write(f"{event} {host!r}\n")
            raise PermissionError(f"Test: the app tried to use the network ({event} {host!r}).")

    sys.addaudithook(hook)


def main() -> int:
    split = sys.argv.index("--")
    log, *flags = sys.argv[1:split]
    watch_network(Path(log))
    sys.path.insert(0, str(ROOT))
    from antitype_local.__main__ import main as antitype
    if "--real-speech" not in flags:
        import stand_ins
        from antitype_local.audio import QwenVoice, SystemVoice
        whisper = ModuleType("faster_whisper")
        whisper.WhisperModel = stand_ins.WhisperModel
        sys.modules["faster_whisper"] = whisper
        SystemVoice.synthesize = QwenVoice.synthesize = stand_ins.synthesize
    return antitype(sys.argv[split + 1:])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
