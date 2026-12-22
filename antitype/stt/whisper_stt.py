"""Local mlx-whisper LiveKit Agents STT adapter running on the shared MLX GPU thread."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
import time
import uuid
import sys

from livekit import rtc
from livekit.agents import (
    APIConnectOptions,
    DEFAULT_API_CONNECT_OPTIONS,
    NOT_GIVEN,
    NotGivenOr,
    stt,
)
from livekit.agents.utils import AudioBuffer
if sys.platform != "win32":
    import mlx.core as mx
    import mlx_whisper
    from mlx_whisper.audio import N_FRAMES, N_SAMPLES, log_mel_spectrogram, pad_or_trim
    from mlx_whisper.decoding import DecodingOptions
    from mlx_whisper.transcribe import ModelHolder
import numpy as np

from antitype.config import SttConfig
from antitype.mlx_worker import get_mlx_executor

logger = logging.getLogger(__name__)

TARGET_SAMPLE_RATE = 16000
_NO_SPEECH_THRESHOLD = 0.6
_LOGPROB_THRESHOLD = -1.0
_MIN_AUDIO_RMS = 0.003
_PHANTOM_HALLUCINATIONS = frozenset(
    {
        "thank you",
        "thank you.",
        "thanks",
        "thanks.",
        "thanks for watching",
        "thanks for watching.",
        "you",
        "you.",
        "bye",
        "bye.",
    }
)


def _is_phantom_hallucination(
    text: str, *, no_speech_prob: float, avg_logprob: float
) -> bool:
    norm = text.strip().lower()
    if not norm:
        return True
    if no_speech_prob > _NO_SPEECH_THRESHOLD and avg_logprob < _LOGPROB_THRESHOLD:
        return True
    if norm in _PHANTOM_HALLUCINATIONS and (
        no_speech_prob > 0.20 or avg_logprob < -0.55
    ):
        return True
    return False


def _audio_buffer_to_16k_f32(buffer: AudioBuffer) -> np.ndarray:
    frame = rtc.combine_audio_frames(buffer)
    if frame.samples_per_channel == 0:
        return np.zeros(0, dtype=np.float32)
    if frame.sample_rate != TARGET_SAMPLE_RATE:
        resampler = rtc.AudioResampler(
            input_rate=frame.sample_rate,
            output_rate=TARGET_SAMPLE_RATE,
            num_channels=frame.num_channels,
        )
        frames = resampler.push(frame) + resampler.flush()
        if not frames:
            return np.zeros(0, dtype=np.float32)
        frame = rtc.combine_audio_frames(frames)
    pcm = np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0
    if frame.num_channels > 1:
        pcm = pcm.reshape(-1, frame.num_channels).mean(axis=1)
    return np.ascontiguousarray(pcm, dtype=np.float32)


class MlxWhisperSTT(stt.STT):
    """Offline LiveKit STT using local mlx-whisper on the shared single-thread MLX executor."""

    def __init__(
        self,
        *,
        model_id: str = "mlx-community/whisper-large-v3-turbo",
        language: str | None = "en",
        executor: ThreadPoolExecutor | None = None,
        device: str = "cpu",
        compute_type: str = "int8",
    ) -> None:
        super().__init__(
            capabilities=stt.STTCapabilities(
                streaming=False,
                interim_results=False,
                offline_recognize=True,
            )
        )
        self.model_id = model_id
        self.language = language
        self.device = device
        self.compute_type = compute_type
        self._windows_model = None
        self._executor = executor if executor is not None else get_mlx_executor()

    @classmethod
    def from_config(
        cls,
        cfg: SttConfig,
        *,
        language: str | None = "en",
        executor: ThreadPoolExecutor | None = None,
    ) -> MlxWhisperSTT:
        return cls(
            model_id=cfg.model, language=language, executor=executor,
            device=cfg.device, compute_type=cfg.compute_type,
        )

    def _transcribe_sync(
        self, audio_16k: np.ndarray, language: str | None
    ) -> tuple[str, str]:
        if sys.platform == "win32":
            from faster_whisper import WhisperModel

            if self._windows_model is None:
                self._windows_model = WhisperModel(
                    self.model_id, device=self.device, compute_type=self.compute_type,
                )
            segments, info = self._windows_model.transcribe(
                audio_16k, language=language, beam_size=1,
                condition_on_previous_text=False, temperature=0.0,
            )
            parts = [
                segment.text.strip() for segment in segments
                if not _is_phantom_hallucination(
                    segment.text,
                    no_speech_prob=segment.no_speech_prob,
                    avg_logprob=segment.avg_logprob,
                )
            ]
            return " ".join(parts), str(info.language or language or "en")
        # Fast path for <= 30s utterances (99%+ of VAD turns): run a single encoder pass
        # via model.decode() instead of mlx_whisper.transcribe(), which runs the full
        # Whisper encoder TWICE when language=None (once for detect_language, once for decode).
        if audio_16k.size <= N_SAMPLES:
            model = ModelHolder.get_model(self.model_id, mx.float16)
            padded = pad_or_trim(mx.array(audio_16k, dtype=mx.float32), N_SAMPLES)
            mel = log_mel_spectrogram(padded, n_mels=model.dims.n_mels)
            mel_segment = pad_or_trim(mel, N_FRAMES, axis=-2).astype(mx.float16)
            decode_lang = language or (None if model.is_multilingual else "en")
            result = model.decode(
                mel_segment,
                DecodingOptions(
                    language=decode_lang,
                    temperature=0.0,
                    without_timestamps=True,
                    fp16=True,
                ),
            )
            detected_lang = str(result.language or language or "en")
            text = str(result.text or "").strip()
            if _is_phantom_hallucination(
                text,
                no_speech_prob=float(result.no_speech_prob),
                avg_logprob=float(result.avg_logprob),
            ):
                logger.debug(
                    "Filtered Whisper hallucination %r (no_speech=%.2f, avg_logprob=%.2f)",
                    text,
                    result.no_speech_prob,
                    result.avg_logprob,
                )
                return "", detected_lang
            return text, detected_lang

        kwargs: dict[str, object] = {
            "path_or_hf_repo": self.model_id,
            "condition_on_previous_text": False,
            "temperature": 0.0,
            "fp16": True,
        }
        if language:
            kwargs["language"] = language
        result = mlx_whisper.transcribe(audio_16k, **kwargs)
        text = str(result.get("text", "")).strip()
        lang = str(result.get("language", language or "en"))
        return text, lang

    async def warmup(self) -> None:
        t0 = time.perf_counter()
        loop = asyncio.get_running_loop()
        silence = np.zeros(TARGET_SAMPLE_RATE // 2, dtype=np.float32)
        await loop.run_in_executor(
            self._executor, self._transcribe_sync, silence, self.language
        )
        logger.info(
            "Whisper (%s) warmup complete in %.2fs",
            self.model_id,
            time.perf_counter() - t0,
        )

    async def _recognize_impl(
        self,
        buffer: AudioBuffer,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> stt.SpeechEvent:
        audio_16k = _audio_buffer_to_16k_f32(buffer)
        request_id = uuid.uuid4().hex[:12]
        if audio_16k.size < TARGET_SAMPLE_RATE // 10 or float(np.sqrt(np.mean(audio_16k ** 2))) < _MIN_AUDIO_RMS:
            return stt.SpeechEvent(
                type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                request_id=request_id,
                alternatives=[stt.SpeechData(language="en", text="")],
            )

        lang_arg = self.language if language is NOT_GIVEN else (language or None)
        loop = asyncio.get_running_loop()
        text, detected_lang = await loop.run_in_executor(
            self._executor, self._transcribe_sync, audio_16k, lang_arg
        )
        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            request_id=request_id,
            alternatives=[stt.SpeechData(language=detected_lang, text=text)],
        )
