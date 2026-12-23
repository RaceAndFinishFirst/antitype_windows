"""Global Connect: who may connect, what they can reach, and that it stays off by default."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from antitype_local import __main__ as cli, phone, remote_enrollment
from antitype_local.audio import pcm_wav
from antitype_local.config import LocalConfig
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer
from test_clone_setup import voice as sample_voice, jpeg

HOST = "my-pc.tail1234.ts.net:9443"
OWNER = "owner@example.com"


def conversation(root):
    brain = Mock()
    brain.stream.side_effect = lambda messages, cancel: iter(["Hello from your PC."])
    stt = Mock()
    stt.transcribe.return_value = "Hello"
    voice = Mock()
    voice.synthesize.return_value = pcm_wav(b"\x00\x01"*1600, 16000)
    return Conversation(LocalConfig(root), brain=brain, stt=stt, voice=voice)


class PhoneCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = self.root/"data"/"phone-paired.json"
        self.main = LocalServer(conversation(self.root), port=0)
        self.addCleanup(self.main.server_close)
        self.pairing = phone.Pairing(self.store)
        self.server = phone.PhoneServer(self.main, phone.Access(HOST, OWNER, None), self.pairing, 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, *, cookie=None, **changes):
        headers = {"Host": HOST, "Tailscale-User-Login": OWNER, "Origin": f"https://{HOST}", "Content-Type": "application/json",
                   "X-Local-Token": self.server.token, "Cookie": cookie}
        headers.update({name.replace("_", "-"): value for name, value in changes.items()})
        request = Request(f"http://127.0.0.1:{self.server.server_port}{path}", data=None if body is None else json.dumps(body).encode(),
                          headers={k: v for k, v in headers.items() if v is not None})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, response.read(), response.headers
        except HTTPError as error:
            return error.code, error.read(), error.headers

    def pair(self):
        status, _, headers = self.request("/api/pair", {"code": self.pairing.code})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";")[0], headers["Set-Cookie"]


class PhoneHttpTests(PhoneCase):
    def test_listens_on_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_only_the_owner_through_tailscale(self):
        cookie, _ = self.pair()
        self.assertEqual(self.request("/", cookie=cookie)[0], 200)
        for change in ({"Tailscale_User_Login": None}, {"Tailscale_User_Login": "guest@example.com"},
                       {"Tailscale_Funnel_Request": "?1"}, {"Host": "evil.example"}, {"Host": f"127.0.0.1:{self.server.server_port}"}):
            for path, body in (("/", None), ("/api/status", None), ("/api/reset", {}), ("/api/pair", {"code": "000000"})):
                self.assertEqual(self.request(path, body, cookie=cookie, **change)[0], 403, (change, path))

    def test_unpaired_phone_sees_only_the_pairing_page(self):
        status, body, _ = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Pair this device", body)
        self.assertNotIn(self.server.token.encode(), body)
        self.assertEqual(self.request("/pair.js")[0], 200)
        for path, sent in (("/api/status", None), ("/app.js", None), ("/word-clock.js", None), ("/api/turn/stream", {"message": "Hi", "turn_id": "a"})):
            for cookie in (None, f"{phone.COOKIE}=wrong", "\x01;;="):
                self.assertEqual(self.request(path, sent, cookie=cookie)[0], 403)

    def test_paired_phone_can_talk(self):
        cookie, sent = self.pair()
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, sent)
        page = self.request("/", cookie=cookie)[1]
        self.assertIn(self.server.token.encode(), page)
        self.assertIn(b'id="mic-level"', page)
        self.assertIn(b'id="settings-open"', page)
        self.assertIn(b'id="model-settings"', page)
        self.assertNotEqual(self.server.token, self.main.token)
        for path in ("/app.js", "/word-clock.js", "/vad.js", "/phone.js", "/phone.css", "/pcm-worklet.js", "/api/status"):
            self.assertEqual(self.request(path, cookie=cookie)[0], 200, path)
        status, body, _ = self.request("/api/turn/stream", {"message": "Hi", "turn_id": "a"}, cookie=cookie)
        events = [json.loads(line) for line in body.splitlines()]
        self.assertEqual((status, events[-1]["reply"]), (200, "Hello from your PC."))
        audio_event = next(event for event in events if event["type"] == "audio")
        self.assertEqual(audio_event["display_end"], len("Hello from your PC."))
        # The PC page continues the same conversation.
        self.assertEqual(len(self.main.conversation.history), 2)

    def test_paired_phone_still_needs_token_and_origin(self):
        cookie, _ = self.pair()
        for change in ({"X_Local_Token": "bad"}, {"X_Local_Token": self.main.token}, {"Origin": "https://evil.example"}, {"Origin": None}):
            self.assertEqual(self.request("/api/reset", {}, cookie=cookie, **change)[0], 403)
        self.assertEqual(self.request("/api/pair", {"code": "1"}, Origin="https://evil.example")[0], 403)

    def test_lifelike_face_needs_pairing_and_token(self):
        self.server.face = Mock()
        self.server.face.status.return_value = {"state": "ready"}
        self.assertEqual(self.request("/api/face/status")[0], 403)
        cookie, _ = self.pair()
        self.assertEqual(self.request("/api/face/status", cookie=cookie)[0], 200)
        self.assertEqual(self.request("/api/face/status", cookie=cookie, X_Local_Token="bad")[0], 403)
        self.assertEqual(self.request("/api/face/cancel", {"through": 1}, cookie=cookie)[0], 200)

    def test_allowed_routes_are_a_deliberate_choice(self):
        # Before adding one, check that a phone should reach it: never saved memory or computer control.
        self.assertEqual(phone.GET_API, {"/api/status", "/api/progress"})
        self.assertEqual(phone.POST_API, {"/api/turn/stream", "/api/interrupt", "/api/reset", "/api/partial", "/api/partial/reset",
                                          "/api/face/cancel", "/api/stage/report"})

    def test_other_routes_are_closed(self):
        cookie, _ = self.pair()
        for path, body in (("/api/turn", {"message": "Hi"}), ("/api/persona", {}), ("/api/memory/clear", {}), ("/api/personal", None), ("/api/clone/remote/grant", {}), ("/api/clone/remote/revoke", {}), ("/api/settings/portrait", None), ("/api/settings/remote/grant", {}), ("/api/settings/remote/revoke", {}), ("/../phone.py", None)):
            self.assertEqual(self.request(path, body, cookie=cookie)[0], 404, path)

    def test_code_works_once_and_guessing_closes_pairing(self):
        code = self.pairing.code
        self.assertEqual(self.request("/api/pair", {"code": f"{code[:3]} {code[3:]}"})[0], 200)
        self.assertEqual(self.request("/api/pair", {"code": code})[0], 403)
        self.pairing.code = "123456"
        for _ in range(phone.MAX_WRONG_CODES):
            self.assertEqual(self.request("/api/pair", {"code": "654321"})[0], 403)
        self.assertEqual(self.request("/api/pair", {"code": "123456"})[0], 403)
        for body in ({}, {"code": 1}, [], {"code": "1"*300}):
            self.assertEqual(self.request("/api/pair", body)[0], 400)

    def test_pairing_survives_a_restart_without_storing_the_key(self):
        cookie, _ = self.pair()
        key = cookie.split("=", 1)[1]
        self.assertNotIn(key, self.store.read_text(encoding="utf-8"))
        again = phone.Pairing(self.store)
        self.assertTrue(again.known(key))
        self.assertIsNone(again.code)
        self.assertIsNotNone(phone.Pairing(self.store, new_phone=True).code)
        self.store.write_text('{"broken": 1}', encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "damaged"):
            phone.Pairing(self.store)


class RemoteEnrollmentTests(PhoneCase):
    def setUp(self):
        super().setUp()
        private = patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "private")})
        private.start(); self.addCleanup(private.stop)
        threading.Thread(target=self.main.serve_forever, daemon=True).start()
        self.addCleanup(self.main.shutdown)

    def local(self, route, body=None, **changes):
        headers = {"Origin": self.main.origin, "X-Local-Token": self.main.token,
                   "Content-Type": "application/json", **changes}
        req = Request(self.main.origin + route, data=None if body is None else json.dumps(body).encode(), headers=headers)
        try:
            with urlopen(req, timeout=5) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def test_remote_modules_require_independent_host_grant(self):
        cookie,_=self.pair()
        # A training code must not authorize access to module settings.
        for route,body in (("/api/settings",None),("/api/settings/save",{}),("/api/settings/reset",{})):
            self.assertEqual(self.request(route,body,cookie=cookie)[0],403)
        status,training_grant=self.local("/api/clone/remote/grant",{})
        self.assertEqual(status,200)
        training=training_grant["code"]
        self.assertEqual(self.request("/api/clone/remote/unlock",{"code":training},cookie=cookie)[0],200)
        self.assertEqual(self.request("/api/settings",cookie=cookie)[0],403)
        self.assertEqual(self.request(remote_enrollment.SETTINGS_STATUS,cookie=cookie,X_Local_Token="invalid")[0],403)
        self.assertEqual(self.local("/api/settings/remote/grant",{},**{"X-Local-Token":"bad"})[0],403)
        status,grant=self.local("/api/settings/remote/grant",{})
        self.assertEqual(status,200)
        self.assertNotIn("code",json.loads(self.request(remote_enrollment.SETTINGS_STATUS,cookie=cookie)[1]))
        self.assertEqual(self.request("/api/settings/remote/unlock",{"code":grant["code"]},cookie=cookie,Origin="https://evil.example")[0],403)
        self.assertEqual(self.request("/api/settings/remote/unlock",{"code":grant["code"]},cookie=cookie)[0],200)
        with patch("antitype_local.web_settings._models",return_value=([],False)):
            status,body,_=self.request("/api/settings",cookie=cookie)
            self.assertEqual(status,200)
            data=json.loads(body)
            self.assertIsNone(data["memory_enabled"])
            old=data["active"]["end_silence_ms"]
            new=900 if old!=900 else 1000
            change={"revision":data["revision"],"changes":{"end_silence_ms":new}}
            self.assertEqual(self.request("/api/settings/save",{**change,"changes":{"hands_enabled":True}},cookie=cookie)[0],400)
            status,body,_=self.request("/api/settings/save",change,cookie=cookie)
            self.assertEqual(status,200)
            saved=json.loads(body)
            self.assertEqual(saved["pending"]["end_silence_ms"],new)
            self.assertEqual(self.main.conversation.cfg.end_silence_ms,old)
            self.assertTrue(saved["restart_required"])
            # A second paired device cannot use the first device's grant.
            self.pairing.code="123456"
            other,_=self.pair()
            self.assertEqual(self.request("/api/settings",cookie=other)[0],403)
            self.assertEqual(self.request("/api/settings/portrait",cookie=cookie)[0],404)
            self.assertEqual(self.request("/api/personal",cookie=cookie)[0],404)
            self.assertEqual(self.local("/api/settings/remote/revoke",{})[0],200)
            self.assertEqual(self.request("/api/settings/reset",{"revision":saved["revision"]},cookie=cookie)[0],403)
            self.assertEqual(self.main.conversation.cfg.end_silence_ms,old)

    def test_direct_paired_access_is_locked_until_separate_host_code(self):
        from base64 import b64encode
        cookie, _ = self.pair()
        page, body, headers = self.request("/", cookie=cookie)
        self.assertEqual(page, 200)
        self.assertIn(b'id="clone-setup-open"', body)
        self.assertIn("camera=(self)", headers["Permissions-Policy"])
        self.assertIn("camera=()", self.request("/")[2]["Permissions-Policy"])
        for route, body in (("/api/clone/status", None), ("/api/clone/voice", sample_voice()),
                            ("/api/clone/photo", {"photo":b64encode(jpeg()).decode(),"authorized":True})):
            self.assertEqual(self.request(route, body, cookie=cookie)[0], 403)
        self.assertFalse((self.root/"private").exists())

        status, grant = self.local("/api/clone/remote/grant", {})
        self.assertEqual(status, 200)
        self.assertEqual(len(grant["code"]), 6)
        phone_status = json.loads(self.request(remote_enrollment.STATUS, cookie=cookie)[1])
        self.assertNotIn("code", phone_status)
        self.assertTrue(phone_status["available"])
        self.assertFalse(phone_status["unlocked"])
        self.assertEqual(self.request("/api/clone/remote/unlock", {"code":grant["code"]}, cookie=cookie, X_Local_Token="bad")[0], 403)
        self.assertEqual(self.request("/api/clone/remote/unlock", {"code":grant["code"]}, cookie=cookie)[0], 200)
        self.assertEqual(self.request("/api/clone/status", cookie=cookie)[0], 200)
        self.assertEqual(self.request("/api/clone/remote/grant", {}, cookie=cookie)[0], 404)
        self.assertEqual(self.request("/api/clone/voice", sample_voice(authorized=False), cookie=cookie)[0], 400)
        self.assertEqual(self.request("/api/clone/voice", sample_voice(), cookie=cookie, Origin="https://evil.example")[0], 403)
        self.assertEqual(self.request("/api/clone/voice", sample_voice(), cookie=cookie)[0], 200)
        self.assertEqual(self.request("/api/clone/photo", {"photo":b64encode(jpeg()).decode(),"authorized":True}, cookie=cookie)[0], 200)
        private = self.root/"private"/"Antitype"
        self.assertTrue((private/"voice-reference.json").exists())
        self.assertTrue((private/"face.jpg").exists())
        self.assertEqual(self.main.conversation.history, [])

        # Another already-paired device has its own cookie; the shared phone page token is not enough.
        self.pairing.code = "123456"
        other, _ = self.pair()
        self.assertEqual(self.request("/api/clone/voice", sample_voice(), cookie=other)[0], 403)
        self.assertEqual(self.request("/api/clone/remote/unlock", {"code":grant["code"]}, cookie=other)[0], 403)
        self.assertEqual(self.local("/api/clone/remote/revoke", {})[0], 200)
        self.assertEqual(self.request("/api/clone/photo", {"photo":b64encode(jpeg()).decode(),"authorized":True}, cookie=cookie)[0], 403)

    def test_host_permission_actions_require_host_token_and_origin(self):
        cookie, _ = self.pair()
        for route in ("/api/clone/remote/grant", "/api/clone/remote/revoke"):
            self.assertEqual(self.local(route, {}, **{"X-Local-Token":self.server.token})[0], 403)
            self.assertEqual(self.local(route, {}, Origin="https://evil.example")[0], 403)
            self.assertEqual(self.request(route, {}, cookie=cookie)[0], 404)
        self.assertEqual(self.request(remote_enrollment.STATUS)[0], 403)
        self.assertEqual(self.request(remote_enrollment.STATUS, cookie=cookie, X_Local_Token="bad")[0], 403)

    def test_unlock_is_rate_limited_and_device_can_close_its_grant(self):
        cookie, _ = self.pair()
        _, grant = self.local("/api/clone/remote/grant", {})
        wrong = "000000" if grant["code"] != "000000" else "111111"
        for _ in range(remote_enrollment.MAX_ATTEMPTS):
            self.assertEqual(self.request("/api/clone/remote/unlock", {"code":wrong}, cookie=cookie)[0], 403)
        self.assertEqual(self.request("/api/clone/remote/unlock", {"code":grant["code"]}, cookie=cookie)[0], 403)
        _, grant = self.local("/api/clone/remote/grant", {})
        self.assertEqual(self.request("/api/clone/remote/unlock", {"code":grant["code"]}, cookie=cookie)[0], 200)
        self.assertEqual(self.request("/api/clone/remote/end", {}, cookie=cookie)[0], 200)
        self.assertEqual(self.request("/api/clone/status", cookie=cookie)[0], 403)


class EnrollmentGateTests(unittest.TestCase):
    def test_expiration_and_new_grant_invalidate_the_previous_device(self):
        gate = remote_enrollment.EnrollmentGate()
        with self.assertRaises(remote_enrollment.EnrollmentDenied):
            gate.grant()
        gate.connected = True
        with patch("antitype_local.remote_enrollment.time.monotonic", return_value=100):
            grant = gate.grant()
            gate.unlock("device-a", grant["code"])
            self.assertEqual(gate.authorized("device-a", lambda: "ok"), "ok")
            with self.assertRaises(remote_enrollment.EnrollmentDenied):
                gate.authorized("device-b", lambda: "wrong")
        with patch("antitype_local.remote_enrollment.time.monotonic", return_value=701):
            self.assertFalse(gate.device_status("device-a")["unlocked"])
            with self.assertRaises(remote_enrollment.EnrollmentDenied):
                gate.authorized("device-a", lambda: "expired")
            grant = gate.grant()
            gate.unlock("device-b", grant["code"])
            self.assertEqual(gate.authorized("device-b", lambda: "new"), "new")
            with self.assertRaises(remote_enrollment.EnrollmentDenied):
                gate.authorized("device-a", lambda: "old")


class TailscaleTests(unittest.TestCase):
    def access(self, status=None, serve=None):
        good = {"BackendState": "Running", "CertDomains": ["my-pc.tail1234.ts.net"], "User": {"7": {"LoginName": OWNER}},
                "Self": {"DNSName": "My-PC.tail1234.ts.net.", "UserID": 7}}
        answers = {"status": {**good, **(status or {})}, "serve": serve or {}}
        with patch.object(phone, "_find_tailscale", return_value="tailscale"), \
                patch.object(phone, "_read_tailscale", side_effect=lambda program, *arguments: answers[arguments[0]]):
            return phone.tailscale_access(8791)

    @staticmethod
    def site(address=HOST, proxy="http://127.0.0.1:8791"):
        return {"Web": {address: {"Handlers": {"/": {"Proxy": proxy}}}}}

    def test_gives_the_command_until_serve_is_set_up(self):
        access = self.access()
        self.assertEqual((access.host, access.owner), (HOST, OWNER))
        self.assertIn("serve --bg --https=9443 http://127.0.0.1:8791", access.command)
        self.assertIsNotNone(self.access(serve=self.site(proxy="http://127.0.0.1:3000")).command)
        self.assertIsNone(self.access(serve=self.site()).command)

    def test_refuses_public_or_unclear_setups(self):
        for status in ({"BackendState": "Stopped"}, {"CertDomains": None}, {"User": {}},
                       {"Self": {"DNSName": "my-pc.tail1234.ts.net.", "UserID": 7, "Tags": ["tag:server"]}}):
            with self.assertRaises(RuntimeError):
                self.access(status)
        public = "my-pc.tail1234.ts.net:443"
        funnel = {**self.site(public), "AllowFunnel": {public: True}}
        for serve in (funnel, {"Foreground": {"session": funnel}}):
            with self.assertRaisesRegex(RuntimeError, "Funnel"):
                self.access(serve=serve)

    def test_never_changes_tailscale(self):
        with patch.object(phone.subprocess, "run", return_value=Mock(returncode=0, stdout="{}")) as run:
            phone._read_tailscale("tailscale", "status")
            phone._read_tailscale("tailscale", "serve", "status")
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [["tailscale", "status", "--json"], ["tailscale", "serve", "status", "--json"]])


class LaunchTests(unittest.TestCase):
    def serve(self, *options):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder)/"antitype-local.toml"
            config.write_text('[voice]\nprovider = "off"\n', encoding="utf-8")
            with patch.object(cli, "LocalServer") as server, patch.object(phone, "start_phone") as start, patch("builtins.print"):
                server.return_value.__enter__.return_value.origin = "http://127.0.0.1:8790"
                self.assertEqual(cli.main(["--config", str(config), "serve", "--no-browser", *options]), 0)
            return start

    def test_off_unless_asked_for(self):
        self.serve().assert_not_called()
        self.assertFalse(self.serve("--phone").call_args.kwargs["new_phone"])
        self.assertTrue(self.serve("--pair-phone").call_args.kwargs["new_phone"])
        self.assertFalse(self.serve("--connect").call_args.kwargs["new_phone"])
        self.assertTrue(self.serve("--pair-connect").call_args.kwargs["new_phone"])


if __name__ == "__main__":
    unittest.main()
