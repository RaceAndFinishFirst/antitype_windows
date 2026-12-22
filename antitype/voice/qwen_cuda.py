"""Qwen3-TTS Base voice cloning with official PyTorch CUDA inference."""

from __future__ import annotations

from collections.abc import Iterator
import logging
from pathlib import Path
import re
import threading

from antitype.config import VoiceConfig
from antitype.cuda_runtime import check_cuda

logger = logging.getLogger(__name__)


def split_text(text: str, max_chars: int) -> Iterator[str]:
    """Bound each generation to keep GPU memory and interruption delays down."""
    if max_chars < 32:
        raise ValueError("max_chunk_chars must be at least 32.")
    for sentence in re.split(r"(?<=[.!?])\s+", " ".join(text.split())):
        while len(sentence) > max_chars:
            at = sentence.rfind(" ", 0, max_chars + 1)
            if at <= 0:
                at = max_chars
            yield sentence[:at].strip()
            sentence = sentence[at:].strip()
        if sentence:
            yield sentence


class CudaQwenVoiceSynthesizer:
    """Cache one clone prompt and produce PCM16 chunks from short utterances."""

    def __init__(
        self,
        *,
        model_id: str,
        ref_audio_path: Path,
        ref_text: str = "",
        clone_mode: str = "icl",
        streaming_interval: float = 0.32,
        sample_rate: int = 24000,
        max_tokens: int = 384,
        device: str = "cuda:0",
        min_free_vram_gib: float = 5.0,
        max_chunk_chars: int = 160,
    ) -> None:
        mode = clone_mode.strip().lower()
        if not ref_audio_path.is_file():
            raise FileNotFoundError(f"Reference audio not found: {ref_audio_path}")
        if mode not in ("icl", "x_vector"):
            raise ValueError("clone_mode must be icl or x_vector.")
        if mode == "icl" and not ref_text.strip():
            raise ValueError("ICL requires the exact reference transcript.")
        if sample_rate != 24000:
            raise ValueError("Qwen3-TTS Base outputs 24000 Hz.")
        if max_tokens < 1 or streaming_interval <= 0 or max_chunk_chars < 32:
            raise ValueError("Invalid voice generation limits.")
        self.model_id = model_id
        self.ref_audio_path = ref_audio_path
        self.ref_text = ref_text.strip()
        self.clone_mode = mode
        self.streaming_interval = streaming_interval
        self.sample_rate = sample_rate
        self.max_tokens = max_tokens
        self.device = device
        self.min_free_vram_gib = min_free_vram_gib
        self.max_chunk_chars = max_chunk_chars
        self._model = None
        self._prompt = None
        self._torch = None
        self._warmed_up = False

    @classmethod
    def from_config(cls, cfg: VoiceConfig, *, base_dir: Path | None = None):
        root = base_dir or Path.cwd()
        transcript = root / Path(cfg.ref_text_path).expanduser()
        return cls(
            model_id=cfg.model,
            ref_audio_path=root / Path(cfg.ref_audio).expanduser(),
            ref_text=transcript.read_text(encoding="utf-8") if transcript.is_file() else "",
            clone_mode=cfg.clone_mode,
            streaming_interval=cfg.streaming_interval,
            sample_rate=cfg.sample_rate,
            max_tokens=cfg.max_tokens,
            device=cfg.device,
            min_free_vram_gib=cfg.min_free_vram_gib,
            max_chunk_chars=cfg.max_chunk_chars,
        )

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        torch, summary = check_cuda(self.device, self.min_free_vram_gib)
        from qwen_tts import Qwen3TTSModel
        import soundfile as sf
        import numpy as np

        logger.info("Loading %s on %s", self.model_id, summary)
        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        model = Qwen3TTSModel.from_pretrained(
            self.model_id,
            device_map=self.device,
            dtype=dtype,
            attn_implementation="sdpa",
        )
        audio, rate = sf.read(str(self.ref_audio_path), dtype="float32", always_2d=True)
        audio = np.ascontiguousarray(audio.mean(axis=1), dtype=np.float32)
        with torch.inference_mode():
            prompt = model.create_voice_clone_prompt(
                ref_audio=(audio, rate),
                ref_text=self.ref_text if self.clone_mode == "icl" else None,
                x_vector_only_mode=self.clone_mode == "x_vector",
            )
        self._torch, self._model, self._prompt = torch, model, prompt

    def warmup(self) -> None:
        if not self._warmed_up:
            for _ in self.stream_pcm("Ready."):
                pass
            self._warmed_up = True

    def stream_pcm(self, text: str, *, cancel: threading.Event | None = None) -> Iterator[bytes]:
        if not text.strip() or (cancel is not None and cancel.is_set()):
            return
        import numpy as np

        self._ensure_loaded()
        assert self._model is not None and self._torch is not None
        chunk_samples = max(1, int(self.sample_rate * self.streaming_interval))
        for part in split_text(text, self.max_chunk_chars):
            if cancel is not None and cancel.is_set():
                return
            # Official Qwen API generates an entire bounded sentence; emit PCM
            # after completion. Cancellation cannot interrupt a running kernel.
            try:
                with self._torch.inference_mode():
                    wavs, rate = self._model.generate_voice_clone(
                        text=part,
                        language="Auto",
                        voice_clone_prompt=self._prompt,
                        max_new_tokens=self.max_tokens,
                    )
            except self._torch.cuda.OutOfMemoryError as exc:
                self._torch.cuda.empty_cache()
                raise RuntimeError("Qwen CUDA ran out of VRAM; close GPU apps or reduce generation limits.") from exc
            if cancel is not None and cancel.is_set():
                return
            if rate != self.sample_rate or not wavs:
                raise RuntimeError(f"Unexpected Qwen output sample rate or empty audio: {rate}")
            pcm = np.clip(np.asarray(wavs[0], dtype=np.float32), -1, 1)
            pcm = (pcm.reshape(-1) * 32767).astype("<i2")
            for start in range(0, pcm.size, chunk_samples):
                if cancel is not None and cancel.is_set():
                    return
                yield pcm[start:start + chunk_samples].tobytes()
