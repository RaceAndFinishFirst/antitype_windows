"""GPU-free tests for the local runtime; real model/device benchmarks are separate."""
from __future__ import annotations

import base64
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from antitype_local.audio import pcm_wav, read_wav, split_text, cuda_check, find_voice_reference, WhisperSTT, whisper_threads, QwenVoice, FliteVoice, GIB
from antitype_local.brain import OllamaBrain
from antitype_local.config import LocalConfig, load_config
from antitype_local.runtime import Conversation, BusyError
from antitype_local.server import LocalServer
from antitype_local.telemetry import Telemetry, sample_gpu, sample_model, sample_ram
from antitype_local.__main__ import main as cli_main


def cfg(**updates):
    return replace(LocalConfig(Path.cwd()), **updates)


class ConfigTests(unittest.TestCase):
    def test_shipped_profile(self):
        c = load_config(Path("antitype-local.toml"))
        self.assertEqual(c.model, "qwen3:4b-instruct")
        self.assertEqual(c.keep_alive, 120)
        self.assertEqual(c.voice_provider, "system")
        self.assertIn("Respond in English",c.system_prompt)

    def test_remote_endpoint_rejected(self):
        for url in ("https://ollama.com:443", "http://localhost:11434", "http://127.0.0.1:11434/api", "http://127.0.0.1:11434@evil.com:80"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                cfg(endpoint=url).validated()

    def test_remote_model_and_excess_memory_context_rejected(self):
        for val in (cfg(model="foo:cloud"), cfg(context_tokens=99999), cfg(keep_alive=301), cfg(keep_alive=-1)):
            with self.assertRaises(ValueError):
                val.validated()

    def test_unknown_config_field(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"test.toml"; p.write_text('[brain]\nremote_api_key="oops"')
            with self.assertRaises(ValueError): load_config(p)


class AudioTests(unittest.TestCase):
    def test_flite_passes_text_via_temporary_file_not_arguments(self):
        text="Hello: 'literal text'; $(echo not a command)"
        temp_path=[]
        def run(command, **kwargs):
            directory=Path(kwargs["cwd"]); temp_path.append(directory)
            self.assertEqual((directory/"speech.txt").read_text(encoding="utf-8"),text)
            self.assertNotIn(text,command)
            self.assertFalse(kwargs["shell"])
            self.assertEqual(kwargs["timeout"],30)
            (directory/"speech.wav").write_bytes(pcm_wav(b"\x00\x01"*16000,16000))
            return Mock(returncode=0)
        with patch("antitype_local.audio.shutil.which",return_value="ffmpeg"), patch("antitype_local.audio.subprocess.run",side_effect=run):
            self.assertTrue(FliteVoice(cfg()).synthesize(text).startswith(b"RIFF"))
        self.assertFalse(temp_path[0].exists())

    def test_flite_missing_executable(self):
        with patch("antitype_local.audio.shutil.which",return_value=None):
            with self.assertRaisesRegex(RuntimeError,"FFmpeg is missing"):
                FliteVoice(cfg()).synthesize("Hello")

    def test_pcm_validation(self):
        pcm = b"\x00\x01" * 16000
        audio = pcm_wav(pcm,16000)
        self.assertEqual(read_wav(audio,25),(pcm,16000))
        for invalid in (b"invalid", audio[:-20], pcm_wav(pcm,24000), pcm_wav(pcm*26,16000)):
            with self.assertRaises(ValueError): read_wav(invalid,25)

    def test_split_bounds(self):
        parts = list(split_text("Hi. " + "word "*80 + "x"*200, 64))
        self.assertTrue(all(0 < len(part) <=64 for part in parts))
        self.assertEqual(parts[0],"Hi.")

    def test_cuda_check_mock(self):
        torch = Mock(); torch.cuda.is_available.return_value = True
        torch.cuda.mem_get_info.return_value = (10*GIB,12*GIB)
        torch.cuda.get_device_name.return_value = "RTX 3060"
        with patch.dict("sys.modules", {"torch":torch}):
            self.assertEqual(cuda_check()[1]["total_gib"],12)
            torch.cuda.mem_get_info.return_value = (2*GIB,12*GIB)
            with self.assertRaises(RuntimeError): cuda_check()

    def test_missing_local_whisper_never_downloads(self):
        with tempfile.TemporaryDirectory() as d:
            c=replace(cfg(),root=Path(d)); stt=WhisperSTT(c)
            with self.assertRaisesRegex(RuntimeError,"weights missing"):
                stt.transcribe(pcm_wav(b"\x00\x01"*16000,16000))

    def test_whisper_skips_language_detection_with_fixed_english(self):
        with tempfile.TemporaryDirectory() as d:
            c=replace(cfg(),root=Path(d)); path=c.path(c.whisper_path); path.mkdir(parents=True); (path/"model.bin").touch()
            stt=WhisperSTT(c); stt.model=Mock(); stt.model.transcribe.return_value=([Mock(text="Hello")],Mock())
            np=MagicMock(); np.sqrt.return_value=0.1
            with patch.dict("sys.modules",{"numpy":np}):
                self.assertEqual(stt.transcribe(pcm_wav(b"\x00\x01"*16000,16000)),"Hello")
            self.assertEqual(stt.model.transcribe.call_args.kwargs["language"],"en")
            self.assertEqual(stt.model.transcribe.call_args.kwargs["task"],"transcribe")

    def test_qwen_voice_requests_english_without_auto_detection(self):
        voice=QwenVoice(cfg(release_after_turn=False));voice.model=Mock();voice.torch=MagicMock()
        voice.model.generate_voice_clone.return_value=([object()],24000)
        np=MagicMock();samples=np.asarray.return_value.reshape.return_value
        samples.size=24000;np.isfinite.return_value.all.return_value=True
        np.clip.return_value.__mul__.return_value.astype.return_value.tobytes.return_value=b"\x00\x01"*24000
        with patch.dict("sys.modules",{"numpy":np}):
            self.assertTrue(voice.synthesize("Hello").startswith(b"RIFF"))
        self.assertEqual(voice.model.generate_voice_clone.call_args.kwargs["language"],"English")

    def test_missing_qwen_reference_fails_before_gpu(self):
        with tempfile.TemporaryDirectory() as d:
            c=replace(cfg(),root=Path(d)); path=c.path(c.qwen_path);path.mkdir(parents=True);(path/"config.json").touch()
            with patch.dict("os.environ",{"LOCALAPPDATA":d}), self.assertRaisesRegex(RuntimeError,"authorized"):
                QwenVoice(c)._load()

    def test_private_voice_recording_comes_before_the_project_folder(self):
        with tempfile.TemporaryDirectory() as d:
            c=replace(cfg(),root=Path(d)/"project"); private=Path(d)/"local"/"Antitype"; data=c.path("data")
            with patch.dict("os.environ",{"LOCALAPPDATA":str(private.parent)}):
                self.assertIsNone(find_voice_reference(c))
                for folder in (data, private):
                    folder.mkdir(parents=True); (folder/"voice_ref.wav").touch()
                (data/"voice_ref.txt").touch()
                # A recording without its transcript is not mixed with another folder's.
                self.assertEqual(find_voice_reference(c),(data/"voice_ref.wav",data/"voice_ref.txt"))
                (private/"voice_ref.txt").touch()
                self.assertEqual(find_voice_reference(c),(private/"voice_ref.wav",private/"voice_ref.txt"))


class BrainTests(unittest.TestCase):
    def test_metadata_timeout_and_malformed_json(self):
        brain=OllamaBrain(cfg())
        response=Mock(); response.read.return_value=b'<html>not Ollama</html>'
        opener=Mock(); opener.open.return_value.__enter__=Mock(return_value=response)
        opener.open.return_value.__exit__=Mock(return_value=False)
        brain.opener=opener
        with self.assertRaisesRegex(RuntimeError,"malformed JSON"):
            brain._request('/api/tags')
        self.assertEqual(opener.open.call_args.kwargs['timeout'],10)

    def test_payload_and_unload(self):
        brain=OllamaBrain(cfg(voice_provider="qwen",release_after_turn=True,model="qwen3:4b")); brain._request=Mock(side_effect=[{"models":[{"name":"qwen3:4b","size":2500000000}]},{"model_info":{}},{"message":{"content":"Hello"}}])
        self.assertEqual(brain.reply([{"role":"user","content":"Hey"}]),"Hello")
        args=brain._request.call_args.args
        self.assertEqual(args[0],"/api/chat"); self.assertEqual(args[1]["keep_alive"],0); self.assertTrue(args[1]["think"])
        self.assertEqual(args[1]["options"]["num_ctx"],2048)
        self.assertEqual(args[1]["options"]["num_predict"],768)

    def test_text_and_system_voice_keep_model_warm(self):
        for provider in ("system","off","flite","qwen"):
            with self.subTest(provider=provider):
                brain=OllamaBrain(cfg(voice_provider=provider,keep_alive=120))
                brain.ensure_local_model=Mock()
                brain._request=Mock(return_value={"message":{"content":"Hello"}})
                brain.reply([{"role":"user","content":"Hey"}])
                self.assertEqual(brain._request.call_args.args[1]["keep_alive"],120)

    def test_qwen3_no_think_does_not_mutate_history_or_other_models(self):
        original=[{"role":"user","content":"Hello"}]
        for model, expected in (("qwen3:4b","Hello\n/no_think"),("qwen2.5:3b","Hello")):
            brain=OllamaBrain(cfg(model=model)); brain.ensure_local_model=Mock()
            brain._request=Mock(return_value={"message":{"content":"Hello"}})
            brain.reply(original)
            self.assertEqual(brain._request.call_args.args[1]["messages"][-1]["content"],expected)
            self.assertEqual(original[-1]["content"],"Hello")

    def test_qwen3_returns_final_answer_not_thinking_and_rejects_exhaustion(self):
        brain=OllamaBrain(cfg(model="qwen3:4b")); brain.ensure_local_model=Mock()
        brain._request=Mock(return_value={"message":{"thinking":"Internal reasoning", "content":"LOCAL OK."},"done_reason":"stop"})
        self.assertEqual(brain.reply([{"role":"user","content":"Local test"}]),"LOCAL OK.")
        brain._request.return_value={"message":{"thinking":"unfinished", "content":"partial"},"done_reason":"length"}
        with self.assertRaisesRegex(RuntimeError,"generation limit"):
            brain.reply([{"role":"user","content":"Local test"}])

    def test_cloud_model_rejected(self):
        brain=OllamaBrain(cfg()); brain._request=Mock(return_value={"models":[{"name":"qwen3:4b-instruct","size":1,"remote_host":"ollama.com"}]})
        with self.assertRaises(RuntimeError): brain.ensure_local_model()
        self.assertEqual(brain._request.call_count,1)

    def test_remote_metadata_rejected(self):
        brain=OllamaBrain(cfg());brain._request=Mock(side_effect=[{"models":[{"name":"qwen3:4b-instruct","size":42}]},{"remote_model":"remote"}])
        with self.assertRaisesRegex(RuntimeError,"cloud"):brain.ensure_local_model()


class CliSmokeTests(unittest.TestCase):
    def test_smoke_rejects_unexpected_model_answer(self):
        result={"reply":"Hmm, I should think about this", "audio":None, "warning":None, "timing":{"total_ms":12}}
        with patch("antitype_local.__main__.Conversation") as conversation, redirect_stdout(StringIO()) as output:
            conversation.return_value.turn.return_value=result
            self.assertEqual(cli_main(["smoke"]),1)
            self.assertEqual(json.loads(output.getvalue())["brain"],"unexpected response")

    def test_synthetic_audio_smoke_validates_transcription(self):
        sample=pcm_wav(b"\x00\x01"*16000,16000)
        result={"transcript":"Reply with only the words local okay", "reply":"LOCAL OK", "audio":sample, "warning":None, "timing":{"total_ms":12}}
        with patch("antitype_local.__main__.Conversation") as conversation, patch("antitype_local.__main__.FliteVoice") as flite, redirect_stdout(StringIO()) as output:
            flite.return_value.synthesize.return_value=sample
            conversation.return_value.turn.return_value=result
            self.assertEqual(cli_main(["smoke","--synthetic-audio","--voice","flite"]),0)
            conversation.return_value.turn.assert_called_once_with(audio=sample)
            self.assertEqual(json.loads(output.getvalue())["transcription"],"passed")

    def test_text_only_smoke_reports_selected_model(self):
        result={"reply":"LOCAL OK", "audio":None, "warning":None, "timing":{"total_ms":12}}
        with patch("antitype_local.__main__.Conversation") as conversation, redirect_stdout(StringIO()) as output:
            conversation.return_value.turn.return_value=result
            self.assertEqual(cli_main(["smoke","--model","qwen2.5:3b"]),0)
            report=json.loads(output.getvalue())
            self.assertEqual(report["model"],"qwen2.5:3b")
            self.assertEqual(report["voice_status"],"not requested")
            self.assertEqual(conversation.call_args.args[0].voice_provider,"off")

    def test_smoke_reports_speech_failure_without_claiming_pass(self):
        result={"reply":"LOCAL OK", "audio":None, "warning":"Voice failed", "timing":{"total_ms":12}}
        with patch("antitype_local.__main__.Conversation") as conversation, redirect_stdout(StringIO()) as output:
            conversation.return_value.turn.return_value=result
            self.assertEqual(cli_main(["smoke","--voice","system"]),1)
            self.assertEqual(json.loads(output.getvalue())["voice_status"],"failed")

    def test_smoke_validates_wav(self):
        result={"reply":"LOCAL OK", "audio":pcm_wav(b'\x00\x01'*16000,16000), "warning":None, "timing":{"total_ms":12}}
        with patch("antitype_local.__main__.Conversation") as conversation, redirect_stdout(StringIO()) as output:
            conversation.return_value.turn.return_value=result
            self.assertEqual(cli_main(["smoke","--voice","system"]),0)
            report=json.loads(output.getvalue()); self.assertEqual(report["voice_status"],"passed")
            self.assertEqual(report["audio_seconds"],1.0)


class WhisperThreadTests(unittest.TestCase):
    def test_threads_follow_the_processor_within_limits(self):
        for logical, threads in ((None, 4), (2, 4), (8, 4), (12, 6), (20, 8), (64, 8)):
            with self.subTest(logical=logical):
                self.assertEqual(whisper_threads(logical), threads)

    def test_the_setting_wins_and_zero_is_automatic(self):
        for setting, threads in ((3, 3), (0, 8)):
            library = Mock()
            with self.subTest(setting=setting), patch.dict("sys.modules", {"faster_whisper": library}), \
                    patch("os.cpu_count", return_value=20), patch.object(Path, "is_file", return_value=True):
                WhisperSTT(cfg(whisper_threads=setting)).warm()
            self.assertEqual(library.WhisperModel.call_args.kwargs["cpu_threads"], threads)


class VoiceTestCommandTests(unittest.TestCase):
    def test_writes_a_sample_and_reports_its_speed(self):
        with tempfile.TemporaryDirectory() as folder, patch("antitype_local.__main__.SystemVoice") as voice, redirect_stdout(StringIO()) as output:
            voice.return_value.synthesize.return_value=pcm_wav(b"\x00\x01"*16000,16000)
            out=Path(folder)/"sample.wav"
            self.assertEqual(cli_main(["test-voice","--provider","system","--out",str(out)]),0)
            self.assertTrue(out.read_bytes().startswith(b"RIFF"))
            self.assertIn("1.00s audio",output.getvalue())


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.brain=Mock(); self.brain.reply.return_value="Hello from local AI."
        self.stt=Mock();self.stt.transcribe.return_value="My voice message"
        self.voice=Mock();self.voice.synthesize.return_value=pcm_wav(b"\x00\x01"*16000,16000)
        self.convo=Conversation(cfg(max_history_turns=2),brain=self.brain,stt=self.stt,voice=self.voice)

    def test_text_and_history_bound(self):
        for i in range(4): self.convo.turn(text=f"Message {i}")
        self.assertEqual(len(self.convo.history),4)
        self.assertEqual(self.convo.history[0]["content"],"Message 2")
        self.convo.reset();self.assertEqual(self.convo.history,[])

    def test_audio_to_reply_and_wav(self):
        result=self.convo.turn(audio=b"some test recording")
        self.assertEqual(result["transcript"],"My voice message");self.assertEqual(result["reply"],"Hello from local AI.")
        self.assertTrue(result["audio"].startswith(b"RIFF"));self.assertEqual(self.voice.synthesize.call_count,1)

    def test_voice_failure_preserves_text(self):
        self.voice.synthesize.side_effect=RuntimeError("Out of VRAM")
        result=self.convo.turn(text="Hey")
        self.assertIsNone(result["audio"]);self.assertIn("Out of VRAM",result["warning"]);self.assertEqual(len(self.convo.history),2)

    def test_no_speech_and_invalid_turn(self):
        self.convo.turn(text="Hey",speak=False);self.voice.synthesize.assert_not_called()
        for args in ({},{"text":"a","audio":b"b"},{"text":" "}):
            with self.assertRaises(ValueError):self.convo.turn(**args)

    def test_busy_rejected(self):
        self.convo.lock.acquire()
        try:
            with self.assertRaises(BusyError): self.convo.turn(text="Hey")
            with self.assertRaises(BusyError): self.convo.reset()
        finally:self.convo.lock.release()

    def test_brain_error_does_not_add_history(self):
        self.brain.reply.side_effect=RuntimeError("No model")
        with self.assertRaises(RuntimeError):self.convo.turn(text="Oops")
        self.assertEqual(self.convo.history,[])
        self.assertEqual(self.convo.progress(),{"phase":"idle","elapsed_ms":0})

    def test_progress_tracks_each_phase_and_resets(self):
        def transcribe(_):
            self.assertEqual(self.convo.progress()["phase"],"transcribing")
            return "Hello"
        def reply(_):
            self.assertEqual(self.convo.progress()["phase"],"thinking")
            self.assertGreaterEqual(self.convo.progress()["elapsed_ms"],0)
            return "Reply"
        def synthesize(_):
            self.assertEqual(self.convo.progress()["phase"],"synthesizing")
            return pcm_wav(b'\x00\x01'*16000,16000)
        self.stt.transcribe.side_effect=transcribe;self.brain.reply.side_effect=reply;self.voice.synthesize.side_effect=synthesize
        self.convo.turn(audio=b"test")
        self.assertEqual(self.convo.progress(),{"phase":"idle","elapsed_ms":0})


class TelemetryTests(unittest.TestCase):
    def test_gpu_parses_measured_values(self):
        result=Mock(returncode=0,stdout="NVIDIA GeForce RTX 3060, 3752, 12288, 97\n")
        with patch("antitype_local.telemetry.shutil.which",return_value="nvidia-smi"), patch("antitype_local.telemetry.subprocess.run",return_value=result) as run:
            self.assertEqual(sample_gpu(),{"name":"NVIDIA GeForce RTX 3060","used_mib":3752,"total_mib":12288,"utilization_pct":97})
            self.assertIn("--id=0",run.call_args.args[0]);self.assertEqual(run.call_args.kwargs["timeout"],2)

    def test_gpu_missing_or_invalid_is_unavailable(self):
        with patch("antitype_local.telemetry.shutil.which",return_value=None): self.assertIsNone(sample_gpu())
        for output in ("invalid", "GPU, 13000, 12288, 100", "GPU, N/A, 12288, 17"):
            with patch("antitype_local.telemetry.shutil.which",return_value="nvidia-smi"), patch("antitype_local.telemetry.subprocess.run",return_value=Mock(returncode=0,stdout=output)):
                self.assertIsNone(sample_gpu())

    def test_model_residency_loaded_unloaded_unavailable(self):
        b=OllamaBrain(cfg());b._request=Mock(return_value={"models":[{"name":"qwen3:4b-instruct","size_vram":2876160081}]})
        self.assertEqual(sample_model(b),{"state":"loaded","vram_bytes":2876160081})
        b._request.assert_called_once_with('/api/ps',timeout=2)
        b._request.return_value={"models":[]};self.assertEqual(sample_model(b),{"state":"not_loaded"})
        b._request.side_effect=RuntimeError("offline");self.assertEqual(sample_model(b),{"state":"unavailable"})

    def test_ram_telemetry_unavailable_on_other_platforms(self):
        with patch("antitype_local.telemetry.sys.platform", "linux"):
            self.assertIsNone(sample_ram())

    def test_ram_telemetry_reports_only_valid_system_bytes(self):
        def query(ptr):
            info = ptr._obj
            info.total_phys = 16 * 1024**3
            info.avail_phys = 6 * 1024**3
            return 1
        with patch("antitype_local.telemetry.sys.platform", "win32"), patch("antitype_local.telemetry.ctypes.windll", create=True) as dll:
            dll.kernel32.GlobalMemoryStatusEx.side_effect = query
            self.assertEqual(sample_ram(), {"used_mib":10240,"total_mib":16384})
            dll.kernel32.GlobalMemoryStatusEx.side_effect = None
            dll.kernel32.GlobalMemoryStatusEx.return_value = 0
            self.assertIsNone(sample_ram())

    def test_telemetry_cache_and_concurrent_probe(self):
        monitor=Telemetry(cfg())
        with patch("antitype_local.telemetry.sample_gpu",return_value=None) as gpu, patch("antitype_local.telemetry.sample_model",return_value={"state":"loaded"}) as model:
            self.assertEqual(monitor.snapshot(),monitor.snapshot());gpu.assert_called_once();model.assert_called_once()
            monitor._sampled_at=None
            monitor._lock.acquire()
            try: self.assertEqual(monitor.snapshot()["model"],{"state":"loaded"});gpu.assert_called_once()
            finally: monitor._lock.release()


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        brain=Mock(); brain.reply.return_value="Local reply"
        stt=Mock(); stt.transcribe.return_value="Hello by microphone"
        voice=Mock(); voice.synthesize.return_value=pcm_wav(b"\x00\x01"*16000,16000)
        cls.conversation=Conversation(cfg(),brain=brain,stt=stt,voice=voice)
        cls.server=LocalServer(cls.conversation,port=0)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join(2)

    def request(self,path,body=None,headers=None):
        h={"Origin":self.server.origin,"X-Local-Token":self.server.token,"Content-Type":"application/json"}
        if headers:h.update(headers)
        req=Request(self.server.origin+path,data=None if body is None else json.dumps(body).encode(),headers=h)
        try:
            with urlopen(req,timeout=5) as r:return r.status,r.read(),r.headers
        except HTTPError as e:return e.code,e.read(),e.headers

    def test_serves_local_dashboard_and_security_headers(self):
        code,body,h=self.request("/")
        self.assertEqual(code,200);self.assertIn(self.server.token.encode(),body);self.assertIn("frame-ancestors 'none'",h["Content-Security-Policy"]);self.assertEqual(h["Cache-Control"],"no-store")
        for path in ("/app.js","/avatar.js","/styles.css","/pcm-worklet.js"):
            self.assertEqual(self.request(path)[0],200)
        self.assertEqual(self.request("/../config.py")[0],404)
        self.assertIn(b'id="gpu-memory"',body);self.assertIn(b'id="activity-progress"',body)

    def test_origin_token_and_host_checks(self):
        for header in ({"Origin":"https://evil.example"},{"X-Local-Token":"bad"},{"Host":"evil.example"}):
            self.assertEqual(self.request("/api/turn",{"message":"Hello"},header)[0],403)

    def test_progress_requires_token_and_observes_running_turn(self):
        for header in ({"Origin":"https://evil.example"},{"X-Local-Token":"bad"},{"Host":"evil.example"}):
            self.assertEqual(self.request("/api/progress",headers=header)[0],403)
        active=threading.Event();release=threading.Event()
        def reply(_):
            active.set();release.wait(4);return "Local reply"
        with patch.object(self.conversation.brain,"reply",side_effect=reply), patch.object(self.server.telemetry,"snapshot",return_value={"gpu":{"used_mib":100,"total_mib":1000},"model":{"state":"loaded"}}):
            worker=threading.Thread(target=lambda:self.request("/api/turn",{"message":"test private content"}),daemon=True);worker.start()
            try:
                self.assertTrue(active.wait(2))
                code,body,_=self.request("/api/progress");self.assertEqual(code,200)
                status=json.loads(body);self.assertEqual(status["phase"],"thinking");self.assertEqual(status["gpu"]["used_mib"],100)
                self.assertNotIn(b'test private content',body)
            finally:release.set();worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(json.loads(self.request("/api/progress")[1])["phase"],"idle")

    def test_turn_and_reset(self):
        code,body,_=self.request("/api/turn",{"message":"Hello","speak":True})
        self.assertEqual(code,200);obj=json.loads(body);self.assertEqual(obj["reply"],"Local reply");self.assertTrue(base64.b64decode(obj["audio_b64"]).startswith(b"RIFF"))
        self.assertEqual(self.request("/api/reset",{})[0],200);self.assertEqual(self.conversation.history,[])

    def test_invalid_json_fields(self):
        for body in ({"message":6},{"remote_url":"https://evil.example"},{"recording":"%%%"},{"message":"hi","speak":"true"},{"message":"hi","recording":"aGVsbG8="}):
            self.assertEqual(self.request("/api/turn",body)[0],400)

if __name__=="__main__":unittest.main()
