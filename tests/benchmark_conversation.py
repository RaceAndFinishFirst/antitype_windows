"""Measure how soon a spoken reply starts, with the real local models.

Needs a running dedicated Ollama (start-local.ps1 starts one) and the installed
speech models. Questions are spoken by the selected voice, so no microphone is
needed. Run from the repository folder, for example:

  .venv-local/Scripts/python.exe tests/benchmark_conversation.py --voice kokoro --model qwen3:4b --model qwen3:4b-instruct

Prints one JSON object. "first_audio_ms" is the wait from the end of the
recording to the first playable speech; "without_streaming_ms" adds up all the
steps, which was the wait before replies were spoken piece by piece.
"gaps_ms" lists the silences inside a reply, where one piece had been heard
before the next was ready. It assumes that playback starts as soon as a piece
arrives. --face renders each piece on the GPU as well, as in the page, and then
"page_gaps_ms" adds the page's wait for the first frames after each silence.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
import statistics
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antitype_local.audio import pcm_wav, read_wav
from antitype_local.config import load_config
from antitype_local import runtime
from antitype_local.runtime import Conversation

QUESTIONS = ("What is a good way to start the morning?", "Why is the sky blue?",
             "Can you suggest a quick dinner with eggs?", "What should I look for when buying a used car?")


def to_16k(wav: bytes) -> bytes:
    """Linear resampling is enough for a test question."""
    import numpy as np
    pcm, rate = read_wav(wav, 25, force_16k=False)
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    count = int(len(samples) * 16000 / rate)
    return pcm_wav(np.interp(np.arange(count) * rate / 16000, np.arange(len(samples)), samples).astype("<i2").tobytes(), 16000)


class TimedVoice:
    """The real voice, noting how long each piece took."""

    def __init__(self, voice):
        self.voice, self.seconds = voice, []

    def synthesize(self, text: str) -> bytes:
        begun = time.perf_counter()
        wav = self.voice.synthesize(text)
        self.seconds.append(time.perf_counter() - begun)
        return wav


def start_face(cfg):
    from antitype_local.face import Face
    face = Face(cfg)
    face.start()
    while (status := face.status())["state"] != "ready":
        if status["state"] in ("failed", "off"):
            raise RuntimeError(status["reason"])
        time.sleep(0.5)
    return face


def drain(face, job: int, heard_from: float, late_ms: list[int], piece: dict) -> None:
    """Take the frames as the page does, noting those that miss their moment in the speech."""
    count, done = 0, False
    while not done:
        header, frames = face.frames(job, count)
        now = time.perf_counter()
        late_ms.extend(round(late * 1000) for i in range(len(frames)) if (late := now - heard_from - (count + i) / 25) > 0)
        count, done = count + len(frames), header["done"]
        if count >= 4 or done:
            piece.setdefault("face_ready", now)


def page_gaps(pieces: list[dict]) -> list[int]:
    """Silences in the page, which waits up to a second for the face whenever nothing is playing."""
    gaps, until = [], None
    for piece in pieces:
        starts = piece["arrived"]
        if until is None or starts > until:
            starts = max(starts, min(starts + 1, piece.get("face_ready", starts + 1)))
        if until is not None and starts > until:
            gaps.append(round((starts - until) * 1000))
        until = max(starts, until or starts) + piece["speech_ms"] / 1000
    return gaps


def measure(conversation: Conversation, recordings: list[bytes], face=None) -> list[dict]:
    turns = []
    for number, recording in enumerate(recordings):
        pieces, gaps, late_ms, heard_until = [], [], [], None
        conversation.voice.seconds.clear()
        for event in conversation.stream_turn(turn_id=f"benchmark-{number}", audio=recording):
            if event["type"] == "warning":
                raise RuntimeError(event["text"])
            if event["type"] != "audio":
                continue
            now = time.perf_counter()
            pcm, rate = read_wav(event["audio"], 60, force_16k=False)
            if heard_until is not None and now > heard_until:
                gaps.append(round((now - heard_until) * 1000))
            # The page holds the first piece back for about 0.3 s while the face gets ready.
            heard_from = max(now + (0.3 if face is not None and heard_until is None else 0), heard_until or now)
            heard_until = heard_from + len(pcm) / 2 / rate
            pieces.append({"chars": len(event["text"]), "speech_ms": round(len(pcm) / 2 / rate * 1000), "arrived": now})
            if face is not None and (job := face.submit(event["audio"])) is not None:
                threading.Thread(target=drain, args=(face, job, heard_from, late_ms, pieces[-1]), daemon=True).start()
        for piece, seconds in zip(pieces, conversation.voice.seconds):
            piece["voice_ms"] = round(seconds * 1000)
        turns.append({**event["timing"], "without_streaming_ms": sum(event["timing"][key] for key in ("stt_ms", "brain_ms", "voice_ms")),
                      "gaps_ms": gaps, "pieces": pieces, "reply_chars": len(event["reply"])})
        if face is not None:  # The face finishes one reply before the next question, as when listening to it.
            time.sleep(max(0, heard_until - time.perf_counter()))
            turns[-1].update(late_frames=len(late_ms), latest_frame_ms=max(late_ms, default=0),
                             page_gaps_ms=page_gaps(pieces))
        for piece in pieces:
            piece.pop("arrived")
            piece.pop("face_ready", None)
    return turns


def measure_interruption(conversation: Conversation) -> dict:
    """How long after an interruption the next turn can start."""
    events = conversation.stream_turn(turn_id="benchmark-interrupt", text="Tell me a long story about a lighthouse.")
    while next(events)["type"] != "audio":
        pass
    begun = time.perf_counter()
    conversation.interrupt("benchmark-interrupt", heard=1)
    for _ in events:
        pass
    return {"free_again_ms": round((time.perf_counter() - begun) * 1000)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path("antitype-local.toml"))
    parser.add_argument("--voice", choices=["system", "flite", "kokoro", "qwen"], default="kokoro")
    parser.add_argument("--model", action="append", help="Installed Ollama model; repeat to compare several")
    parser.add_argument("--kokoro-threads", type=int)
    parser.add_argument("--whisper-threads", type=int)
    parser.add_argument("--first-piece", type=int, metavar="CHARS", help="With --voice qwen --face: aim the opening piece at this length instead")
    parser.add_argument("--face", action="store_true", help="Render the lifelike face at the same time")
    parser.add_argument("--question", action="append", help="Ask this instead; repeat for several. The first one is a cold start")
    args = parser.parse_args()
    cfg = replace(load_config(args.config), voice_provider=args.voice)
    if args.face:
        cfg = replace(cfg, face_enabled=True)
    if args.kokoro_threads:
        cfg = replace(cfg, kokoro_threads=args.kokoro_threads)
    if args.whisper_threads is not None:
        cfg = replace(cfg, whisper_threads=args.whisper_threads)
    if args.first_piece:
        runtime.SHARED_GPU = replace(runtime.SHARED_GPU, first_chars=args.first_piece, min_chars=min(45, args.first_piece - 10),
                                     first_min=args.first_piece - 10, first_max=args.first_piece + 15)
    first = Conversation(cfg.validated())
    recordings = [to_16k(first.voice.synthesize(question)) for question in args.question or QUESTIONS]
    face = start_face(cfg) if args.face else None
    report = {"voice": args.voice, "kokoro_threads": cfg.kokoro_threads, "whisper_threads": cfg.whisper_threads,
              "first_piece": args.first_piece, "face": args.face, "models": {}}
    for model in args.model or [cfg.model]:
        # Share the speech models, which are warm by now; the language model is cold.
        conversation = Conversation(replace(cfg, model=model), stt=first.stt, voice=TimedVoice(first.voice))
        turns = measure(conversation, recordings, face)
        warm = turns[1:]
        report["models"][model] = {
            "cold": turns[0], "warm": warm,
            "warm_median": {key: statistics.median(turn[key] for turn in warm)
                            for key in ("stt_ms", "first_text_ms", "first_audio_ms", "without_streaming_ms")},
            "gaps_ms": [gap for turn in turns for gap in turn["gaps_ms"]],
            "interruption": measure_interruption(conversation)}
    if face is not None:
        face.stop()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
