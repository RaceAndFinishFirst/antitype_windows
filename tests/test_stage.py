"""The relay behind the watch-only /stage page, and its HTTP routes."""
import base64
from http.client import HTTPConnection
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from antitype_local import stage
from antitype_local.config import LocalConfig
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer

SPEECH = {"type": "speech", "in_ms": 500, "fps": 30, "mouth": [0, 50, 80, 60] * 30}


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.relay = stage.StageRelay()

    def watch(self):
        events = self.relay.watch()
        self.addCleanup(events.close)
        return events, [next(events), next(events)]

    def test_reports_reach_every_viewer_in_order(self):
        self.assertEqual(self.relay.report({"type": "state", "state": "thinking"}), {"watching": False})
        first, opening = self.watch()
        second, _ = self.watch()
        self.assertEqual(opening, [{"type": "state", "state": "thinking"}, {"type": "face", "showing": False}])
        for report in ({"type": "state", "state": "speaking"}, SPEECH, {"type": "interrupted"}):
            self.assertEqual(self.relay.report(report), {"watching": True})
        for viewer in (first, second):
            events = [next(viewer) for _ in range(3)]
            self.assertEqual([e["type"] for e in events], ["state", "speech", "interrupted"])
            self.assertTrue(300 < events[1]["in_ms"] <= 500)

    def test_stage_opened_mid_sentence_joins_at_the_right_moment(self):
        self.relay.report({**SPEECH, "in_ms": -1000})
        self.relay.report({**SPEECH, "in_ms": -60_000})  # finished long ago
        events, _ = self.watch()
        self.assertTrue(-1200 < next(events)["in_ms"] <= -1000)
        self.relay.report({"type": "silence"})
        self.assertEqual(next(events)["type"], "silence")
        with patch.object(stage, "PING_SECONDS", 0.01):
            late, _ = self.watch()
            self.assertEqual(next(late), {"type": "ping"})

    def test_only_the_newest_face_picture_is_kept(self):
        events, _ = self.watch()
        jpeg = lambda n: b"\xff\xd8" + bytes([n])
        self.relay.set_frame(jpeg(0))  # ignored: no face is showing
        self.relay.report({"type": "face", "showing": True})
        for n in range(1, 4):
            self.relay.set_frame(jpeg(n))
        self.assertEqual(next(events), {"type": "face", "showing": True})
        self.assertEqual(base64.b64decode(next(events)["jpeg"]), jpeg(3))
        self.relay.report({"type": "face", "showing": False})
        self.assertEqual(next(events)["type"], "face")
        with patch.object(stage, "PING_SECONDS", 0.01):
            self.assertEqual(next(events)["type"], "ping")

    def test_rejects_bad_reports(self):
        bad = [{}, {"type": "text"}, {"type": []}, {"type": "state"}, {"type": "state", "state": "dancing"}, {"type": "silence", "x": 1},
               {"type": "face", "showing": 1}, {**SPEECH, "fps": 0}, {**SPEECH, "in_ms": 1.5}, {**SPEECH, "mouth": [1]},
               {**SPEECH, "mouth": [0, 101]}, {**SPEECH, "mouth": [True, 1]}, {**SPEECH, "mouth": [0] * 4002}]
        for report in bad:
            with self.subTest(report=str(report)[:60]), self.assertRaises(ValueError):
                self.relay.report(report)
        for picture in (b"", b"GIF89a", b"\xff\xd8" + bytes(stage.MAX_FRAME_BYTES)):
            with self.assertRaises(ValueError):
                self.relay.set_frame(picture)

    def test_viewers_are_limited_and_freed(self):
        viewers = [self.watch()[0] for _ in range(stage.MAX_VIEWERS)]
        with self.assertRaises(stage.StageFullError):
            next(self.relay.watch())
        viewers[0].close()
        self.watch()


class StageHttpTests(unittest.TestCase):
    def setUp(self):
        self.server = LocalServer(Conversation(LocalConfig(Path.cwd()), brain=object(), stt=object(), voice=object()), port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, token=None, kind="application/json"):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        headers = {"X-Local-Token": token or self.server.token, "Content-Type": kind}
        if method == "POST":
            headers["Origin"] = self.server.origin
        connection.request(method, path, body, headers)
        return connection.getresponse()

    def test_page_takes_options_and_gets_only_the_watching_token(self):
        for path in ("/stage", "/stage?transparent=1&hud=0"):
            page = self.request("GET", path)
            text = page.read().decode()
            self.assertEqual(page.status, 200)
            self.assertIn(self.server.stage_token, text)
            self.assertNotIn(self.server.token, text)
        self.assertEqual(self.request("GET", "/stagehand").status, 404)

    def test_watching_token_cannot_do_anything_else(self):
        token = self.server.stage_token
        self.assertEqual(self.request("POST", "/api/stage/report", '{"type":"silence"}', token).status, 403)
        self.assertEqual(self.request("POST", "/api/turn", '{"message":"hi"}', token).status, 403)
        self.assertEqual(self.request("GET", "/api/progress", token=token).status, 403)
        self.assertEqual(self.request("GET", "/api/stage/events").status, 403)

    def test_events_stream_to_the_stage(self):
        events = self.request("GET", "/api/stage/events", token=self.server.stage_token)
        line = lambda: json.loads(events.fp.readline())
        self.assertEqual([line()["type"], line()["type"]], ["state", "face"])
        self.assertEqual(json.load(self.request("POST", "/api/stage/report", json.dumps({"type": "face", "showing": True}))), {"watching": True})
        self.assertEqual(line(), {"type": "face", "showing": True})
        self.assertEqual(self.request("POST", "/api/stage/frame", b"\xff\xd8!", kind="image/jpeg").status, 200)
        self.assertEqual(line(), {"type": "frame", "jpeg": base64.b64encode(b"\xff\xd8!").decode()})

    def test_rejections(self):
        self.assertEqual(self.request("POST", "/api/stage/report", '{"type":"nope"}').status, 400)
        self.assertEqual(self.request("POST", "/api/stage/frame", b"\xff\xd8!").status, 415)
        self.assertEqual(self.request("POST", "/api/stage/frame", b"GIF", kind="image/jpeg").status, 400)
        self.assertEqual(self.request("POST", "/api/stage/frame", b"", kind="image/jpeg").status, 413)


if __name__ == "__main__":
    unittest.main()
