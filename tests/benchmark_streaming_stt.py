"""Opt-in offline CPU ASR experiment; no microphone, downloads, or server needed.

Run from the repository root with .venv-local/Scripts/python.exe.  This is a
benchmark, not an automated integration test.  Audio arrives on a simulated
clock; actual processing wall time is measured and projected onto that clock.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from antitype_local.audio import FliteVoice, WhisperSTT, offline_environment, pcm_wav, read_wav
from antitype_local.config import load_config

RATE = 16000
BYTES_PER_SECOND = RATE * 2
SYNTHETIC_TEXT = "Hello Antitype. I am testing local English transcription before I finish speaking."
SHERPA_FILES = {
    "encoder": "encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
    "decoder": "decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
    "joiner": "joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
    "tokens": "tokens.txt",
}


def whisper_text(engine, pcm):
    try:
        return engine.transcribe(pcm_wav(pcm, RATE))
    except ValueError as exc:
        if str(exc) in {"No audible speech detected.", "No speech detected. Try again."}:
            return ""
        raise


class RollingWhisper:
    """Re-decode accumulated audio, matching the inexpensive first integration."""

    def __init__(self, cfg, interval):
        self.engine = WhisperSTT(cfg)
        self.audio = bytearray()
        self.next_preview = 2.0
        self.interval = interval

    def accept(self, chunk, offset, busy):
        self.audio.extend(chunk)
        if offset < self.next_preview or busy:
            return None
        self.next_preview = offset + self.interval
        return whisper_text(self.engine, bytes(self.audio))

    def finish(self):
        return whisper_text(self.engine, bytes(self.audio))


class SherpaStreaming:
    def __init__(self, folder, threads):
        paths = {key: folder / name for key, name in SHERPA_FILES.items()}
        missing = [str(path) for path in paths.values() if not path.is_file()]
        if missing:
            raise RuntimeError("Local sherpa model files missing: " + ", ".join(missing))
        try:
            import numpy as np
            import sherpa_onnx
        except (ImportError, OSError) as exc:
            raise RuntimeError("Optional sherpa-onnx CPU package is not installed or failed to load.") from exc
        self.np = np
        self.rec = sherpa_onnx.OnlineRecognizer.from_transducer(
            **{key: str(path) for key, path in paths.items()}, num_threads=threads,
            sample_rate=RATE, feature_dim=80, decoding_method="greedy_search", provider="cpu",
        )
        self.stream = self.rec.create_stream()

    def _decode(self):
        while self.rec.is_ready(self.stream):
            self.rec.decode_stream(self.stream)
        return self.rec.get_result(self.stream).strip()

    def accept(self, chunk, offset, busy):
        samples = self.np.frombuffer(chunk, dtype="<i2").astype(self.np.float32) / 32768
        self.stream.accept_waveform(RATE, samples)
        return self._decode()

    def finish(self):
        # Model lookahead at end of utterance: follow upstream offline example.
        self.stream.accept_waveform(RATE, self.np.zeros(int(0.66 * RATE), dtype=self.np.float32))
        self.stream.input_finished()
        return self._decode()


class VoskStreaming:
    def __init__(self, folder):
        if not folder.is_dir() or not (folder / "am").is_dir():
            raise RuntimeError(f"Local Vosk model directory missing or incomplete: {folder}")
        try:
            from vosk import KaldiRecognizer, Model, SetLogLevel
        except (ImportError, OSError) as exc:
            raise RuntimeError("Optional vosk CPU package is not installed or failed to load.") from exc
        SetLogLevel(-1)
        self.rec = KaldiRecognizer(Model(str(folder)), RATE)
        self.segments = []

    def _append(self, result):
        text = json.loads(result).get("text", "")
        if text:
            self.segments.append(text)

    def accept(self, chunk, offset, busy):
        if self.rec.AcceptWaveform(chunk):
            self._append(self.rec.Result())
            return " ".join(self.segments)
        partial = json.loads(self.rec.PartialResult()).get("partial", "")
        return " ".join(self.segments + [partial]).strip()

    def finish(self):
        self._append(self.rec.FinalResult())
        return " ".join(self.segments)


def word_error_rate(reference, hypothesis):
    """Lowercase word edit distance, ignoring punctuation (None for no reference words)."""
    ref = re.findall(r"[a-z0-9']+", reference.lower())
    hyp = re.findall(r"[a-z0-9']+", hypothesis.lower())
    if not ref:
        return None
    previous = list(range(len(hyp) + 1))
    for i, left in enumerate(ref, 1):
        current = [i]
        for j, right in enumerate(hyp, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (left != right)))
        previous = current
    return previous[-1] / len(ref)


def simulate(provider, pcm, chunk_bytes, setup_seconds, reference=None, show_text=False):
    duration = len(pcm) / BYTES_PER_SECOND
    done_at = setup_seconds
    compute = 0.0
    first_partial_at = None
    first_audio_offset = None
    last_text = ""
    updates = 0
    deadline_misses = 0
    for end in range(chunk_bytes, len(pcm) + chunk_bytes, chunk_bytes):
        chunk = pcm[end - chunk_bytes:end]
        offset = min(end, len(pcm)) / BYTES_PER_SECOND
        start = perf_counter()
        # Rolling preview work may be skipped while the decoder is busy or
        # when the complete utterance is already available for final decoding.
        preview = provider.accept(chunk, offset, done_at > offset or offset >= duration)
        elapsed = perf_counter() - start
        compute += elapsed
        done_at = max(done_at, offset) + elapsed
        if done_at > offset + chunk_bytes / BYTES_PER_SECOND:
            deadline_misses += 1
        if preview and preview != last_text:
            updates += 1
            if first_partial_at is None:
                first_partial_at, first_audio_offset = done_at, offset
            last_text = preview
            if show_text:
                print(f"[{done_at:.2f}s simulated] {preview}")
    start = perf_counter()
    final = provider.finish()
    finish_compute = perf_counter() - start
    compute += finish_compute
    done_at = max(done_at, duration) + finish_compute
    stats = {
        "audio_seconds": round(duration, 3),
        "setup_seconds": round(setup_seconds, 3),
        "first_preview_audio_offset": None if first_audio_offset is None else round(first_audio_offset, 3),
        "first_preview_simulated_seconds": None if first_partial_at is None else round(first_partial_at, 3),
        "changed_nonempty_previews": updates,
        "chunk_deadline_misses": deadline_misses,
        "processing_seconds_including_finish": round(compute, 3),
        "processing_rtf_excluding_setup": round(compute / duration, 3),
        "final_compute_seconds": round(finish_compute, 3),
        "final_simulated_delay_after_audio_end_seconds": round(done_at - duration, 3),
        "final_word_error_rate": None if reference is None else word_error_rate(reference, final),
    }
    if show_text:
        stats["final_text"] = final
    return stats


def self_test():
    class FakeProvider:
        received = b""

        def accept(self, chunk, offset, busy):
            self.received += chunk
            return "hello" if offset < 0.4 else "hello world"

        def finish(self):
            return "hello world"

    pcm = bytes(BYTES_PER_SECOND // 2)
    fake = FakeProvider()
    stats = simulate(fake, pcm, BYTES_PER_SECOND // 5, 0, "Hello, world!")
    assert fake.received == pcm
    assert stats["changed_nonempty_previews"] == 2
    assert stats["first_preview_audio_offset"] == 0.2
    assert stats["final_word_error_rate"] == 0
    assert word_error_rate("one two three", "one four") == 2 / 3
    assert word_error_rate("", "one") is None
    print("Offline harness self-test passed (fake provider; no actual ASR).")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--provider", choices=("whisper", "sherpa", "vosk"), default="whisper")
    ap.add_argument("--wav", type=Path, help="Optional local 16 kHz mono PCM16 WAV; otherwise generate Flite speech")
    ap.add_argument("--reference", help="Optional expected transcript for --wav, used for approximate WER")
    ap.add_argument("--model-dir", type=Path, help="Local model directory for sherpa or Vosk (no model discovery/download)")
    ap.add_argument("--interval", type=float, default=3, help="Seconds between rolling Whisper previews")
    ap.add_argument("--chunk-ms", type=int, default=200, help="Simulated chunk duration")
    ap.add_argument("--threads", type=int, default=2, help="CPU sherpa decoder threads")
    ap.add_argument("--show-text", action="store_true", help="Print transcripts; otherwise report metrics only")
    ap.add_argument("--self-test", action="store_true", help="Validate harness using fake PCM and fake provider only")
    args = ap.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not (100 <= args.chunk_ms <= 1000 and 0.5 <= args.interval <= 10 and 1 <= args.threads <= 8):
        ap.error("Use chunk-ms 100–1000, interval 0.5–10, and threads 1–8.")
    if args.model_dir and args.provider == "whisper":
        ap.error("Whisper uses the local config's whisper_path; --model-dir is for sherpa/Vosk.")
    offline_environment()
    cfg = load_config(ROOT / "antitype-local.toml")
    try:
        if args.wav:
            if args.wav.stat().st_size > cfg.max_recording_seconds * BYTES_PER_SECOND + 65536:
                raise ValueError("WAV exceeds the configured recording size limit.")
            wav, reference = args.wav.read_bytes(), args.reference
        else:
            wav, reference = FliteVoice(cfg).synthesize(SYNTHETIC_TEXT), SYNTHETIC_TEXT
        pcm, _ = read_wav(wav, cfg.max_recording_seconds)
        start = perf_counter()
        if args.provider == "whisper":
            provider = RollingWhisper(cfg, args.interval)
        elif args.provider == "sherpa":
            folder = args.model_dir or cfg.path("data/local-models/sherpa-zipformer-en")
            provider = SherpaStreaming(folder, args.threads)
        else:
            folder = args.model_dir or cfg.path("data/local-models/vosk-model-small-en-us-0.15")
            provider = VoskStreaming(folder)
        setup = perf_counter() - start
        stats = simulate(provider, pcm, args.chunk_ms * BYTES_PER_SECOND // 1000, setup,
                         reference, args.show_text)
        print(json.dumps({"provider": args.provider, "clock": "simulated_audio_arrival",
                          "warmup": "cold_process; Whisper loads lazily on first decode", **stats}, indent=2))
        return 0
    except (RuntimeError, ValueError, ImportError, OSError) as exc:
        print(f"Benchmark unavailable: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
