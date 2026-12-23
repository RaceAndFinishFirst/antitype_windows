"""Local-only HTTP server. No CORS, no public binding, no remote assets."""
from __future__ import annotations

import base64
import binascii
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import secrets
import socket
import struct
import sys
from urllib.parse import parse_qs, urlsplit
from . import clone_setup, remote_enrollment, web_settings
from .runtime import Conversation, BusyError
from .stage import MAX_FRAME_BYTES, StageFullError
from .telemetry import Telemetry

WEB = Path(__file__).with_name("web")
LOG = logging.getLogger(__name__)
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "application/javascript; charset=utf-8"),
          "/face.js": ("face.js", "application/javascript; charset=utf-8"),
          "/word-clock.js": ("word-clock.js", "application/javascript; charset=utf-8"),
          "/vad.js": ("vad.js", "application/javascript; charset=utf-8"),
          "/avatar.js": ("avatar.js", "application/javascript; charset=utf-8"), "/styles.css": ("styles.css", "text/css; charset=utf-8"),
          "/stage": ("stage.html", "text/html; charset=utf-8"), "/stage.js": ("stage.js", "application/javascript; charset=utf-8"),
          "/stage.css": ("stage.css", "text/css; charset=utf-8"), "/stage-link.js": ("stage-link.js", "application/javascript; charset=utf-8"),
          "/personal.js": ("personal.js", "application/javascript; charset=utf-8"), "/personal.css": ("personal.css", "text/css; charset=utf-8"),
          "/settings.js": ("settings.js", "application/javascript; charset=utf-8"),
          "/settings.css": ("settings.css", "text/css; charset=utf-8"),
          "/diagnostics.js": ("diagnostics.js", "application/javascript; charset=utf-8"),
          "/diagnostics.css": ("diagnostics.css", "text/css; charset=utf-8"),
          "/clone-setup.js": ("clone-setup.js", "application/javascript; charset=utf-8"),
          "/clone-setup.css": ("clone-setup.css", "text/css; charset=utf-8"),
          "/pcm-worklet.js": ("pcm-worklet.js", "application/javascript; charset=utf-8")}

# Each route's exact JSON fields.
PERSONAL_ROUTES = {"/api/persona": {"name", "about", "style"}, "/api/persona/draft": {"samples"},
                   "/api/memory/enabled": {"enabled"}, "/api/memory/add": {"text"},
                   "/api/memory/forget": {"id"}, "/api/memory/clear": set()}


def _unique_object(pairs):
    """Reject ambiguous JSON objects rather than silently overwriting fields."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON field.")
        obj[key] = value
    return obj


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    # A page load opens many connections at once. Beyond the default queue of 5, Windows refuses them.
    request_queue_size = 64
    # On Windows this option would let another program listen on the same port.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, conversation: Conversation, port: int | None = None, face=None, settings_defaults=None):
        self.conversation = conversation
        self.face = face
        self.enrollment = remote_enrollment.EnrollmentGate()
        self.settings_grant = remote_enrollment.EnrollmentGate("module settings")
        self.settings_defaults = settings_defaults or conversation.cfg
        self.telemetry = Telemetry(conversation.cfg)
        self.token = secrets.token_urlsafe(32)
        # The stage page gets its own token, which can only watch.
        self.stage_token = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", conversation.cfg.port if port is None else port), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.host_value = f"127.0.0.1:{self.server_port}"

    def server_bind(self):
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        # The browser drops connections whenever a page closes or a reply is interrupted.
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server: LocalServer
    server_version = "AntitypeLocal"
    sys_version = ""
    timeout = 15

    def log_message(self, fmt, *args):
        # Deliberately omit paths/user-supplied text from logs.
        pass

    def _camera_allowed(self):
        return type(self.server) is LocalServer and urlsplit(self.path).path == "/"

    def _settings_context(self, data):
        personal = self.server.conversation.personal
        data["memory_enabled"] = personal.snapshot()["memory"]["enabled"] if personal is not None else None
        data["connect_enabled"] = self.server.enrollment.connected
        return data

    def _settings_snapshot(self):
        return self._settings_context(web_settings.snapshot(self.server.conversation.cfg, self.server.settings_defaults))

    def _settings_change(self, payload):
        return self._settings_context(web_settings.change(self.server.conversation.cfg, self.path, payload, self.server.settings_defaults))

    def _settings_permission_info(self):
        return self.server.settings_grant.host_status()

    def _settings_permission_change(self, payload):
        if payload:
            raise ValueError("Unexpected module settings permission fields.")
        if self.path == "/api/settings/remote/grant":
            return self.server.settings_grant.grant()
        if self.path == "/api/settings/remote/revoke":
            return self.server.settings_grant.revoke()
        raise remote_enrollment.EnrollmentDenied("Only a paired Global Connect device can unlock module settings.")

    def _enrollment_info(self):
        return self.server.enrollment.host_status()

    def _clone_status(self):
        return clone_setup.snapshot(self.server.conversation.cfg)

    def _clone_save(self, payload):
        return clone_setup.save(self.server.conversation.cfg, self.path, payload)

    def _enrollment_change(self, payload):
        if payload:
            raise ValueError("Unexpected training permission fields.")
        if self.path == "/api/clone/remote/grant":
            return self.server.enrollment.grant()
        if self.path == "/api/clone/remote/revoke":
            return self.server.enrollment.revoke()
        raise remote_enrollment.EnrollmentDenied("Only a paired Global Connect device can unlock training.")

    def _send_headers(self, code: int, content_type: str, length: int | None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        camera = "(self)" if self._camera_allowed() else "()"
        self.send_header("Permissions-Policy", f"microphone=(self), camera={camera}, geolocation=()")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        try:
            self._send_headers(code, content_type, len(body))
            self.wfile.write(body)
        except ConnectionError:
            pass  # The page closed before the answer was ready.

    def _json(self, code: int, body: dict):
        self._send(code, json.dumps(body, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _stream_events(self, events) -> None:
        """Send turn events as one JSON object per line, as they happen.

        Errors before the first event propagate and become normal HTTP errors.
        """
        try:
            event = next(events)
            # HTTP/1.0: the response ends when the connection closes.
            self._send_headers(200, "application/x-ndjson; charset=utf-8", None)
            while event is not None:
                if event["type"] == "audio":
                    if self.server.face is not None:
                        event["face_job"] = self.server.face.submit(event["audio"])
                    event = {**event, "audio_b64": base64.b64encode(event["audio"]).decode("ascii")}
                    del event["audio"]
                self._write_event(event)
                try:
                    event = next(events, None)
                except (ValueError, RuntimeError, ImportError, OSError) as exc:
                    event = {"type": "error", "error": str(exc) or "Local inference failed."}
                except Exception:
                    LOG.exception("Unexpected local streaming error")
                    event = {"type": "error", "error": "Local inference failed. See the local terminal for details."}
        except (ConnectionError, TimeoutError):
            pass  # The page went away or interrupted; closing the generator stops the turn.
        finally:
            events.close()

    def _write_event(self, event: dict) -> None:
        self.wfile.write(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n")
        self.wfile.flush()

    def _valid_host(self) -> bool:
        if self.headers.get_all("Host") != [self.server.host_value]:
            self._json(403, {"error":"Use the exact loopback URL printed by Antitype."})
            return False
        return True

    def _valid_token(self, expected: str | None = None) -> bool:
        headers = self.headers.get_all("X-Local-Token", [])
        if len(headers) != 1:
            return False
        try:
            return secrets.compare_digest(headers[0], expected or self.server.token)
        except TypeError:
            # compare_digest(str, str) rejects non-ASCII input.
            return False

    def do_GET(self):
        if not self._valid_host():
            return
        if self.path == "/api/status":
            cfg = self.server.conversation.cfg
            self._json(200, {"mode":"local", "model":cfg.model, "voice":cfg.voice_provider,
                             "max_recording_seconds":cfg.max_recording_seconds, "max_input_chars":cfg.max_input_chars,
                             "preview_provider":cfg.preview_provider, "end_silence_ms":cfg.end_silence_ms,
                             "face":self.server.face is not None, "desktop":False})
            return
        if self.path == "/api/progress":
            # Same-origin GETs may omit Origin, but the launch token is required.
            origins = self.headers.get_all("Origin", [])
            if origins not in ([], [self.server.origin]) or not self._valid_token():
                self._json(403, {"error":"Local request authorization failed."})
                return
            sample = self.server.telemetry.snapshot()
            self._json(200, {**self.server.conversation.progress(), "preload": self.server.conversation.preload_status(), **sample})
            return
        if self.path == "/api/stage/events":
            if self.headers.get_all("Origin", []) not in ([], [self.server.origin]) or not self._valid_token(self.server.stage_token):
                self._json(403, {"error":"Local request authorization failed."})
                return
            try:
                self._stream_events(self.server.conversation.stage.watch())
            except StageFullError as exc:
                self._json(409, {"error":str(exc)})
            return
        if self.path in ("/api/settings", "/api/settings/portrait"):
            if self.headers.get_all("Origin", []) not in ([], [self.server.origin]) or not self._valid_token():
                self._json(403, {"error":"Local request authorization failed."})
                return
            try:
                if self.path == "/api/settings/portrait":
                    body, kind = web_settings.portrait(self.server.conversation.cfg)
                    self._send(200, body, kind)
                else:
                    self._json(200, self._settings_snapshot())
            except remote_enrollment.EnrollmentDenied as exc:
                self._json(403, {"error":str(exc)})
            except ValueError as exc:
                self._json(400, {"error":str(exc)})
            except (RuntimeError, OSError):
                self._json(503, {"error":"Local settings could not be read."})
            return
        if self.path in ("/api/clone/status", remote_enrollment.STATUS, remote_enrollment.SETTINGS_STATUS):
            if self.headers.get_all("Origin", []) not in ([], [self.server.origin]) or not self._valid_token():
                self._json(403, {"error":"Local request authorization failed."})
                return
            try:
                self._json(200, self._settings_permission_info() if self.path == remote_enrollment.SETTINGS_STATUS else self._enrollment_info() if self.path == remote_enrollment.STATUS else self._clone_status())
            except remote_enrollment.EnrollmentDenied as exc:
                self._json(403, {"error":str(exc)})
            return
        if self.path == "/api/personal":
            origins = self.headers.get_all("Origin", [])
            if origins not in ([], [self.server.origin]) or not self._valid_token():
                self._json(403, {"error":"Local request authorization failed."})
                return
            personal = self.server.conversation.personal
            if personal is None:
                self._json(404, {"error":"Personality and memory are not available in this session."})
                return
            self._json(200, personal.snapshot())
            return
        if self.path.startswith("/api/face/"):
            self._face()
            return
        # Ignore query parameters on the launcher page; the stage also takes display options.
        page = urlsplit(self.path).path
        route = STATIC.get(page if page in ("/", "/stage") else self.path)
        if route is None:
            self._json(404, {"error":"Not found."})
            return
        name, content_type = route
        body = (WEB/name).read_bytes()
        if name == "index.html":
            body = body.replace(b"__LOCAL_TOKEN__", self.server.token.encode("ascii")).replace(b"__CLONE_SETUP_DIALOG__", (WEB/"clone-setup-dialog.html").read_bytes()).replace(b"__SETTINGS_DIALOG__", (WEB/"settings-dialog.html").read_bytes()).replace(b"__DIAGNOSTICS_DIALOG__", (WEB/"diagnostics-dialog.html").read_bytes())
        elif name == "stage.html":
            body = body.replace(b"__STAGE_TOKEN__", self.server.stage_token.encode("ascii"))
        self._send(200, body, content_type)

    def _stage_frame(self) -> None:
        """One JPEG of the lifelike face, sent as raw bytes because they come often."""
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get_content_type() != "image/jpeg" or self.headers.get_all("Transfer-Encoding") is not None
                or len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit()):
            self._json(415, {"error":"Expected a JPEG with a fixed length."})
        elif not 1 <= int(lengths[0]) <= MAX_FRAME_BYTES:
            self._json(413, {"error":"The picture is too large."})
        else:
            try:
                self._json(200, self.server.conversation.stage.set_frame(self.rfile.read(int(lengths[0]))))
            except ValueError as exc:
                self._json(400, {"error":str(exc)})

    def _personal(self, payload: dict) -> dict:
        """Change the personality or saved memory; returns the new state to show."""
        conversation = self.server.conversation
        personal = conversation.personal
        if personal is None:
            raise ValueError("Personality and memory are not available in this session.")
        if set(payload) != PERSONAL_ROUTES[self.path]:
            raise ValueError("Unexpected request fields.")
        if self.path == "/api/persona/draft":
            return {"style": conversation.draft_style(payload["samples"])}
        if self.path == "/api/persona":
            personal.save_persona(payload)
        elif self.path == "/api/memory/enabled":
            personal.set_memory_enabled(payload["enabled"])
        elif self.path == "/api/memory/add":
            personal.add_note(payload["text"])
        elif self.path == "/api/memory/forget":
            personal.forget(payload["id"])
        elif self.path == "/api/memory/clear":
            personal.clear_memory()
        return personal.snapshot()

    def _face(self):
        """Face status as JSON; frames as a u32 header length, a JSON header, then the JPEGs."""
        origins = self.headers.get_all("Origin", [])
        if origins not in ([], [self.server.origin]) or not self._valid_token():
            self._json(403, {"error":"Local request authorization failed."})
            return
        face, url = self.server.face, urlsplit(self.path)
        if face is None or url.path not in ("/api/face/status", "/api/face/idle", "/api/face/frames"):
            self._json(404, {"error":"Not found."})
            return
        if url.path == "/api/face/status":
            self._json(200, face.status())
            return
        query = parse_qs(url.query)
        numbers = {key: values[0] for key, values in query.items()
                   if len(values) == 1 and values[0].isascii() and values[0].isdigit() and len(values[0]) <= 9}
        expected = {"from"} if url.path == "/api/face/idle" else {"from", "job"}
        if set(query) != expected or set(numbers) != expected:
            self._json(400, {"error":"Invalid face frame request."})
            return
        start = int(numbers["from"])
        header, frames = face.idle(start) if "job" not in expected else face.frames(int(numbers["job"]), start)
        head = json.dumps({**header, "sizes":[len(frame) for frame in frames]}).encode("ascii")
        self._send(200, struct.pack(">I", len(head)) + head + b"".join(frames), "application/octet-stream")

    def do_POST(self):
        if not self._valid_host():
            return
        if self.headers.get_all("Origin") != [self.server.origin] or not self._valid_token():
            self._json(403, {"error":"Local request authorization failed."})
            return
        if self.path == "/api/stage/frame":
            self._stage_frame()
            return
        if self.path not in ("/api/stage/report", "/api/turn", "/api/turn/stream", "/api/interrupt", "/api/reset", "/api/partial", "/api/partial/reset", "/api/face/cancel", *PERSONAL_ROUTES, *clone_setup.ROUTES, *web_settings.ROUTES, *remote_enrollment.HOST_ROUTES, *remote_enrollment.DEVICE_ROUTES, *remote_enrollment.SETTINGS_HOST_ROUTES, *remote_enrollment.SETTINGS_DEVICE_ROUTES):
            self._json(404, {"error":"Not found."})
            return
        if (len(self.headers.get_all("Content-Type", [])) != 1 or
                self.headers.get_content_type() != "application/json" or
                self.headers.get_all("Transfer-Encoding") is not None):
            self._json(415, {"error":"Expected a JSON request with a fixed length."})
            return
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                raise ValueError("Expected one valid Content-Length.")
            size = int(lengths[0])
            # 30 seconds of mono 16kHz PCM + base64 overhead.
            if not 1 <= size <= 1_400_000:
                self._json(413, {"error":"Request exceeds recording limit."})
                return
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError("Incomplete JSON body.")
            try:
                payload = json.loads(raw, object_pairs_hook=_unique_object)
            except RecursionError as exc:
                raise ValueError("JSON body is nested too deeply.") from exc
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object.")
            if self.path == "/api/reset":
                if payload:
                    raise ValueError("Reset does not accept parameters.")
                self.server.conversation.reset()
                self._json(200, {"ok":True})
                return
            if self.path == "/api/face/cancel":
                if set(payload) != {"through"} or type(payload["through"]) is not int or not 0 <= payload["through"] < 2**32:
                    raise ValueError("Expected only the last face job to cancel.")
                if self.server.face is not None:
                    self.server.face.cancel(payload["through"])
                self._json(200, {"ok":True})
                return
            if self.path == "/api/partial":
                if (set(payload) not in ({"recording"}, {"recording", "recording_id", "sequence"}) or
                        not isinstance(payload["recording"], str) or not payload["recording"]):
                    raise ValueError("Expected a nonempty base64 WAV recording, with recording_id and sequence paired if provided.")
                if "recording_id" in payload and (not isinstance(payload["recording_id"], str) or type(payload["sequence"]) is not int):
                    raise ValueError("Preview requires a valid recording_id and integer sequence.")
                wav = base64.b64decode(payload["recording"], validate=True)
                transcript = self.server.conversation.preview(wav, recording_id=payload.get("recording_id"), sequence=payload.get("sequence"))
                self._json(200, {"transcript":transcript, "provisional":True})
                return
            if self.path == "/api/partial/reset":
                if set(payload) != {"recording_id"}:
                    raise ValueError("Expected only recording_id.")
                self.server.conversation.reset_preview(payload["recording_id"])
                self._json(200, {"ok":True})
                return
            if self.path == "/api/stage/report":
                self._json(200, self.server.conversation.stage.report(payload))
                return
            if self.path in web_settings.ROUTES:
                self._json(200, self._settings_change(payload))
                return
            if self.path in clone_setup.ROUTES:
                self._json(200, self._clone_save(payload))
                return
            if self.path in remote_enrollment.SETTINGS_HOST_ROUTES | remote_enrollment.SETTINGS_DEVICE_ROUTES:
                self._json(200, self._settings_permission_change(payload))
                return
            if self.path in remote_enrollment.HOST_ROUTES | remote_enrollment.DEVICE_ROUTES:
                self._json(200, self._enrollment_change(payload))
                return
            if self.path in PERSONAL_ROUTES:
                self._json(200, self._personal(payload))
                return
            if self.path == "/api/interrupt":
                if not {"turn_id"} <= set(payload) <= {"turn_id", "heard", "discard"}:
                    raise ValueError("Expected turn_id, with optional heard and discard.")
                self.server.conversation.interrupt(payload["turn_id"], heard=payload.get("heard"), discard=payload.get("discard", False))
                self._json(200, {"ok":True})
                return
            streaming = self.path == "/api/turn/stream"
            turn_id = payload.pop("turn_id", None) if streaming else None
            if set(payload) - {"message", "recording", "speak"}:
                raise ValueError("Unexpected request fields.")
            text = payload.get("message")
            recording = payload.get("recording")
            speak = payload.get("speak", True)
            if type(speak) is not bool:
                raise ValueError("speak must be a boolean.")
            if text is not None and not isinstance(text, str):
                raise ValueError("message must be a string.")
            if recording is not None and not isinstance(recording, str):
                raise ValueError("recording must be a base64 WAV string.")
            wav = base64.b64decode(recording, validate=True) if recording is not None else None
            if streaming:
                if self.server.face is not None:
                    self.server.face.cancel()  # Whatever the previous reply left behind.
                self._stream_events(self.server.conversation.stream_turn(turn_id=turn_id, text=text, audio=wav, speak=speak))
                return
            result = self.server.conversation.turn(text=text, audio=wav, speak=speak)
            audio = result.pop("audio")
            result["face_job"] = self.server.face.submit(audio) if audio and self.server.face is not None else None
            result["audio_b64"] = base64.b64encode(audio).decode("ascii") if audio else None
            self._json(200, result)
        except remote_enrollment.EnrollmentDenied as exc:
            self._json(403, {"error":str(exc)})
        except BusyError as exc:
            self._json(409, {"error":str(exc)})
        except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
            self._json(400, {"error":str(exc)})
        except (RuntimeError, ImportError, OSError) as exc:
            self._json(503, {"error":str(exc)})
        except Exception:
            LOG.exception("Unexpected local request error")
            self._json(500, {"error":"Local inference failed. See the local terminal for details."})
