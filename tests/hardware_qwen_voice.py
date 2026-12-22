"""Real-GPU check for the Qwen voice clone. Not part of the automated checks.

Uses data/voice_ref.wav and data/voice_ref.txt, or --reference/--transcript. A recording
in %LOCALAPPDATA%/Antitype comes first, as in the app.
Without an authorized recording, use a synthetic Kokoro clip as the reference.
Audio is written only under the ignored data/ directory.

    .\\.venv-local\\Scripts\\python.exe tests\\hardware_qwen_voice.py --other data\\other.wav

--other is an optional clip of a different voice: a clone should score closer
to its own reference than to that clip.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antitype_local.audio import QwenVoice, WhisperSTT, find_voice_reference, pcm_wav, read_wav, split_text  # noqa: E402
from antitype_local.config import load_config  # noqa: E402

SENTENCES = [
    "Hello, this is a short test of my cloned voice.",
    "The train to the coast leaves at seven fifteen, so we should pack tonight.",
    "I checked the weather, and it looks sunny until Thursday. Would you like me to plan a picnic?",
]


def words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]", " ", text.casefold()).split()


def word_error_rate(expected: str, heard: str) -> float:
    a, b = words(expected), words(heard)
    row = list(range(len(b) + 1))
    for i, left in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, right in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (left != right))
    return row[-1] / max(1, len(a))


def device_used_mib() -> int | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits", "-i", "0"],
                             capture_output=True, text=True, timeout=5, check=True).stdout
        return int(out.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def to_16k(audio: bytes) -> bytes:
    import librosa
    import numpy as np
    pcm, rate = read_wav(audio, 120, force_16k=False)
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    samples = librosa.resample(samples, orig_sr=rate, target_sr=16000)
    return pcm_wav((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes(), 16000)


def embedding(voice: QwenVoice, audio: bytes):
    """Speaker embedding from Qwen's own encoder, normalized."""
    import numpy as np
    pcm, rate = read_wav(audio, 120, force_16k=False)
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    item = voice.model.model.create_voice_clone_prompt(ref_audio=(samples, rate), x_vector_only_mode=True)[0]
    vector = item.ref_spk_embedding.float().flatten()
    return vector / vector.norm()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("antitype-local.toml"))
    parser.add_argument("--reference")
    parser.add_argument("--transcript")
    parser.add_argument("--other", type=Path)
    parser.add_argument("--out", type=Path, default=Path("data/qwen-check"))
    args = parser.parse_args()
    cfg = load_config(args.config)
    cfg = replace(cfg, release_after_turn=False,
                  reference_audio=args.reference or cfg.reference_audio,
                  reference_transcript=args.transcript or cfg.reference_transcript)
    args.out.mkdir(parents=True, exist_ok=True)
    report = {"device_mib_before": device_used_mib()}
    voice = QwenVoice(cfg)
    start = time.perf_counter()
    voice._load()
    report["load_seconds"] = round(time.perf_counter() - start, 2)
    torch = voice.torch
    report["device_mib_loaded"] = device_used_mib()
    clips = []
    for index, text in enumerate(SENTENCES):
        torch.cuda.reset_peak_memory_stats()
        first = next(split_text(text, cfg.max_chunk_chars))
        start = time.perf_counter()
        audio = voice.synthesize(text)
        elapsed = time.perf_counter() - start
        with wave.open(BytesIO(audio)) as reader:
            seconds = reader.getnframes() / reader.getframerate()
        (args.out / f"clone-{index}-{time.time_ns()}.wav").write_bytes(audio)
        clips.append((text, audio, {"text": text, "sentences_in_reply": len(list(split_text(text, cfg.max_chunk_chars))),
                                    "first_part_chars": len(first), "generation_seconds": round(elapsed, 2),
                                    "audio_seconds": round(seconds, 2), "real_time_factor": round(elapsed / seconds, 2),
                                    "torch_peak_mib": round(torch.cuda.max_memory_reserved() / 1024 ** 2),
                                    "device_mib": device_used_mib()}))
    reference = embedding(voice, find_voice_reference(cfg)[0].read_bytes())
    other = embedding(voice, args.other.read_bytes()) if args.other else None
    if other is not None:
        report["reference_vs_other"] = round(float(reference @ other), 3)
    for _, audio, row in clips:
        vector = embedding(voice, audio)
        row["similarity_to_reference"] = round(float(reference @ vector), 3)
        if other is not None:
            row["similarity_to_other"] = round(float(other @ vector), 3)
    voice.release()
    report["device_mib_released"] = device_used_mib()
    stt = WhisperSTT(cfg)
    for text, audio, row in clips:
        row["heard"] = stt.transcribe(to_16k(audio))
        row["word_error_rate"] = round(word_error_rate(text, row["heard"]), 3)
    report["clips"] = [row for _, _, row in clips]
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
