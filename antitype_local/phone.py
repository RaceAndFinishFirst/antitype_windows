"""Optional Global Connect access, off unless serve is started with --connect.

A second loopback-only server that expects Tailscale Serve in front of it.
Tailscale Serve provides the HTTPS browsers need for the microphone, and
says who is asking. This module only reads Tailscale's state; it never changes it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import hashlib
from http.cookies import CookieError, SimpleCookie
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
import secrets
import shutil
import subprocess
import threading
from .server import Handler, LocalServer, STATIC, WEB
from . import clone_setup, remote_enrollment, web_settings

# Tailscale Funnel (public internet access) only works on 443, 8443 and 10000,
# so an address on this port cannot be made public by accident.
HTTPS_PORT = 9443
COOKIE = "__Host-antitype-phone"
MAX_WRONG_CODES = 5
MAX_PHONES = 10
PHONE_STATIC = {"/phone.js": ("phone.js", "application/javascript; charset=utf-8"),
                "/pair.js": ("pair.js", "application/javascript; charset=utf-8"),
                "/phone.css": ("phone.css", "text/css; charset=utf-8")}
BEFORE_PAIRING = {"/pair.js", "/phone.css", "/styles.css"}
GET_API = {"/api/status", "/api/progress"}
# Named one by one, so that routes added to the PC page never reach the phone by accident.
POST_API = {"/api/turn/stream", "/api/interrupt", "/api/reset", "/api/partial", "/api/partial/reset", "/api/face/cancel",
            "/api/stage/report"}  # lets the filming stage follow a phone call


@dataclass(frozen=True)
class Access:
    host: str  # as the browser sends it, including the port
    owner: str  # Tailscale login that may connect
    command: str | None  # what the user still has to run, if anything


def _find_tailscale() -> str:
    installed = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))/"Tailscale"/"tailscale.exe"
    found = str(installed) if installed.is_file() else shutil.which("tailscale")
    if not found:
        raise RuntimeError("Global Connect needs Tailscale on this PC. See PHONE.md.")
    return found


def _read_tailscale(program: str, *arguments: str) -> dict:
    try:
        result = subprocess.run([program, *arguments, "--json"], capture_output=True, encoding="utf-8", errors="replace", timeout=15)
        data = json.loads(result.stdout or "{}") if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        data = None
    if not isinstance(data, dict):
        raise RuntimeError("Could not read Tailscale's status. Open Tailscale on this PC, sign in, and try again.")
    return data


def tailscale_access(port: int) -> Access:
    """Work out the phone's address and owner, and refuse anything public."""
    program = _find_tailscale()
    status = _read_tailscale(program, "status")
    this_pc = status.get("Self") or {}
    name = (this_pc.get("DNSName") or "").rstrip(".").lower()
    if status.get("BackendState") != "Running" or not name:
        raise RuntimeError("Tailscale is not connected on this PC. Sign in to it and try again.")
    owner = ((status.get("User") or {}).get(str(this_pc.get("UserID"))) or {}).get("LoginName") or ""
    if this_pc.get("Tags") or not owner:
        raise RuntimeError("This PC is not signed in to Tailscale as a person, so Global Connect cannot identify your devices.")
    if not status.get("CertDomains"):
        raise RuntimeError("Turn on HTTPS certificates for your Tailscale network first. See PHONE.md.")

    serve = _read_tailscale(program, "serve", "status")
    ready = False
    for config in (serve, *(serve.get("Foreground") or {}).values()):
        public = {address for address, on in (config.get("AllowFunnel") or {}).items() if on}
        for address, site in (config.get("Web") or {}).items():
            for path, target in (site.get("Handlers") or {}).items():
                if (target.get("Proxy") or "").rstrip("/") not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                    continue
                if address in public:
                    raise RuntimeError(f"Tailscale Funnel is publishing {address} to the internet. Turn Funnel off before using Global Connect.")
                ready = ready or (address.lower() == f"{name}:{HTTPS_PORT}" and path == "/")
    command = None if ready else f'& "{program}" serve --bg --https={HTTPS_PORT} http://127.0.0.1:{port}'
    return Access(f"{name}:{HTTPS_PORT}", owner, command)


class Pairing:
    """Phones that were given a code from this PC's screen. Only hashes are stored."""

    def __init__(self, path: Path, new_phone: bool = False):
        self.path = path
        self._lock = threading.Lock()
        try:
            self._phones = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
            if not isinstance(self._phones, list) or not all(isinstance(p["key_sha256"], str) for p in self._phones):
                raise ValueError
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f"{path} is damaged. Delete it and pair your device again.") from exc
        self.code = f"{secrets.randbelow(10**6):06}" if new_phone or not self._phones else None
        self._wrong = 0

    def known(self, key: str) -> bool:
        digest = hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()
        with self._lock:
            return any([secrets.compare_digest(digest.encode(), phone["key_sha256"].encode()) for phone in self._phones])

    def pair(self, code: str) -> str:
        """Exchange the code, which works once, for a key that the phone keeps."""
        with self._lock:
            if self.code is None:
                raise PermissionError("Pairing is closed. On your PC, restart Antitype with -PairConnect to get a new code.")
            if not secrets.compare_digest("".join(code.split()).encode(), self.code.encode()):
                self._wrong += 1
                if self._wrong >= MAX_WRONG_CODES:
                    self.code = None
                raise PermissionError("That code is not right. Check the Antitype window on your PC.")
            key = secrets.token_urlsafe(32)
            phones = [*self._phones, {"key_sha256": hashlib.sha256(key.encode()).hexdigest(), "paired": date.today().isoformat()}][-MAX_PHONES:]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            draft = self.path.with_suffix(".tmp")
            draft.write_text(json.dumps(phones, indent=2), encoding="utf-8")
            os.replace(draft, self.path)
            self._phones, self.code = phones, None
            return key


class PhoneServer(LocalServer):
    """Shares the conversation with the PC page, with its own token and fewer routes."""

    def __init__(self, main: LocalServer, access: Access, pairing: Pairing, port: int):
        super().__init__(main.conversation, port, face=main.face, settings_defaults=main.settings_defaults)
        self.RequestHandlerClass = PhoneHandler
        self.telemetry = main.telemetry
        self.enrollment = main.enrollment
        self.enrollment.connected = True
        self.settings_grant = main.settings_grant
        self.settings_grant.connected = True
        self.access, self.pairing = access, pairing
        self.host_value = access.host
        self.origin = f"https://{access.host}"


class PhoneHandler(Handler):
    server: PhoneServer
    new_key: str | None = None

    def end_headers(self):
        if self.new_key:
            self.send_header("Set-Cookie", f"{COOKIE}={self.new_key}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=31536000")
        super().end_headers()

    def _valid_host(self) -> bool:
        # Tailscale removes these headers from what the visitor sent and sets them itself.
        logins = self.headers.get_all("Tailscale-User-Login", [])
        if (self.headers.get_all("Host") != [self.server.host_value] or self.headers.get("Tailscale-Funnel-Request") is not None
                or len(logins) != 1 or logins[0].casefold() != self.server.access.owner.casefold()):
            self._json(403, {"error": "Only the owner's own Tailscale devices can open this."})
            return False
        return True

    def _paired_key(self) -> str | None:
        try:
            cookie = SimpleCookie("; ".join(self.headers.get_all("Cookie", []))).get(COOKIE)
        except CookieError:
            return None
        return cookie.value if cookie is not None and self.server.pairing.known(cookie.value) else None

    def _paired(self) -> bool:
        return self._paired_key() is not None

    def _camera_allowed(self):
        return urlsplit(self.path).path == "/" and self._paired()

    def _settings_context(self, data):
        # The selector is deliberately not an API for personal memory or saved media.
        data["memory_enabled"] = None
        data["connect_enabled"] = True
        return data

    def _settings_snapshot(self):
        return self.server.settings_grant.authorized(self._paired_key(), super()._settings_snapshot)

    def _settings_change(self, payload):
        parent = super()._settings_change
        return self.server.settings_grant.authorized(self._paired_key(), lambda: parent(payload))

    def _settings_permission_info(self):
        return self.server.settings_grant.device_status(self._paired_key())

    def _settings_permission_change(self, payload):
        device = self._paired_key()
        if self.path == "/api/settings/remote/unlock" and set(payload) == {"code"}:
            return self.server.settings_grant.unlock(device, payload["code"])
        if self.path == "/api/settings/remote/end" and not payload:
            return self.server.settings_grant.end(device)
        raise ValueError("Unexpected module settings permission fields.")

    def _enrollment_info(self):
        return self.server.enrollment.device_status(self._paired_key())

    def _clone_status(self):
        return self.server.enrollment.authorized(self._paired_key(), super()._clone_status)

    def _clone_save(self, payload):
        parent = super()._clone_save
        return self.server.enrollment.authorized(self._paired_key(), lambda: parent(payload))

    def _enrollment_change(self, payload):
        device = self._paired_key()
        if self.path == "/api/clone/remote/unlock" and set(payload) == {"code"}:
            return self.server.enrollment.unlock(device, payload["code"])
        if self.path == "/api/clone/remote/end" and not payload:
            return self.server.enrollment.end(device)
        raise ValueError("Unexpected training permission fields.")

    def do_GET(self):
        if not self._valid_host():
            return
        paired = self._paired()
        if urlsplit(self.path).path == "/":
            body = (WEB/("phone.html" if paired else "pair.html")).read_bytes()
            if paired:
                body = body.replace(b"__LOCAL_TOKEN__", self.server.token.encode("ascii")).replace(b"__CLONE_SETUP_DIALOG__", (WEB/"clone-setup-dialog.html").read_bytes()).replace(b"__SETTINGS_DIALOG__", (WEB/"settings-dialog.html").read_bytes()).replace(b"__DIAGNOSTICS_DIALOG__", (WEB/"diagnostics-dialog.html").read_bytes())
            self._send(200, body, "text/html; charset=utf-8")
        elif not paired and self.path not in BEFORE_PAIRING:
            self._json(403, {"error": "Pair this device first."})
        elif self.path in PHONE_STATIC:
            name, content_type = PHONE_STATIC[self.path]
            self._send(200, (WEB/name).read_bytes(), content_type)
        elif self.path in STATIC or self.path in GET_API or self.path in ("/api/clone/status", remote_enrollment.STATUS, "/api/settings", remote_enrollment.SETTINGS_STATUS) or self.path.startswith("/api/face/"):
            super().do_GET()
        else:
            self._json(404, {"error": "Not found."})

    def do_POST(self):
        if not self._valid_host():
            return
        if self.path == "/api/pair":
            self._pair()
        elif not self._paired():
            self._json(403, {"error": "Pair this device first."})
        elif self.path in POST_API or self.path in clone_setup.ROUTES or self.path in remote_enrollment.DEVICE_ROUTES or self.path in web_settings.ROUTES or self.path in remote_enrollment.SETTINGS_DEVICE_ROUTES:
            super().do_POST()
        else:
            self._json(404, {"error": "Not found."})

    def _pair(self) -> None:
        length = self.headers.get("Content-Length", "")
        if self.headers.get_all("Origin") != [self.server.origin] or self.headers.get_content_type() != "application/json":
            self._json(403, {"error": "Local request authorization failed."})
            return
        try:
            if not length.isascii() or not length.isdigit() or not 1 <= int(length) <= 200:
                raise ValueError
            payload = json.loads(self.rfile.read(int(length)))
            if not isinstance(payload, dict) or set(payload) != {"code"} or not isinstance(payload["code"], str):
                raise ValueError
        except ValueError:
            self._json(400, {"error": "Enter the 6-digit code."})
            return
        try:
            self.new_key = self.server.pairing.pair(payload["code"])
        except PermissionError as exc:
            self._json(403, {"error": str(exc)})
            return
        except OSError:
            self._json(503, {"error": "Your PC could not save the pairing."})
            return
        print("A device was paired.", flush=True)
        self._json(200, {"ok": True})


def start_phone(main: LocalServer, new_phone: bool = False) -> PhoneServer:
    """Start Global Connect in the background and tell the user how to connect."""
    cfg = main.conversation.cfg
    port = cfg.port + 1
    access = tailscale_access(port)
    pairing = Pairing(cfg.root/"data"/"phone-paired.json", new_phone)
    server = PhoneServer(main, access, pairing, port)
    threading.Thread(target=server.serve_forever, name="antitype-phone", daemon=True).start()
    lines = [f"Connect: {server.origin}  (only for {access.owner}'s Tailscale devices)"]
    if access.command:
        lines.append(f"To connect it, run this once in another PowerShell window:\n  {access.command}")
    if pairing.code:
        lines.append(f"Pairing code: {pairing.code[:3]} {pairing.code[3:]}")
    print("\n".join(lines), flush=True)
    return server
