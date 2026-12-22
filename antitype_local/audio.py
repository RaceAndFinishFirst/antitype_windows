"""Bounded local PCM validation, transcription and speech synthesis."""
from __future__ import annotations

import base64
import json
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from .config import LocalConfig

GIB = 1024 ** 3
SAMPLE_RATE = 16000


def offline_environment() -> None:
    # Explicitly prohibit automatic Hub downloads at runtime. Prefetch is a separate command.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_DATASETS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"


def read_wav(data: bytes, max_seconds: int, *, force_16k: bool = True) -> tuple[bytes, int]:
    if not data or len(data) > (max_seconds * 48000 * 2 + 65536):
        raise ValueError("Audio is missing or exceeds the duration limit.")
    try:
        with wave.open(BytesIO(data), "rb") as reader:
            rate = reader.getframerate()
            frames = reader.getnframes()
            if (reader.getnchannels() != 1 or reader.getsampwidth() != 2 or
                reader.getcomptype() != "NONE" or rate not in (16000, 22050, 24000, 44100, 48000)
                or (force_16k and rate != SAMPLE_RATE)):
                raise ValueError("Expected mono PCM16 WAV at 16 kHz." if force_16k else "Expected mono PCM16 WAV.")
            if frames < rate // 5 or frames > rate * max_seconds:
                raise ValueError("Recording must be at least 0.2 seconds and within the duration limit.")
            pcm = reader.readframes(frames)
            if len(pcm) != frames * 2:
                raise ValueError("Truncated PCM recording.")
            return pcm, rate
    except (wave.Error, EOFError, OverflowError) as exc:
        raise ValueError("Invalid WAV audio.") from exc


def pcm_wav(pcm: bytes, rate: int) -> bytes:
    if not pcm or len(pcm) % 2:
        raise ValueError("Invalid PCM16 data.")
    buffer = BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(pcm)
    return buffer.getvalue()


def split_text(text: str, limit: int):
    for sentence in re.split(r"(?<=[.!?])\s+", " ".join(text.split())):
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit + 1)
            if cut <= 0:
                cut = limit
            yield sentence[:cut].strip()
            sentence = sentence[cut:].strip()
        if sentence:
            yield sentence


def cuda_check(minimum: float = 4.5, *, kernel: bool = False):
    try:
        import torch
    except (ImportError, OSError) as exc:
        raise RuntimeError("CUDA PyTorch is not installed. Run setup-local-windows.ps1.") from exc
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable; verify the NVIDIA driver and CUDA PyTorch wheel.")
    free, total = torch.cuda.mem_get_info(0)
    if free < minimum * GIB:
        raise RuntimeError(f"Only {free/GIB:.1f} GiB VRAM free; need {minimum:g} GiB. Close other GPU apps.")
    if kernel and (torch.ones(16, device="cuda:0") * 2).sum().item() != 32:
        raise RuntimeError("CUDA kernel smoke test failed.")
    return torch, {"gpu": torch.cuda.get_device_name(0), "free_gib": round(free/GIB, 2), "total_gib": round(total/GIB, 2)}


def whisper_threads(logical: int | None) -> int:
    """About one thread per real core, between faster-whisper's own 4 and the 8 that were faster on an i7-12700."""
    return min(8, max(4, (logical or 0) // 2))


class WhisperSTT:
    def __init__(self, cfg: LocalConfig):
        self.cfg, self.model = cfg, None
        self._load_lock = threading.Lock()

    def warm(self) -> None:
        """Load the weights before the first recording needs them."""
        with self._load_lock:
            self._load()

    def _load(self) -> None:
        if self.model is not None:
            return
        path = self.cfg.path(self.cfg.whisper_path)
        if not (path / "model.bin").is_file():
            raise RuntimeError("Local Whisper weights missing. Run python -m antitype_local prefetch.")
        offline_environment()
        from faster_whisper import WhisperModel
        self.model = WhisperModel(str(path), device="cpu", compute_type="int8", local_files_only=True,
                                  cpu_threads=self.cfg.whisper_threads or whisper_threads(os.cpu_count()))

    def transcribe(self, wav: bytes) -> str:
        pcm, _ = read_wav(wav, self.cfg.max_recording_seconds)
        self.warm()
        import numpy as np
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        if float(np.sqrt(np.mean(audio ** 2))) < 0.003:
            raise ValueError("No audible speech detected.")
        # Antitype is English-only; skip Whisper's automatic language detection.
        segments, _ = self.model.transcribe(audio, language="en", task="transcribe", beam_size=1, vad_filter=True, condition_on_previous_text=False)
        words = " ".join(s.text.strip() for s in segments if s.text.strip()).strip()
        if not words:
            raise ValueError("No speech detected. Try again.")
        return words[:self.cfg.max_input_chars]


class SystemVoice:
    """Windows SAPI local TTS; text goes via UTF-8 file, not shell interpolation."""
    def __init__(self, cfg: LocalConfig):
        self.cfg = cfg

    def synthesize(self, text: str) -> bytes:
        if sys.platform != "win32":
            raise RuntimeError("Windows system voice is only available on Windows. Choose qwen or off.")
        script = Path(__file__).with_name("speak-windows.ps1").resolve()
        with tempfile.TemporaryDirectory(prefix="antitype-voice-") as tmp:
            folder = Path(tmp)
            src, dest = folder / "text.txt", folder / "speech.wav"
            src.write_text(text, encoding="utf-8")
            command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                       "-File", str(script), "-TextFile", str(src), "-OutputFile", str(dest)]
            result = subprocess.run(command, shell=False, capture_output=True, timeout=90, check=False)
            if result.returncode or not dest.is_file():
                raise RuntimeError("Windows local speech synthesis failed. Check installed speech voices.")
            if dest.stat().st_size > 12_000_000:
                raise RuntimeError("Synthesized audio exceeds its size limit.")
            audio = dest.read_bytes()
            read_wav(audio, 120, force_16k=False)
            return audio


class FliteVoice:
    """Optional CPU-only English synthesis using an installed FFmpeg/libflite."""
    def __init__(self, cfg: LocalConfig):
        self.cfg = cfg

    def synthesize(self, text: str) -> bytes:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("No speech text provided.")
        exe = shutil.which("ffmpeg")
        if not exe:
            raise RuntimeError("FFmpeg is missing. Choose system, qwen, or off.")
        with tempfile.TemporaryDirectory(prefix="antitype-flite-") as tmp:
            directory = Path(tmp)
            # A fixed relative filename in a private directory keeps arbitrary model
            # output out of FFmpeg's filter syntax and the process argument list.
            (directory / "speech.txt").write_text(text[:800], encoding="utf-8")
            output = directory / "speech.wav"
            command = [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                       "-i", "flite=textfile=speech.txt:voice=slt", "-t", "120", "-ar", "16000",
                       "-ac", "1", "-c:a", "pcm_s16le", "speech.wav"]
            try:
                result = subprocess.run(command, cwd=directory, shell=False, capture_output=True, timeout=30, check=False)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("Local FFmpeg speech synthesis timed out.") from exc
            if result.returncode or not output.is_file():
                raise RuntimeError("FFmpeg local speech synthesis failed. Ensure its build includes the flite filter.")
            if output.stat().st_size > 4_000_000:
                raise RuntimeError("Synthesized audio exceeds its size limit.")
            audio = output.read_bytes()
            read_wav(audio, 120)
            return audio


def find_voice_reference(cfg: LocalConfig) -> tuple[Path, Path] | None:
    """The recording and its transcript, always from the same place: the private
    folder first, because the project may be in a folder that syncs to the cloud."""
    from .face import private_folder
    private = private_folder(cfg)
    for recording, transcript in ((private / "voice_ref.wav", private / "voice_ref.txt"),
                                  (cfg.path(cfg.reference_audio), cfg.path(cfg.reference_transcript))):
        if recording.is_file() and transcript.is_file():
            return recording, transcript
    return None


# The browser saves both voice inputs in a single atomic private file. Manual
# pairs remain supported, but never mix an enrolled sample with a manual transcript.
ENROLLMENT_FILE = "voice-reference.json"


def enrollment_path(cfg: LocalConfig) -> Path:
    from .face import private_folder
    return private_folder(cfg) / ENROLLMENT_FILE


def has_voice_reference(cfg: LocalConfig) -> bool:
    return enrollment_path(cfg).is_file() or find_voice_reference(cfg) is not None


def load_voice_reference(cfg: LocalConfig) -> tuple[bytes, str]:
    enrolled = enrollment_path(cfg)
    if enrolled.is_file():
        try:
            with enrolled.open("rb") as file:
                body = json.loads(file.read(1_400_001))
            if set(body) != {"recording", "transcript"} or not isinstance(body["transcript"], str):
                raise ValueError
            wav = base64.b64decode(body["recording"], validate=True)
            text = body["transcript"]
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as exc:
            raise ValueError("Invalid saved voice sample. Record and save it again in Clone setup.") from exc
    else:
        reference = find_voice_reference(cfg)
        if reference is None:
            raise RuntimeError("Record an authorized voice in Clone setup, or save voice_ref.wav and voice_ref.txt in the private folder.")
        ref, transcript_path = reference
        if ref.stat().st_size > 4_000_000 or transcript_path.stat().st_size > 4000:
            raise ValueError("Reference audio or transcript exceeds its limit.")
        wav, text = ref.read_bytes(), transcript_path.read_text(encoding="utf-8")
    if len(wav) > 4_000_000 or not 0 < len(text.strip()) <= 4000:
        raise ValueError("Reference audio or transcript is missing or exceeds its limit.")
    return wav, text.strip()


class QwenVoice:
    """Voice cloning on the GPU. Stays loaded between turns unless release_after_turn is set."""

    def __init__(self, cfg: LocalConfig):
        self.cfg, self.model, self.prompt, self.torch = cfg, None, None, None
        self._lock = threading.Lock()

    def warm(self) -> None:
        """Load the voice before the first reply needs it."""
        with self._lock:
            self._load()

    def _load(self) -> None:
        if self.model is not None:
            return
        cfg = self.cfg
        checkpoint = cfg.path(cfg.qwen_path)
        if not (checkpoint / "config.json").is_file():
            raise RuntimeError("Local Qwen TTS weights missing. Run prefetch --qwen first.")
        wav, ref_text = load_voice_reference(cfg)
        pcm, rate = read_wav(wav, 30, force_16k=False)
        if len(pcm) / 2 / rate < 3:
            raise ValueError("Voice reference must be at least 3 seconds; 8–12 seconds recommended.")
        offline_environment()
        # Ollama unload is asynchronous on some builds. Give the driver a short grace period.
        for attempt in range(6):
            try:
                torch, _ = cuda_check(cfg.min_free_vram_gib)
                break
            except RuntimeError:
                if attempt == 5:
                    raise
                time.sleep(1)
        self.torch = torch
        import numpy as np
        from faster_qwen3_tts import FasterQwen3TTS
        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        model = FasterQwen3TTS.from_pretrained(str(checkpoint), device="cuda:0", dtype=dtype, attn_implementation="sdpa",
                                               local_files_only=True)
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        # A pause after the recording keeps its last sound out of the reply.
        audio = np.concatenate([audio, np.zeros(rate // 2, dtype=np.float32)])
        with torch.inference_mode():
            prompt = model.model.create_voice_clone_prompt(ref_audio=(audio, rate), ref_text=ref_text, x_vector_only_mode=False)
        model.warmup()
        self.model, self.prompt = model, prompt

    def synthesize(self, text: str) -> bytes:
        with self._lock:
            return self._synthesize(text)

    def _synthesize(self, text: str) -> bytes:
        import numpy as np
        try:
            self._load()
            chunks = []
            for part in split_text(text[:800], self.cfg.max_chunk_chars):
                with self.torch.inference_mode():
                    waves, rate = self.model.generate_voice_clone(text=part, language="English", voice_clone_prompt=self.prompt,
                                                                   max_new_tokens=self.cfg.max_new_tokens)
                if rate != 24000 or len(waves) != 1:
                    raise RuntimeError("Unexpected audio from Qwen TTS.")
                samples = np.asarray(waves[0], dtype=np.float32).reshape(-1)
                if not samples.size or not np.isfinite(samples).all() or samples.size > rate * 30:
                    raise RuntimeError("Qwen returned invalid or oversized speech audio.")
                chunks.append((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
            if not chunks:
                raise RuntimeError("No speech generated.")
            return pcm_wav(b"".join(chunks), 24000)
        finally:
            if self.cfg.release_after_turn:
                self.release()

    def release(self) -> None:
        self.model, self.prompt = None, None
        if self.torch is not None:
            import gc
            gc.collect()
            self.torch.cuda.empty_cache()
