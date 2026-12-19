"""Local Qwen3-TTS MLX synthesizer and LiveKit tts.TTS streaming adapter."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
import threading
import time
import uuid

from livekit.agents import APIConnectOptions, DEFAULT_API_CONNECT_OPTIONS, tokenize, tts
import mlx.core as mx
from mlx_audio.tts.utils import load_model
import numpy as np
import soundfile as sf

from antitype.config import VoiceConfig
from antitype.mlx_worker import get_mlx_executor

logger = logging.getLogger(__name__)


def _trim_leading_silence(
    arr: np.ndarray,
    sample_rate: int,
    *,
    threshold: float = 0.004,
    lead_ms: float = 10.0,
) -> tuple[np.ndarray, bool]:
    above = np.flatnonzero(np.abs(arr) >= threshold)
    if above.size == 0:
        return arr[:0], False
    start = max(0, int(above[0]) - int(sample_rate * lead_ms / 1000.0))
    return arr[start:], True


def _trim_trailing_silence(
    arr: np.ndarray,
    sample_rate: int,
    *,
    threshold: float = 0.005,
    tail_ms: float = 15.0,
    fade_ms: float = 8.0,
) -> np.ndarray:
    above = np.flatnonzero(np.abs(arr) >= threshold)
    if above.size == 0:
        return arr[:0]
    end = min(arr.size, int(above[-1]) + 1 + int(sample_rate * tail_ms / 1000.0))
    trimmed = arr[:end].copy()
    fade_n = min(trimmed.size, int(sample_rate * fade_ms / 1000.0))
    if fade_n > 1:
        trimmed[-fade_n:] *= np.linspace(1.0, 0.0, fade_n, dtype=np.float32)
    return trimmed


def _to_pcm16(arr: np.ndarray) -> bytes:
    return (np.clip(arr, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def _trim_ref_silence(
    arr: np.ndarray,
    sample_rate: int,
    *,
    threshold: float = 0.008,
    margin_ms: float = 80.0,
) -> np.ndarray:
    """Trim excessive leading/trailing silence from reference audio so ICL & decoder primer stay dense."""
    above = np.flatnonzero(np.abs(arr) >= threshold)
    if above.size == 0:
        return arr
    margin = int(sample_rate * margin_ms / 1000.0)
    start = max(0, int(above[0]) - margin)
    end = min(arr.size, int(above[-1]) + 1 + margin)
    return arr[start:end]


class QwenVoiceSynthesizer:
    """Zero-shot local Qwen3-TTS-12Hz-Base synthesizer yielding unpaced 24 kHz mono PCM16."""

    def __init__(
        self,
        *,
        model_id: str,
        ref_audio_path: Path,
        ref_text: str,
        streaming_interval: float = 0.32,
        sample_rate: int = 24000,
        max_tokens: int = 1024,
        temperature: float = 0.5,
        top_p: float = 0.85,
        lang_code: str = "english",
    ) -> None:
        if not ref_audio_path.is_file():
            raise FileNotFoundError(f"Reference audio not found: {ref_audio_path}")
        ref_text = ref_text.strip()
        if not ref_text:
            raise ValueError("ref_text must be a non-empty literal transcript.")

        self.model_id = model_id
        self.ref_audio_path = ref_audio_path
        self.ref_text = ref_text
        self.streaming_interval = streaming_interval
        self.sample_rate = sample_rate
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.top_p = top_p
        self.lang_code = lang_code

        self._model = None
        self._ref_audio_mx: mx.array | None = None
        self._warmed_up = False

    @classmethod
    def from_config(
        cls, cfg: VoiceConfig, *, base_dir: Path | None = None
    ) -> QwenVoiceSynthesizer:
        def _resolve(raw: str) -> Path:
            p = Path(raw).expanduser()
            return p if (p.is_absolute() or base_dir is None) else (base_dir / p)

        ref_text_path = _resolve(cfg.ref_text_path)
        if not ref_text_path.is_file():
            raise FileNotFoundError(
                f"Reference transcript file not found: {ref_text_path}"
            )
        return cls(
            model_id=cfg.model,
            ref_audio_path=_resolve(cfg.ref_audio),
            ref_text=ref_text_path.read_text(encoding="utf-8").strip(),
            streaming_interval=cfg.streaming_interval,
            sample_rate=cfg.sample_rate,
            max_tokens=cfg.max_tokens,
        )

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        t0 = time.perf_counter()
        self._model = load_model(self.model_id)
        data, sr = sf.read(str(self.ref_audio_path), dtype="float32", always_2d=False)
        if data.ndim > 1:
            data = data.mean(axis=1)
        if sr != self.sample_rate:
            logger.warning(
                "Reference audio sample rate is %d Hz (expected %d Hz)",
                sr,
                self.sample_rate,
            )
        data = _trim_ref_silence(data, sr)
        self._ref_audio_mx = mx.array(np.ascontiguousarray(data, dtype=np.float32))
        self._install_speaker_embedding_cache()
        logger.info("Loaded %s in %.2fs", self.model_id, time.perf_counter() - t0)

    def _install_speaker_embedding_cache(self) -> None:
        """Cache extract_speaker_embedding for self._ref_audio_mx so it isn't recomputed every turn."""
        model = self._model
        ref_mx = self._ref_audio_mx
        if model is None or ref_mx is None:
            return
        orig_fn = getattr(model, "extract_speaker_embedding", None)
        if not callable(orig_fn) or getattr(model, "speaker_encoder", None) is None:
            return
        cached: dict[int, mx.array] = {}

        def _cached_extract(audio: mx.array, sr: int = 24000) -> mx.array:
            if audio is ref_mx:
                emb = cached.get(sr)
                if emb is None:
                    emb = orig_fn(audio, sr=sr)
                    mx.eval(emb)
                    cached[sr] = emb
                return emb
            return orig_fn(audio, sr=sr)

        model.extract_speaker_embedding = _cached_extract

    def _reset_decoder(self) -> None:
        tokenizer = getattr(self._model, "speech_tokenizer", None)
        decoder = getattr(tokenizer, "decoder", None)
        reset_fn = getattr(decoder, "reset_streaming_state", None)
        if callable(reset_fn):
            reset_fn()

    def warmup(self) -> None:
        self._ensure_loaded()
        if self._warmed_up:
            return
        t0 = time.perf_counter()
        assert self._model is not None and self._ref_audio_mx is not None
        # Never pass `voice`/speaker to Qwen3-TTS Base checkpoints.
        for result in self._model.generate(
            text="Ready.",
            ref_audio=self._ref_audio_mx,
            ref_text=self.ref_text,
            stream=True,
            streaming_interval=self.streaming_interval,
            max_tokens=48,
        ):
            mx.eval(result.audio)
        self._warmed_up = True
        logger.info("Qwen3-TTS warmup complete in %.2fs", time.perf_counter() - t0)

    def stream_pcm(
        self, text: str, *, cancel: threading.Event | None = None
    ) -> Iterator[bytes]:
        self._ensure_loaded()
        assert self._model is not None and self._ref_audio_mx is not None
        text = text.strip()
        if not text:
            return

        cancelled = False
        started_speech = False
        try:
            # Never pass `voice`/speaker to Qwen3-TTS Base checkpoints.
            stream = self._model.generate(
                text=text,
                ref_audio=self._ref_audio_mx,
                ref_text=self.ref_text,
                lang_code=self.lang_code,
                stream=True,
                streaming_interval=self.streaming_interval,
                max_tokens=self.max_tokens,
                temperature=self.temperature,
                top_p=self.top_p,
            )
            for result in stream:
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    break
                arr = np.asarray(result.audio, dtype=np.float32).reshape(-1)
                if arr.size == 0:
                    continue
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    break
                if not started_speech:
                    arr, started_speech = _trim_leading_silence(arr, self.sample_rate)
                    if not started_speech or arr.size == 0:
                        continue
                if getattr(result, "is_final_chunk", False):
                    arr = _trim_trailing_silence(arr, self.sample_rate)
                    if arr.size == 0:
                        continue
                yield _to_pcm16(arr)
        finally:
            if cancelled:
                self._reset_decoder()


class QwenLiveKitTTS(tts.TTS):
    """LiveKit Agents tts.TTS adapter running Qwen3-TTS on a dedicated single-thread MLX worker."""

    def __init__(
        self,
        synthesizer: QwenVoiceSynthesizer,
        *,
        executor: ThreadPoolExecutor | None = None,
        on_cancel: Callable[[float], None] | None = None,
    ) -> None:
        super().__init__(
            capabilities=tts.TTSCapabilities(streaming=False),
            sample_rate=synthesizer.sample_rate,
            num_channels=1,
        )
        self._synthesizer = synthesizer
        self._owns_executor = executor is not None
        self._executor = executor if executor is not None else get_mlx_executor()
        self._on_cancel = on_cancel

    @classmethod
    def from_config(
        cls,
        cfg: VoiceConfig,
        *,
        base_dir: Path | None = None,
        executor: ThreadPoolExecutor | None = None,
        on_cancel: Callable[[float], None] | None = None,
    ) -> QwenLiveKitTTS:
        return cls(
            QwenVoiceSynthesizer.from_config(cfg, base_dir=base_dir),
            executor=executor,
            on_cancel=on_cancel,
        )

    async def warmup(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._executor, self._synthesizer.warmup)

    def synthesize(
        self,
        text: str,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> tts.ChunkedStream:
        return _QwenChunkedStream(
            tts_engine=self,
            input_text=text,
            conn_options=conn_options,
        )

    async def aclose(self) -> None:
        if self._owns_executor:
            self._executor.shutdown(wait=False, cancel_futures=True)


class _QwenChunkedStream(tts.ChunkedStream):
    def __init__(
        self,
        *,
        tts_engine: QwenLiveKitTTS,
        input_text: str,
        conn_options: APIConnectOptions,
    ) -> None:
        super().__init__(tts=tts_engine, input_text=input_text, conn_options=conn_options)
        self._engine = tts_engine

    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        request_id = uuid.uuid4().hex[:12]
        # Buffer >= 520 ms (24 kHz mono PCM16 = 24960 bytes) before initializing AudioEmitter
        # so Anam's 480 ms prefill buffer fills in one burst with zero initial lip-sync skew.
        prefill_target_bytes = int(self._engine.sample_rate * 2 * 0.52)
        prefill = bytearray()
        initialized = False

        def _ensure_initialized() -> None:
            nonlocal initialized
            if not initialized:
                output_emitter.initialize(
                    request_id=request_id,
                    sample_rate=self._engine.sample_rate,
                    num_channels=self._engine.num_channels,
                    mime_type="audio/pcm",
                )
                initialized = True

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue()
        cancel_event = threading.Event()

        def _produce() -> None:
            try:
                for pcm_chunk in self._engine._synthesizer.stream_pcm(
                    self._input_text, cancel=cancel_event
                ):
                    if cancel_event.is_set():
                        break
                    loop.call_soon_threadsafe(queue.put_nowait, pcm_chunk)
            except BaseException as exc:
                loop.call_soon_threadsafe(queue.put_nowait, exc)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        future = self._engine._executor.submit(_produce)

        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                if isinstance(item, BaseException):
                    raise item
                if not initialized:
                    prefill.extend(item)
                    if len(prefill) >= prefill_target_bytes:
                        _ensure_initialized()
                        output_emitter.push(bytes(prefill))
                        prefill.clear()
                else:
                    output_emitter.push(item)

            if not initialized:
                _ensure_initialized()
                if prefill:
                    output_emitter.push(bytes(prefill))
                    prefill.clear()
            output_emitter.flush()
        except asyncio.CancelledError:
            cancel_event.set()
            if self._engine._on_cancel is not None:
                self._engine._on_cancel(time.perf_counter())
            raise
        finally:
            cancel_event.set()
            if not future.done():
                future.cancel()


def wrap_livekit_tts(
    qwen_tts: QwenLiveKitTTS, *, min_sentence_len: int = 120
) -> tts.StreamAdapter:
    """Wrap QwenLiveKitTTS so short 1-2 sentence replies synthesize in one consistent voice call."""
    return tts.StreamAdapter(
        tts=qwen_tts,
        sentence_tokenizer=tokenize.basic.SentenceTokenizer(
            min_sentence_len=min_sentence_len
        ),
    )
