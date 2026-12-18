"""Local mlx-whisper LiveKit Agents STT adapter running on the shared MLX GPU thread."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
import math
import time
import uuid

from livekit import rtc
from livekit.agents import (
    APIConnectOptions,
    DEFAULT_API_CONNECT_OPTIONS,
    NOT_GIVEN,
    NotGivenOr,
    stt,
)
from livekit.agents.utils import AudioBuffer
import mlx_whisper
import numpy as np
from scipy.signal import resample_poly

from antitype.config import SttConfig
from antitype.mlx_worker import get_mlx_executor

logger = logging.getLogger(__name__)

TARGET_SAMPLE_RATE = 16000


def _audio_buffer_to_16k_f32(buffer: AudioBuffer) -> np.ndarray:
    frame = rtc.combine_audio_frames(buffer)
    pcm = np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0
    if frame.num_channels > 1:
        pcm = pcm.reshape(-1, frame.num_channels).mean(axis=1)
    if frame.sample_rate != TARGET_SAMPLE_RATE and pcm.size > 0:
        g = math.gcd(TARGET_SAMPLE_RATE, frame.sample_rate)
        pcm = resample_poly(
            pcm, TARGET_SAMPLE_RATE // g, frame.sample_rate // g
        ).astype(np.float32)
    return np.ascontiguousarray(pcm, dtype=np.float32)


class MlxWhisperSTT(stt.STT):
    """Offline LiveKit STT using local mlx-whisper on the shared single-thread MLX executor."""

    def __init__(
        self,
        *,
        model_id: str = "mlx-community/whisper-large-v3-turbo",
        language: str | None = None,
        executor: ThreadPoolExecutor | None = None,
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
        self._executor = executor if executor is not None else get_mlx_executor()

    @classmethod
    def from_config(
        cls,
        cfg: SttConfig,
        *,
        language: str | None = None,
        executor: ThreadPoolExecutor | None = None,
    ) -> MlxWhisperSTT:
        return cls(model_id=cfg.model, language=language, executor=executor)

    def _transcribe_sync(
        self, audio_16k: np.ndarray, language: str | None
    ) -> tuple[str, str]:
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
            "mlx-whisper (%s) warmup complete in %.2fs",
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
        if audio_16k.size < TARGET_SAMPLE_RATE // 10:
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
