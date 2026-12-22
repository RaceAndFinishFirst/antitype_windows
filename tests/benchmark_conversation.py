"""Measure how soon a spoken reply starts, with the real local models.

Needs a running dedicated Ollama (start-local.ps1 starts one) and the installed
speech models. Questions are spoken by the selected voice, so no microphone is
needed. Run from the repository folder, for example:

  .venv-local/Scripts/python.exe tests/benchmark_conversation.py --voice kokoro --model qwen3:4b --model qwen3:4b-instruct

Prints one JSON object. "first_audio_ms" is the wait from the end of the
recording to the first playable speech; "without_streaming_ms" adds up all the
steps, which was the wait before replies were spoken piece by piece.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antitype_local.audio import pcm_wav, read_wav
from antitype_local.config import load_config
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


def measure(conversation: Conversation, recordings: list[bytes]) -> list[dict]:
    turns = []
    for number, recording in enumerate(recordings):
        pieces = 0
        for event in conversation.stream_turn(turn_id=f"benchmark-{number}", audio=recording):
            pieces += event["type"] == "audio"
            if event["type"] == "warning":
                raise RuntimeError(event["text"])
        turns.append({**event["timing"], "without_streaming_ms": sum(event["timing"][key] for key in ("stt_ms", "brain_ms", "voice_ms")), "pieces": pieces,
                      "reply_chars": len(event["reply"])})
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
    args = parser.parse_args()
    cfg = replace(load_config(args.config), voice_provider=args.voice)
    if args.kokoro_threads:
        cfg = replace(cfg, kokoro_threads=args.kokoro_threads)
    first = Conversation(cfg)
    recordings = [to_16k(first.voice.synthesize(question)) for question in QUESTIONS]
    report = {"voice": args.voice, "kokoro_threads": cfg.kokoro_threads, "models": {}}
    for model in args.model or [cfg.model]:
        # Share the speech models, which are warm by now; the language model is cold.
        conversation = Conversation(replace(cfg, model=model), stt=first.stt, voice=first.voice)
        turns = measure(conversation, recordings)
        warm = turns[1:]
        report["models"][model] = {
            "cold": turns[0], "warm": warm,
            "warm_median": {key: statistics.median(turn[key] for turn in warm)
                            for key in ("stt_ms", "first_text_ms", "first_audio_ms", "without_streaming_ms")},
            "interruption": measure_interruption(conversation)}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
