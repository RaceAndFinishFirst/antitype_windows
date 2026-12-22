"""Local typed settings are validated, staged until restart, and never expose remote controls."""
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from antitype_local.config import LocalConfig
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer
from antitype_local.web_settings import apply_saved, clear_overrides, path, snapshot


class WebSettingsTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        env=patch.dict(os.environ, {"LOCALAPPDATA":str(self.root/"private")});env.start();self.addCleanup(env.stop)
        self.cfg=LocalConfig(self.root/"app", voice_provider="off")
        self.server=LocalServer(Conversation(self.cfg, brain=Mock(), stt=Mock()), port=0)
        thread=threading.Thread(target=self.server.serve_forever, daemon=True);thread.start()
        self.addCleanup(thread.join, 2);self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)
        response={"models":[{"name":self.cfg.model,"size":123},
                            {"name":"gemma3:4b","size":500},
                            {"name":"bad:cloud","size":12},
                            {"name":"proxy:latest","size":12,"remote_host":"example"},
                            {"name":"missing:latest","size":0}]}
        fake=patch("antitype_local.web_settings.OllamaBrain");self.brain=fake.start();self.addCleanup(fake.stop)
        self.brain.return_value._request.return_value=response

    def call(self, route, body=None, **headers):
        headers={"Origin":self.server.origin,"X-Local-Token":self.server.token,"Content-Type":"application/json",**headers}
        req=Request(self.server.origin+route,data=None if body is None else json.dumps(body).encode(),headers=headers)
        try:
            with urlopen(req,timeout=5) as result:
                return result.status,result.read(),result.headers
        except HTTPError as error:
            return error.code,error.read(),error.headers

    def get(self):
        code, data, _=self.call("/api/settings");self.assertEqual(code,200)
        return json.loads(data)

    def save(self, changes, revision=None):
        return self.call("/api/settings/save",{"revision":self.get()["revision"] if revision is None else revision,"changes":changes})

    def test_settings_are_staged_and_restart_respects_values(self):
        state=self.get();self.assertFalse(state["restart_required"]);self.assertFalse(state["connect_enabled"]);self.assertIsNone(state["memory_enabled"])
        self.assertEqual(state["models"],["gemma3:4b",self.cfg.model])
        code,body,_=self.save({"model":"gemma3:4b","context_tokens":3072,"face_motion":"full","face_size":768,
                               "end_silence_ms":900,"voice_provider":"system"})
        self.assertEqual(code,200);result=json.loads(body)
        self.assertEqual(result["active"]["model"],self.cfg.model)
        self.assertEqual(result["pending"]["model"],"gemma3:4b")
        self.assertTrue(result["restart_required"])
        self.brain.return_value.ensure_local_model.assert_called_once()
        actual=apply_saved(self.cfg);self.assertEqual((actual.model,actual.face_motion,actual.face_size,actual.voice_provider),("gemma3:4b","full",768,"system"))
        self.assertEqual(self.server.conversation.cfg,self.cfg)
        self.assertFalse(snapshot(actual,self.cfg)["restart_required"])
        clear_overrides(self.cfg,{"voice_provider"})
        self.assertEqual(apply_saved(self.cfg).voice_provider,"off")
        self.assertEqual(apply_saved(self.cfg).face_motion,"full")

    def test_rejects_unsafe_or_unavailable_values_and_stale_writes(self):
        state=self.get();rev=state["revision"]
        for changes in ({"endpoint":"https://evil.example"},{"hands_enabled":True},{"face_photo":"../secret"},
                        {"model":"test:cloud"},{"model":"uninstalled:latest"},{"context_tokens":True},{"face_size":10000},
                        {"face_motion":"not-a-mode"},{"voice_provider":"qwen"},{"face_enabled":True},
                        {"preview_provider":"sherpa"},{"face_renderer":["torch"]},{"connect_enabled":True},{"whisper_threads":33},{"max_chunk_chars":1}):
            self.assertEqual(self.save(changes,rev)[0],400,changes)
        self.assertFalse(path(self.cfg).exists())
        self.assertEqual(self.save({"keep_alive":30},rev)[0],200)
        self.assertEqual(self.save({"keep_alive":20},rev)[0],400)
        self.assertEqual(apply_saved(self.cfg).keep_alive,30)

    def test_reset_restores_preference_free_launch_config_and_recovers_damage(self):
        self.assertEqual(self.save({"max_reply_tokens":222})[0],200)
        active=apply_saved(self.cfg)
        self.assertEqual(active.max_reply_tokens,222)
        state=self.get()
        self.assertEqual(self.call("/api/settings/reset",{"revision":state["revision"]})[0],200)
        self.assertEqual(apply_saved(self.cfg).max_reply_tokens,128)
        pending=snapshot(active,self.cfg)
        self.assertTrue(pending["restart_required"])
        self.assertEqual(pending["pending"]["max_reply_tokens"],128)
        path(self.cfg).write_text('{"endpoint":"https://evil.example"}',encoding="utf-8")
        self.assertEqual(apply_saved(self.cfg),self.cfg)
        self.assertTrue(self.get()["damaged"])
        self.assertEqual(self.call("/api/settings/reset",{"revision":self.get()["revision"]})[0],200)
        self.assertFalse(path(self.cfg).exists())

    def test_settings_and_original_portrait_require_local_authorization(self):
        private=self.root/"private"/"Antitype";private.mkdir(parents=True)
        photo=b"\xff\xd8synthetic-fixture\xff\xd9";(private/"face.jpg").write_bytes(photo)
        for route,body in (("/api/settings",None),("/api/settings/portrait",None),
                           ("/api/settings/save",{"revision":"missing","changes":{}}),
                           ("/api/settings/reset",{"revision":"missing"})):
            self.assertEqual(self.call(route,body,**{"X-Local-Token":"bad"})[0],403)
            self.assertEqual(self.call(route,body,Origin="https://evil.example")[0],403)
        status,body,headers=self.call("/api/settings/portrait")
        self.assertEqual((status,body,headers["Content-Type"],headers["Cache-Control"]),(200,photo,"image/jpeg","no-store"))
