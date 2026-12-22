"""Lifelike face tests with a stand-in renderer; the real one needs the models and a GPU."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from antitype_local.audio import pcm_wav
from antitype_local.config import LocalConfig, load_config
from antitype_local.face import Face, face_command
from antitype_local.__main__ import main as cli_main
from antitype_local.face_worker import TalkingFace, add_held_pose, portrait_box, read_message, serve, write_message
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer

# Uses the real worker loop with a fake model, in a real child process.
FAKE = '''
import os, sys, time
sys.path.insert(0, sys.argv[1])
from antitype_local.face_worker import Cancelled, serve
class Face:
    backend, size = "fake", 64
    def idle(self): return iter([b"idle0", b"idle1"])
    def warm_up(self): pass
    def speak(self, wav, cancelled):
        if wav.endswith(b"crash"): os._exit(3)
        if wav.endswith(b"bad"): raise ValueError("bad speech")
        def frames():
            for i in range(60):
                if cancelled(): raise Cancelled
                if wav.endswith(b"slow"): time.sleep(.05)
                yield b"f%d" % i
        return 60, frames()
serve(Face(), sys.stdin.buffer, sys.stdout.buffer)
'''


def cfg(**updates):
    return replace(LocalConfig(Path.cwd()), **updates)


def wait_state(face, state):
    deadline = time.monotonic() + 15
    while face.status()["state"] != state and time.monotonic() < deadline:
        time.sleep(.01)
    return face.status()


def collect(face, job):
    frames, header = [], {"done": False}
    while not header["done"]:
        header, batch = face.frames(job, len(frames))
        frames += batch
    return header, frames


class ProtocolTests(unittest.TestCase):
    def test_messages_round_trip_and_reject_bad_sizes(self):
        stream = BytesIO()
        write_message(stream, b"F", b"abc")
        write_message(stream, b"A")
        stream.seek(0)
        self.assertEqual(read_message(stream), (b"F", b"abc"))
        self.assertEqual(read_message(stream), (b"A", b""))
        self.assertIsNone(read_message(stream))
        with self.assertRaises(ValueError):
            read_message(BytesIO(struct.pack(">I", 2**31)))

    def test_portrait_box_is_square_and_inside_the_photo(self):
        for points, width, height in (([(400, 300), (600, 560)], 1000, 1500), ([(0, 0), (90, 90)], 100, 300), ([(900, 10), (990, 100)], 1000, 400)):
            x0, y0, x1, y1 = portrait_box(points, width, height)
            self.assertEqual(x1 - x0, y1 - y0)
            self.assertTrue(0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height)

    def test_a_nod_starts_and_ends_at_the_held_head_pose(self):
        nod = [{}, {"delta_pitch": 0.0}, {"delta_pitch": 1.5}, {"delta_pitch": 0.0, "delta_yaw": 1.0}, {}]
        self.assertEqual(add_held_pose(nod, {"delta_pitch": 2}),
                         [{}, {"delta_pitch": 2.0}, {"delta_pitch": 3.5}, {"delta_pitch": 2.0, "delta_yaw": 1.0}, {}])

    def test_half_rate_renders_every_second_frame_and_still_delivers_them_all(self):
        for batch in (1, 3):
            for count in (1, 2, 5, 8):
                with self.subTest(batch=batch, count=count):
                    face, asked, rendered = object.__new__(TalkingFace), [], []
                    face.np = Mock(concatenate=lambda parts: Mock(astype=lambda kind: list(parts)))
                    face.avatar = Mock(info={"f_s_lst": [None]})
                    face.render = lambda features, still, moved: rendered.extend(moved) or moved
                    face.render = Mock(side_effect=face.render, batch=batch)
                    face.compositor = ThreadPoolExecutor(max_workers=1)
                    face._picture, face._jpeg = (lambda crop: crop), (lambda frame: frame)
                    with face.compositor, patch("antitype_local.face_worker.frame_between", lambda a, b: (a + b) / 2):
                        frames = list(face._frames(count, lambda i: asked.append(i) or (i, i), lambda: False, 2))
                    self.assertEqual(asked, list(range(count)))  # The blink timer counts these calls.
                    self.assertEqual(rendered, list(range(0, count, 2)))
                    self.assertEqual(frames, [min(i, (count - 1) // 2 * 2) for i in range(count)])

    def test_worker_reports_a_failed_reply_and_continues(self):
        face = Mock(backend="fake", size=64)
        face.idle.return_value = []
        face.speak.side_effect = [ValueError("no"), (1, iter([b"x"]))]
        source, sink = BytesIO(), BytesIO()
        write_message(source, b"S", struct.pack(">I", 1) + b"wav")
        write_message(source, b"S", struct.pack(">I", 2) + b"wav")
        source.seek(0)
        # Keep input open until both jobs finish, as the parent process does.
        finished = threading.Event()
        class Open:
            def read(self, size):
                data = source.read(size)
                if not data:
                    finished.wait(5)
                return data
        original = sink.write
        def write(data):
            if data[4:5] == b"D":
                finished.set()
            return original(data)
        sink.write = write
        serve(face, Open(), sink)
        sink.seek(0)
        kinds = []
        while (message := read_message(sink)) is not None:
            kinds.append(message[0])
        self.assertEqual(kinds, [b"R", b"A", b"E", b"J", b"F", b"D"])


class FaceProcessTests(unittest.TestCase):
    def setUp(self):
        self.face = Face(cfg(), command=[sys.executable, "-c", FAKE, str(Path.cwd())])
        self.face.start()
        self.addCleanup(self.close)
        self.assertEqual(wait_state(self.face, "ready")["state"], "ready", self.face.status())

    def close(self):
        self.face.stop()
        for stream in (self.face._process.stdin, self.face._process.stdout):
            try:
                stream.close()
            except OSError:
                pass

    def test_idle_and_queued_speech_arrive_in_order(self):
        self.assertEqual(self.face.idle(0), ({"total": 2, "done": True}, [b"idle0", b"idle1"]))
        first, second = self.face.submit(b"one"), self.face.submit(b"two")
        for job in (first, second):
            header, frames = collect(self.face, job)
            self.assertEqual((header["total"], header["error"]), (60, None))
            self.assertEqual(frames, [b"f%d" % i for i in range(60)])

    def test_cancel_drops_speech_and_the_next_reply_still_works(self):
        slow, queued = self.face.submit(b"slow"), self.face.submit(b"slow")
        self.face.frames(slow, 0)
        started = time.monotonic()
        self.face.cancel()
        for job in (slow, queued):
            self.assertTrue(self.face.frames(job, 0)[0]["error"])
        self.assertEqual(len(collect(self.face, self.face.submit(b"next"))[1]), 60)
        self.assertLess(time.monotonic() - started, 2.5)

    def test_late_cancel_does_not_touch_the_next_reply(self):
        old = self.face.submit(b"slow")
        new = self.face.submit(b"new")
        self.face.cancel(old)
        self.assertEqual(len(collect(self.face, new)[1]), 60)

    def test_failed_reply_keeps_the_face_running(self):
        self.assertEqual(collect(self.face, self.face.submit(b"bad"))[0]["error"], "bad speech")
        self.assertEqual(self.face.status()["state"], "ready")

    def test_crash_falls_back_to_the_robot(self):
        self.assertTrue(collect(self.face, self.face.submit(b"crash"))[0]["error"])
        self.assertEqual(wait_state(self.face, "failed")["state"], "failed")
        self.assertIsNone(self.face.submit(b"one"))


class FaceSetupTests(unittest.TestCase):
    def test_missing_install_fails_without_raising(self):
        with tempfile.TemporaryDirectory() as root:
            face = Face(LocalConfig(Path(root)))
            face.start()
            self.assertEqual(face.status()["state"], "failed")
            self.assertIn("setup-face-windows.ps1", face.status()["reason"])
            self.assertIsNone(face.submit(b"wav"))
            face.stop()

    def test_command_uses_the_photo_only_when_present(self):
        with tempfile.TemporaryDirectory() as root:
            config = LocalConfig(Path(root))
            from antitype_local.face import face_python
            for path in (face_python(config), config.path(config.face_weights) / "MANIFEST.json"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            with patch.dict(os.environ, {"LOCALAPPDATA": str(Path(root) / "local")}):
                self.assertNotIn("--photo", face_command(config))
                self.assertNotIn("--half-rate", face_command(replace(config, voice_provider="kokoro")))
                self.assertIn("--half-rate", face_command(replace(config, voice_provider="qwen")))
                self.assertNotIn("--half-rate", face_command(replace(config, voice_provider="qwen", face_motion="full")))
                self.assertIn("--half-rate", face_command(replace(config, voice_provider="kokoro", face_motion="half")))
                photo = config.path(config.face_photo)
                photo.touch()
                self.assertIn(str(photo), face_command(config))
                private = Path(root) / "local" / "Antitype" / "face.jpg"
                private.parent.mkdir(parents=True)
                private.touch()
                command = face_command(config)
                self.assertIn(str(private), command)
                self.assertNotIn(str(photo), command)

    def test_check_video_is_saved_outside_the_project(self):
        with tempfile.TemporaryDirectory() as local, patch.dict(os.environ, {"LOCALAPPDATA": local}), \
                patch("antitype_local.face.run_check", return_value=0) as run:
            self.assertEqual(cli_main(["face-check"]), 0)
            self.assertEqual(run.call_args.args[1].parent, Path(local) / "Antitype")

    def test_config_section(self):
        self.assertFalse(load_config(Path("antitype-local.toml")).face_enabled)
        for bad in ({"face_photo": "../me.jpg"}, {"face_renderer": "cloud"}, {"face_size": 9000}, {"face_enabled": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cfg(**bad).validated()


class FaceServerTests(unittest.TestCase):
    def setUp(self):
        self.face = Mock()
        self.face.status.return_value = {"state": "ready"}
        self.face.idle.return_value = ({"total": 2, "done": True}, [b"aa", b"bbb"])
        self.face.frames.return_value = ({"total": 1, "done": True, "error": None}, [b"c"])
        self.face.submit.return_value = 7
        brain, voice = Mock(), Mock()
        brain.reply.return_value = "Hello."
        voice.synthesize.return_value = pcm_wav(b"\0\0" * 1600, 16000)
        self.server = LocalServer(Conversation(cfg(), brain=brain, stt=Mock(), voice=voice), port=0, face=self.face)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, token=True):
        headers = {"X-Local-Token": self.server.token} if token else {}
        if body is not None:
            headers.update({"Content-Type": "application/json", "Origin": self.server.origin})
        data = None if body is None else json.dumps(body).encode()
        with urlopen(Request(self.server.origin + path, data=data, headers=headers)) as response:
            return response.read()

    def test_frames_are_length_prefixed(self):
        body = self.request("/api/face/idle?from=0")
        size, = struct.unpack(">I", body[:4])
        self.assertEqual(json.loads(body[4:4 + size]), {"total": 2, "done": True, "sizes": [2, 3]})
        self.assertEqual(body[4 + size:], b"aabbb")
        self.request("/api/face/frames?job=7&from=3")
        self.face.frames.assert_called_once_with(7, 3)

    def test_token_and_query_are_checked(self):
        for path, token, code in (("/api/face/status", False, 403), ("/api/face/frames?job=1", True, 400), ("/api/face/frames?job=-1&from=0", True, 400),
                                  ("/api/face/idle?from=0&job=1", True, 400), ("/api/face/other", True, 404)):
            with self.subTest(path=path), self.assertRaises(HTTPError) as caught:
                self.request(path, token=token)
            self.assertEqual(caught.exception.code, code)
            caught.exception.close()

    def test_spoken_reply_carries_a_face_job_and_silent_reply_does_not(self):
        self.assertEqual(json.loads(self.request("/api/turn", {"message": "Hi"}))["face_job"], 7)
        self.assertIsNone(json.loads(self.request("/api/turn", {"message": "Hi", "speak": False}))["face_job"])
        self.assertEqual(self.face.submit.call_count, 1)
        self.request("/api/face/cancel", {"through": 7})
        self.face.cancel.assert_called_once_with(7)

    def test_streamed_speech_carries_face_jobs(self):
        self.server.conversation.brain.stream.return_value = iter(["Hello there."])
        lines = self.request("/api/turn/stream", {"turn_id": "t1", "message": "Hi"}).splitlines()
        audio = [event for event in map(json.loads, lines) if event["type"] == "audio"]
        self.assertTrue(audio)
        self.assertEqual([event["face_job"] for event in audio], [7] * len(audio))
        self.face.cancel.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
