"""Gate A — Local Qwen3-TTS MLX streaming voice-cloning benchmark."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time

import mlx.core as mx
from mlx_audio.tts.utils import load_model
import numpy as np
import soundfile as sf

DEFAULT_MODEL = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
DEFAULT_TEXT = (
    "Hey, I'm still at the desk finishing up the task you gave me. "
    "Let me know if you want me to change anything and I'll handle it right away."
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gate A: benchmark local Qwen3-TTS MLX zero-shot streaming synthesis."
    )
    parser.add_argument(
        "--ref-audio",
        type=Path,
        required=True,
        help="Path to 10-15s reference WAV (>=24 kHz mono).",
    )
    parser.add_argument(
        "--ref-text",
        type=str,
        default="",
        help="Exact literal transcript of --ref-audio (required only when --clone-mode=icl).",
    )
    parser.add_argument(
        "--clone-mode",
        type=str,
        choices=("x_vector", "icl"),
        default="icl",
        help="Voice cloning mode: 'icl' (accent + speaker lock, default) or 'x_vector'.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=DEFAULT_MODEL,
        help=f"HF model repo ID (default: {DEFAULT_MODEL}; fallback: mlx-community/Qwen3-TTS-12Hz-0.6B-Base-bf16).",
    )
    parser.add_argument(
        "--text",
        type=str,
        default=DEFAULT_TEXT,
        help="Test utterance to synthesize (default: 2-sentence demo reply).",
    )
    parser.add_argument(
        "--streaming-interval",
        type=float,
        default=0.32,
        help="Streaming chunk interval in seconds (default: 0.32).",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=1024,
        help="Max tokens guard against EOS loops (default: 1024).",
    )
    parser.add_argument(
        "--no-warmup",
        action="store_true",
        help="Skip the short warmup pass (measures cold Metal compile + ICL encode).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("out_gate_a.wav"),
        help="Output 24 kHz mono PCM16 WAV path (default: out_gate_a.wav).",
    )
    return parser.parse_args()


def load_ref_audio_mx(path: Path) -> mx.array:
    data, sr = sf.read(str(path), dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr < 24000:
        print(
            f"WARNING: --ref-audio is {sr} Hz (recommended: >=24000 Hz mono).",
            file=sys.stderr,
        )
    return mx.array(np.ascontiguousarray(data, dtype=np.float32))


def main() -> int:
    args = parse_args()

    if not args.ref_audio.is_file():
        print(f"ERROR: --ref-audio not found: {args.ref_audio}", file=sys.stderr)
        return 1

    ref_text = args.ref_text.strip()
    if args.clone_mode == "icl" and not ref_text:
        print("ERROR: --ref-text must be a non-empty literal transcript when --clone-mode=icl.", file=sys.stderr)
        return 1
    if ref_text.endswith(".txt") and Path(ref_text).is_file():
        print(
            "WARNING: --ref-text looks like a .txt file path. Pass the exact literal transcript "
            '(e.g. --ref-text "$(cat voice_ref.txt)").',
            file=sys.stderr,
        )
    effective_ref_text = ref_text if args.clone_mode == "icl" else None

    info = sf.info(str(args.ref_audio))
    if info.samplerate < 24000 or info.channels != 1:
        print(
            f"WARNING: --ref-audio is {info.samplerate} Hz, {info.channels} ch "
            "(recommended: >=24000 Hz, 1 ch mono).",
            file=sys.stderr,
        )

    print(f"Loading model: {args.model}")
    t_load_start = time.perf_counter()
    model = load_model(args.model)
    model_load_s = time.perf_counter() - t_load_start

    ref_audio_mx = load_ref_audio_mx(args.ref_audio)

    warmup_s: float | None = None
    if not args.no_warmup:
        print(f"Running short warmup pass (mode={args.clone_mode})...")
        t_warm = time.perf_counter()
        # Never pass a `voice`/speaker argument to Qwen3-TTS Base checkpoints.
        for result in model.generate(
            text="Ready now.",
            ref_audio=ref_audio_mx,
            ref_text=effective_ref_text,
            lang_code="auto",
            stream=True,
            streaming_interval=args.streaming_interval,
            max_tokens=64,
            temperature=0.6,
            top_p=0.9,
            split_pattern="",
        ):
            mx.eval(result.audio)
        warmup_s = time.perf_counter() - t_warm

    chunks: list[np.ndarray] = []
    sample_rate = 24000
    ttfa_s: float | None = None
    first_chunk_samples = 0

    print(
        f"Streaming synthesis (mode={args.clone_mode}, interval={args.streaming_interval}s, "
        f"max_tokens={args.max_tokens})..."
    )
    t_synth_start = time.perf_counter()
    # Never pass a `voice`/speaker argument to Qwen3-TTS Base checkpoints.
    stream = model.generate(
        text=args.text.strip(),
        ref_audio=ref_audio_mx,
        ref_text=effective_ref_text,
        lang_code="auto",
        stream=True,
        streaming_interval=args.streaming_interval,
        max_tokens=args.max_tokens,
        temperature=0.6,
        top_p=0.9,
        split_pattern="",
    )

    for result in stream:
        if result.sample_rate:
            sample_rate = int(result.sample_rate)
        mx.eval(result.audio)
        chunk = np.asarray(result.audio, dtype=np.float32).reshape(-1)
        if chunk.size == 0:
            continue
        if ttfa_s is None:
            ttfa_s = time.perf_counter() - t_synth_start
            first_chunk_samples = chunk.size
        chunks.append(chunk)

    total_synth_s = time.perf_counter() - t_synth_start

    if not chunks:
        print("ERROR: model yielded zero audio samples.", file=sys.stderr)
        return 1

    audio = np.clip(np.concatenate(chunks), -1.0, 1.0)
    audio_duration_s = audio.size / float(sample_rate)
    rtf = total_synth_s / audio_duration_s if audio_duration_s > 0 else float("inf")
    speed = audio_duration_s / total_synth_s if total_synth_s > 0 else 0.0

    first_chunk_dur_s = first_chunk_samples / float(sample_rate)
    rem_dur_s = audio_duration_s - first_chunk_dur_s
    rem_synth_s = total_synth_s - (ttfa_s or 0.0)
    steady_rtf = rem_synth_s / rem_dur_s if rem_dur_s > 0 else rtf

    sf.write(str(args.output), audio, samplerate=sample_rate, subtype="PCM_16")

    label = "Warm" if not args.no_warmup else "Cold"
    print(f"\n--- Gate A Voice Benchmark ({label}) ---")
    print(f"Model:            {args.model}")
    print(f"Sample rate:      {sample_rate} Hz (mono PCM16)")
    print(f"Chunks:           {len(chunks)}")
    print(f"Model load time:  {model_load_s:.2f} s")
    if warmup_s is not None:
        print(f"Warmup time:      {warmup_s:.2f} s")
    print(f"{label} TTFA:        {ttfa_s:.3f} s ({ttfa_s * 1000:.0f} ms)")
    print(f"Total synth time: {total_synth_s:.2f} s")
    print(f"Audio duration:   {audio_duration_s:.2f} s")
    print(f"{label} RTF:         {rtf:.3f}x (target: well under 1.0x for Anam 480 ms prefill)")
    print(f"Steady-state RTF: {steady_rtf:.3f}x (post-first-chunk)")
    print(f"Realtime speed:   {speed:.2f}x real-time")
    print(f"Saved WAV:        {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
