"""Streaming, interruptible turns, tested against a stand-in Ollama server."""
from __future__ import annotations

import base64
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import Mock

from antitype_local.audio import pcm_wav
from antitype_local.brain import Cancellation, OllamaBrain, thinks_first
from antitype_local.config import LocalConfig
from antitype_local.runtime import BusyError, Conversation
from antitype_local.segments import HEARD_MS_PER_CHAR, PIECE_MS, PREPARE_MS_PER_CHAR, SHARED_GPU, SpeechSegmenter, speakable
from antitype_local.server import Handler, LocalServer

WAV = pcm_wav(b"\x00\x01" * 8000, 16000)
# Long enough to be spoken as pieces of their own.
ONE = "One is the first number that I would count."
TWO = "Two is the second number that I would count."


def cfg(**updates):
    return LocalConfig(Path.cwd(), **updates)


class FakeBrain:
    """Yields the given deltas; an Event in the list blocks until set or cancelled."""

    def __init__(self, *deltas):
        self.deltas, self.prompts = deltas, []

    def stream(self, messages, cancel):
        self.prompts.append(messages)
        for delta in self.deltas:
            if isinstance(delta, threading.Event):
                while not delta.wait(0.01) and not cancel.is_set():
                    pass
            elif isinstance(delta, Exception):
                raise delta
            elif not cancel.is_set():
                yield delta


def conversation(brain, **options):
    stt, voice = Mock(), Mock()
    stt.transcribe.return_value = "Spoken question"
    voice.synthesize.return_value = WAV
    return Conversation(cfg(**options), brain=brain, stt=stt, voice=voice)


def segments(text, limit=140, size=3):
    segmenter, pieces = SpeechSegmenter(limit), []
    for i in range(0, len(text), size):
        pieces += segmenter.feed(text[i:i + size])
    return pieces + segmenter.flush()


class SegmentTests(unittest.TestCase):
    def test_short_sentences_are_spoken_together(self):
        # A piece this short would be over before the voice had the next one ready.
        self.assertEqual(segments("Yes. It costs 3.50 dollars today, I think. Ask Dr. Smith!"),
                         ["Yes. It costs 3.50 dollars today, I think.", "Ask Dr. Smith!"])
        self.assertEqual(segments("Sure."), ["Sure."])

    def test_long_opening_sentence_starts_early(self):
        self.assertEqual(segments("The nearest star to the Sun, apart from the Sun, is called Proxima Centauri. It is dim."),
                         ["The nearest star to the Sun, apart from the Sun,", "is called Proxima Centauri.", "It is dim."])
        self.assertEqual(segments("The sky looks blue because tiny air molecules scatter blue light from the Sun far more than red light."),
                         ["The sky looks blue because tiny air molecules scatter blue light", "from the Sun far more than red light."])

    def test_no_piece_takes_longer_to_prepare_than_the_speech_before_it(self):
        text = ("Yes, you can do that on your own at home. First take the old battery out of the car and clean both of the "
                "metal contacts with a dry brush and then put the new one in the same way round. Check the clamps, tighten "
                "them by hand, and start the engine to see whether the warning light on the dashboard has gone away.")
        segmenter = SpeechSegmenter(140)
        pieces = segmenter.feed(text) + segmenter.flush()
        self.assertEqual(" ".join(pieces), text)
        lead = HEARD_MS_PER_CHAR * len(pieces[0])
        for piece in pieces[1:]:
            lead -= PIECE_MS + PREPARE_MS_PER_CHAR * len(piece)
            self.assertGreaterEqual(lead, 0, pieces)
            lead += HEARD_MS_PER_CHAR * len(piece)
        # With the face on the same GPU: a longer start, and no word left on its own.
        segmenter = SpeechSegmenter(140, SHARED_GPU)
        shared = segmenter.feed(text) + segmenter.flush()
        self.assertEqual(" ".join(shared), text)
        self.assertGreater(len(shared[0]), len(pieces[0]))
        self.assertTrue(shared[-1].startswith("to see whether"), shared)

    def test_long_text_is_bounded_and_nothing_is_lost(self):
        text = "word " * 100 + "x" * 300
        pieces = segments(text, limit=60)
        self.assertTrue(all(0 < len(p) <= 60 for p in pieces))
        self.assertEqual("".join(pieces).replace(" ", ""), text.replace(" ", ""))

    def test_list_numbers_stay_with_their_item_and_markdown_is_not_spoken(self):
        self.assertEqual(segments("1. Boil water.\n2. Add tea."), ["1. Boil water.\n2. Add tea."])
        self.assertEqual(speakable("1. Boil water.\n2. Add tea."), "Boil water. Add tea.")
        self.assertEqual(speakable("You need:\n- eggs\n- **milk**\n"), "You need: eggs. milk")
        self.assertEqual(speakable("2. **Add** `tea`, see [this](https://x.test)."), "Add tea, see this.")
        self.assertEqual(speakable("---"), "")
        self.assertEqual(speakable("Good morning! ☀️ It is 20°C 👍🏽."), "Good morning! It is 20°C.")
        self.assertEqual(speakable("🎉"), "")


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self._json({"models": [{"name": self.server.model, "size": 5}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show":
            return self._json({"model_info": {}})
        self.server.payloads.append(body)
        self.send_response(self.server.status)
        self.end_headers()
        try:
            for part in self.server.parts:
                if part == "stall":
                    self.connection.settimeout(5)
                    self.server.stalled.set()
                    if self.connection.recv(1) == b"":
                        self.server.client_left.set()
                    return
                self.wfile.write(json.dumps(part).encode() + b"\n")
                self.wfile.flush()
        except OSError:
            self.server.client_left.set()

    def _json(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class OllamaStreamTests(unittest.TestCase):
    def setUp(self):
        self.ollama = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        self.ollama.daemon_threads = True
        self.ollama.model, self.ollama.status, self.ollama.parts, self.ollama.payloads = "qwen3:4b", 200, [], []
        self.ollama.stalled, self.ollama.client_left = threading.Event(), threading.Event()
        threading.Thread(target=self.ollama.serve_forever, daemon=True).start()
        self.addCleanup(self.ollama.server_close)
        self.addCleanup(self.ollama.shutdown)

    def brain(self, **options):
        options.setdefault("model", "qwen3:4b")
        self.ollama.model = options["model"]
        return OllamaBrain(cfg(endpoint=f"http://127.0.0.1:{self.ollama.server_port}", **options))

    def ask(self, brain=None, cancel=None):
        return list((brain or self.brain()).stream([{"role": "user", "content": "Hi"}], cancel or Cancellation()))

    def test_drops_reasoning_and_yields_answer_deltas(self):
        self.ollama.parts = [{"message": {"thinking": "secret"}}, {"message": {"content": "\n Hel"}},
                             {"message": {"content": "lo."}}, {"message": {"content": ""}, "done": True, "done_reason": "stop"}]
        self.assertEqual(self.ask(), ["Hel", "lo."])
        payload = self.ollama.payloads[0]
        self.assertEqual((payload["stream"], payload["think"], payload["keep_alive"]), (True, True, 120))
        self.assertTrue(payload["messages"][-1]["content"].endswith("/no_think"))

    def test_instruct_model_skips_reasoning(self):
        self.ollama.parts = [{"message": {"content": "Hi."}, "done": True}]
        self.ask(self.brain(model="qwen3:4b-instruct"))
        payload = self.ollama.payloads[0]
        self.assertEqual((payload["think"], payload["options"]["num_predict"], payload["messages"][-1]["content"]), (False, 128, "Hi"))
        self.assertTrue(thinks_first("qwen3:4b"))
        self.assertFalse(thinks_first("qwen3:4b-instruct-2507-q4_K_M"))
        self.assertFalse(thinks_first("qwen2.5:3b"))

    def test_errors(self):
        for parts, message in (([{"message": {"content": "Hi"}}], "stopped before"), ([{"error": "bad"}], "invalid"),
                               ([{"done": True, "done_reason": "length"}], "reasoning"), ([{"done": True}], "no answer")):
            self.ollama.parts = parts
            with self.assertRaisesRegex(RuntimeError, message):
                self.ask()
        self.ollama.status = 302
        with self.assertRaisesRegex(RuntimeError, "302"):
            self.ask()

    def test_reply_length_is_capped(self):
        self.ollama.parts = [{"message": {"content": "a" * 500}}] * 5
        self.assertEqual(len("".join(self.ask())), 800)

    def test_cancel_closes_the_connection_even_while_ollama_is_silent(self):
        self.ollama.parts, cancel, out = ["stall"], Cancellation(), []
        worker = threading.Thread(target=lambda: out.append(self.ask(cancel=cancel)))
        worker.start()
        self.assertTrue(self.ollama.stalled.wait(3))
        cancel.set()
        worker.join(2)
        self.assertEqual(out, [[]])
        self.assertTrue(self.ollama.client_left.wait(2))


class StreamedTurnTests(unittest.TestCase):
    def test_speech_starts_before_the_answer_is_finished(self):
        gate = threading.Event()
        convo = conversation(FakeBrain(ONE + " ", TWO[:20], gate, TWO[20:]))
        events = convo.stream_turn(turn_id="a", audio=b"wav")
        seen = [next(events)]
        while seen[-1]["type"] != "audio":
            seen.append(next(events))
        self.assertEqual(seen[0], {"type": "transcript", "text": "Spoken question"})
        self.assertEqual((seen[-1]["index"], seen[-1]["text"], seen[-1]["audio"]), (0, ONE, WAV))
        self.assertFalse(gate.is_set())
        gate.set()
        seen += list(events)
        self.assertEqual([e["index"] for e in seen if e["type"] == "audio"], [0, 1])
        self.assertEqual(seen[-1]["reply"], f"{ONE} {TWO}")
        self.assertFalse(seen[-1]["interrupted"])
        self.assertLessEqual(seen[-1]["timing"]["first_audio_ms"], seen[-1]["timing"]["total_ms"])
        self.assertEqual([m["content"] for m in convo.history], ["Spoken question", f"{ONE} {TWO}"])
        self.assertEqual(convo.progress()["phase"], "idle")

    def test_audio_display_offsets_preserve_unicode_and_raw_formatting(self):
        first = "🎉 **" + ONE + "**"
        reply = first + "\n  " + TWO
        convo = conversation(FakeBrain(first + "\n  ", TWO))
        events = list(convo.stream_turn(turn_id="a", text="Count"))
        raw = ""
        offsets = []
        for event in events:
            if event["type"] == "text":
                raw += event["delta"]
            if event["type"] == "audio":
                end = event["display_end"]
                prefix = raw.encode("utf-16-le")[:end * 2].decode("utf-16-le")
                self.assertTrue(prefix.endswith(first) or prefix.endswith(TWO))
                self.assertNotIn("🎉", event["text"])
                self.assertNotIn("**", event["text"])
                offsets.append(end)
        self.assertEqual(offsets, [len(first.encode("utf-16-le")) // 2,
                                   len(reply.encode("utf-16-le")) // 2])
        self.assertEqual(raw, reply)

    def test_interrupting_keeps_only_what_was_heard(self):
        convo = conversation(FakeBrain(f"{ONE} {TWO} Three. ", threading.Event()))
        events = convo.stream_turn(turn_id="a", text="Count")
        while next(events)["type"] != "audio":
            pass
        with self.assertRaises(BusyError):
            next(convo.stream_turn(turn_id="b", text="Not stopped yet"))
        convo.interrupt("a", heard=1)
        # A new turn waits for the interrupted one instead of being rejected.
        replies = []
        follow_up = threading.Thread(target=lambda: replies.extend(convo.stream_turn(turn_id="b", text="Next", speak=False)))
        convo.brain.deltas = ("Sure.",)
        follow_up.start()
        self.assertTrue(list(events)[-1]["interrupted"])
        follow_up.join(3)
        self.assertEqual(replies[-1]["reply"], "Sure.")
        self.assertEqual([m["content"] for m in convo.brain.prompts[1][1:]], ["Count", ONE, "Next"])

    def test_interrupting_after_generation_trims_history(self):
        convo = conversation(FakeBrain(f"{ONE} {TWO}"))
        list(convo.stream_turn(turn_id="a", text="Count"))
        convo.interrupt("a", heard=1)
        convo.interrupt("a", heard=0)  # Only the first report counts.
        self.assertEqual([m["content"] for m in convo.history], ["Count", ONE])
        list(convo.stream_turn(turn_id="b", text="Again"))
        convo.interrupt("b", heard=0, discard=True)
        self.assertEqual([m["content"] for m in convo.history], ["Count", ONE])

    def test_interrupt_that_arrives_first_still_stops_the_turn(self):
        convo = conversation(FakeBrain("Never said."))
        convo.interrupt("a", heard=0, discard=True)
        events = list(convo.stream_turn(turn_id="a", audio=b"wav"))
        self.assertEqual([e["type"] for e in events], ["done"])
        self.assertEqual((convo.history, convo.brain.prompts), ([], []))
        convo.stt.transcribe.assert_not_called()

    def test_closing_the_stream_stops_the_turn_and_frees_the_lock(self):
        convo = conversation(FakeBrain("One. ", threading.Event()))
        events = convo.stream_turn(turn_id="a", text="Hi")
        next(events)
        events.close()
        self.assertFalse(convo.lock.locked())
        self.assertEqual(convo.history, [])

    def test_failures(self):
        convo = conversation(FakeBrain("Well, ", RuntimeError("Model gone")))
        with self.assertRaisesRegex(RuntimeError, "Model gone"):
            list(convo.stream_turn(turn_id="a", text="Hi"))
        self.assertEqual(convo.history, [])
        self.assertFalse(convo.lock.locked())
        convo = conversation(FakeBrain(f"{ONE} {TWO}"))
        convo.voice.synthesize.side_effect = RuntimeError("No voice")
        events = list(convo.stream_turn(turn_id="a", text="Hi"))
        self.assertEqual([e["type"] for e in events].count("warning"), 1)
        self.assertEqual(convo.voice.synthesize.call_count, 1)
        self.assertEqual(events[-1]["reply"], f"{ONE} {TWO}")
        for bad in ({"turn_id": "bad id", "text": "x"}, {"turn_id": "a"}, {"turn_id": "a", "text": " "}):
            with self.assertRaises(ValueError):
                next(convo.stream_turn(**bad))
        self.assertFalse(convo.lock.locked())

    def test_cloned_voice_waits_for_the_whole_answer_only_when_it_needs_the_gpu(self):
        for alone, spoken in ((True, [f"{ONE} {TWO}"]), (False, [ONE, TWO])):
            convo = conversation(FakeBrain(ONE + " ", TWO), voice_provider="qwen", release_after_turn=alone)
            list(convo.stream_turn(turn_id="a", text="Hi"))
            self.assertEqual([call.args[0] for call in convo.voice.synthesize.call_args_list], spoken)

    def test_history_never_starts_with_an_answer(self):
        convo = conversation(FakeBrain("Fine."), max_history_turns=1)
        convo.interrupt("a", heard=0)
        list(convo.stream_turn(turn_id="a", text="First"))
        list(convo.stream_turn(turn_id="b", text="Second"))
        list(convo.stream_turn(turn_id="c", text="Third"))
        self.assertEqual([m["role"] for m in convo.history], ["user", "assistant"])

    def test_preload_warms_speech_models_too(self):
        convo = conversation(Mock(preload=Mock(return_value=1)), preload_brain=True, voice_provider="kokoro")
        convo.stt.warm.side_effect = RuntimeError("Weights missing")
        warmed = threading.Event()
        convo.voice.warm.side_effect = warmed.set
        self.assertTrue(convo.start_preload())
        self.assertTrue(warmed.wait(2))


class StreamHttpTests(unittest.TestCase):
    def serve(self, *deltas):
        self.convo = conversation(FakeBrain(*deltas))
        self.server = LocalServer(self.convo, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, body, **headers):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("POST", path, json.dumps(body), {"Origin": self.server.origin, "X-Local-Token": self.server.token,
                                                            "Content-Type": "application/json", **headers})
        return connection.getresponse()

    def test_events_arrive_as_they_happen(self):
        gate = threading.Event()
        self.serve(ONE + " ", gate, "Bye.")
        response = self.post("/api/turn/stream", {"turn_id": "a", "message": "Hi"})
        self.assertEqual((response.status, response.headers["Content-Type"]), (200, "application/x-ndjson; charset=utf-8"))
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        events = [json.loads(response.readline()) for _ in range(3)]
        self.assertEqual([e["type"] for e in events], ["transcript", "text", "audio"])
        self.assertEqual(base64.b64decode(events[2]["audio_b64"]), WAV)
        gate.set()
        rest = [json.loads(line) for line in response]
        self.assertEqual(rest[-1]["type"], "done")

    def test_interrupt_ends_the_stream(self):
        self.serve("One. ", threading.Event())
        response = self.post("/api/turn/stream", {"turn_id": "a", "message": "Hi", "speak": False})
        response.readline()
        self.assertEqual(self.post("/api/interrupt", {"turn_id": "a"}).status, 200)
        self.assertTrue(json.loads(response.readlines()[-1])["interrupted"])

    def test_page_leaving_stops_generation(self):
        # Large deltas, so that the server notices the closed connection.
        self.serve("One. ", *["more " * 200] * 5000, threading.Event())
        response = self.post("/api/turn/stream", {"turn_id": "a", "message": "Hi", "speak": False})
        response.readline()
        response.close()
        deadline = time.monotonic() + 5
        while self.convo.lock.locked() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(self.convo.lock.locked())

    def test_page_leaving_during_an_ordinary_answer_is_not_an_error(self):
        handler = Handler.__new__(Handler)
        handler._send_headers = Mock()
        # Windows reports a page that has just closed as an aborted connection.
        for error in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            handler.wfile = Mock(write=Mock(side_effect=error))
            handler._json(200, {})
            handler.wfile.write.assert_called_once()

    def test_rejections_use_normal_status_codes(self):
        self.serve(RuntimeError("Model gone"))
        self.assertEqual(self.post("/api/turn/stream", {"turn_id": "a", "message": "x"}, **{"X-Local-Token": "bad"}).status, 403)
        self.assertEqual(self.post("/api/interrupt", {"turn_id": "a"}, Origin="https://evil.example").status, 403)
        for body in ({"message": "x"}, {"turn_id": 5, "message": "x"}, {"turn_id": "a"}, {"turn_id": "a", "message": "x", "extra": 1}):
            self.assertEqual(self.post("/api/turn/stream", body).status, 400, body)
        for body in ({}, {"turn_id": "a", "heard": -1}, {"turn_id": "a", "heard": True}, {"turn_id": "a", "discard": 1}, {"turn_id": "a", "x": 1}):
            self.assertEqual(self.post("/api/interrupt", body).status, 400, body)
        self.convo.lock.acquire()
        self.assertEqual(self.post("/api/turn/stream", {"turn_id": "a", "message": "x"}).status, 409)
        self.convo.lock.release()
        # An error after the transcript arrives inside the stream.
        events = [json.loads(line) for line in self.post("/api/turn/stream", {"turn_id": "a", "message": "x"})]
        self.assertEqual(events[-1], {"type": "error", "error": "Model gone"})


if __name__ == "__main__":
    unittest.main()
