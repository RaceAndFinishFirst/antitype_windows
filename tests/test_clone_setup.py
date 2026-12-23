"""Enrollment uses fixed local paths, explicit consent and no conversation turns."""
import base64
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from antitype_local.audio import has_voice_reference, load_voice_reference, pcm_wav, enrollment_path
from antitype_local.config import LocalConfig
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer


def voice(seconds=5, pcm=b"\x00\x10", **extra):
    return {"recording": base64.b64encode(pcm_wav(pcm * 16000 * seconds, 16000)).decode(),
            "transcript":"This is a test of the reference voice.", "authorized":True, **extra}


# A tiny structural synthetic JPEG fixture; browser tests exercise a real decoded picture.
def jpeg():
    return (b"\xff\xd8\xff\xe1\x00\x08secret"
            b"\xff\xc0\x00\x11\x08\x01\x00\x01\x00\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00"
            b"\xff\xda\x00\x0c\x03\x01\x00\x02\x00\x03\x00\x00\x3f\x00\x01\xff\xd9")


class CloneSetupTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        env=patch.dict(os.environ, {"LOCALAPPDATA":str(self.root/"local")})
        env.start(); self.addCleanup(env.stop)
        self.cfg=LocalConfig(self.root/"project")
        self.brain=Mock()
        self.stt=Mock()
        self.server=LocalServer(Conversation(self.cfg, brain=self.brain, stt=self.stt, voice=Mock()), port=0)
        thread=threading.Thread(target=self.server.serve_forever, daemon=True);thread.start()
        self.addCleanup(thread.join, 2);self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, **headers):
        headers={"Origin":self.server.origin,"X-Local-Token":self.server.token,"Content-Type":"application/json",**headers}
        request=Request(self.server.origin+path,data=None if body is None else json.dumps(body).encode(),headers=headers)
        try:
            with urlopen(request,timeout=5) as response:
                return response.status,response.read(),response.headers
        except HTTPError as exc:
            return exc.code,exc.read(),exc.headers

    def test_capture_permissions_are_local_page_only(self):
        self.assertIn("camera=(self)",self.call("/?utm_source=chatgpt.com")[2]["Permissions-Policy"])
        self.assertIn("camera=()",self.call("/stage")[2]["Permissions-Policy"])

    def test_voice_round_trip_and_atomic_retake(self):
        self.assertFalse(json.loads(self.call("/api/clone/status")[1])["voice_saved"])
        data=voice()
        self.assertEqual(self.call("/api/clone/voice",data)[0],200)
        self.assertTrue(has_voice_reference(self.cfg))
        self.assertEqual(load_voice_reference(self.cfg),(base64.b64decode(data["recording"]),data["transcript"]))
        first=enrollment_path(self.cfg).read_bytes()
        self.assertEqual(self.call("/api/clone/voice",voice(transcript=""))[0],400)
        self.assertEqual(enrollment_path(self.cfg).read_bytes(),first)
        self.assertEqual(self.call("/api/clone/voice",voice(transcript="Updated exact words."))[0],200)
        self.assertEqual(load_voice_reference(self.cfg)[1],"Updated exact words.")
        self.assertFalse(self.cfg.root.exists())
        self.assertEqual(self.server.conversation.history,[])
        self.brain.assert_not_called();self.stt.transcribe.assert_not_called()

    def test_extended_reference_keeps_one_previous_sample_and_restores_it(self):
        original=voice(transcript="The original authorized reference.")
        self.assertEqual(self.call("/api/clone/voice",original)[0],200)
        self.assertFalse(json.loads(self.call("/api/clone/status")[1])["voice_previous"])
        extended=voice(seconds=25,transcript="A longer authorized reference.")
        self.assertEqual(self.call("/api/clone/voice",extended)[0],200)
        self.assertEqual(load_voice_reference(self.cfg),(base64.b64decode(extended["recording"]),extended["transcript"]))
        self.assertTrue(json.loads(self.call("/api/clone/status")[1])["voice_previous"])
        backup=enrollment_path(self.cfg).with_name("voice-reference.previous.json")
        first=backup.read_bytes()
        self.assertEqual(self.call("/api/clone/voice",voice(seconds=26))[0],400)
        self.assertEqual(backup.read_bytes(),first)
        for body in ({},{"authorized":False}):
            self.assertEqual(self.call("/api/clone/voice/restore",body)[0],400)
        self.assertEqual(self.call("/api/clone/voice/restore",{"authorized":True},**{"X-Local-Token":"bad"})[0],403)
        self.assertEqual(self.call("/api/clone/voice/restore",{"authorized":True})[0],200)
        self.assertEqual(load_voice_reference(self.cfg),(base64.b64decode(original["recording"]),original["transcript"]))
        self.assertEqual(backup.read_bytes(),first)

    def test_consent_bounds_silence_path_and_token(self):
        sample=voice()
        for body in (voice(authorized=False),voice(authorized=1),voice(seconds=2),voice(seconds=26),
                     voice(pcm=b"\x00\x00"),voice(pcm=b"\x00\x80"),voice(transcript="x"*1001),
                     voice(recording="not WAV"),{**sample,"path":"../../escape"}):
            self.assertEqual(self.call("/api/clone/voice",body)[0],400)
        for path,body in (("/api/clone/status",None),("/api/clone/voice",sample),
                          ("/api/clone/photo",{"photo":base64.b64encode(jpeg()).decode(),"authorized":True})):
            self.assertEqual(self.call(path,body,Origin="https://evil.example")[0],403)
            self.assertEqual(self.call(path,body,**{"X-Local-Token":"bad"})[0],403)
        self.assertFalse((self.root/"local").exists())

    def test_photo_save_strips_metadata_and_rejects_invalid_retake(self):
        data={"photo":base64.b64encode(jpeg()).decode(),"authorized":True}
        photo=self.root/"local"/"Antitype"/"face.jpg"
        for body in ({**data,"authorized":False},{**data,"photo":"AA=="},{**data,"photo":base64.b64encode(jpeg()[:-2]).decode()}):
            self.assertEqual(self.call("/api/clone/photo",body)[0],400)
        self.assertEqual(self.call("/api/clone/photo",data)[0],200)
        self.assertNotIn(b"secret",photo.read_bytes())
        original=photo.read_bytes()
        self.assertEqual(self.call("/api/clone/photo",{**data,"photo":"Zg=="})[0],400)
        self.assertEqual(photo.read_bytes(),original)
        self.assertTrue(json.loads(self.call("/api/clone/status")[1])["photo_saved"])
