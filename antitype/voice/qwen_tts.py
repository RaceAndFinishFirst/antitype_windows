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
import sys

from livekit.agents import APIConnectOptions, DEFAULT_API_CONNECT_OPTIONS, tokenize, tts
if sys.platform != "win32":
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


def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    a_flat = a.reshape(-1).astype(np.float64)
    b_flat = b.reshape(-1).astype(np.float64)
    denom = float(np.linalg.norm(a_flat) * np.linalg.norm(b_flat))
    if denom <= 1e-12:
        return 0.0
    return float(np.dot(a_flat, b_flat) / denom)


class QwenVoiceSynthesizer:
    """Zero-shot local Qwen3-TTS-12Hz-Base synthesizer yielding unpaced 24 kHz mono PCM16."""

    def __init__(
        self,
        *,
        model_id: str,
        ref_audio_path: Path,
        ref_text: str = "",
        clone_mode: str = "icl",
        streaming_interval: float = 0.32,
        sample_rate: int = 24000,
        max_tokens: int = 1024,
        temperature: float = 0.6,
        top_p: float = 0.9,
        lang_code: str = "auto",
        max_trailing_silence_sec: float = 1.5,
        speaker_lock_threshold: float = 0.945,
        speaker_lock_prefill_sec: float = 0.65,
        speaker_lock_max_attempts: int = 3,
    ) -> None:
        if not ref_audio_path.is_file():
            raise FileNotFoundError(f"Reference audio not found: {ref_audio_path}")
        mode = clone_mode.strip().lower()
        if mode not in ("x_vector", "icl"):
            raise ValueError(f"Unsupported clone_mode {clone_mode!r}; expected 'x_vector' or 'icl'.")
        ref_text = ref_text.strip()
        if mode == "icl" and not ref_text:
            raise ValueError("ref_text must be a non-empty literal transcript when clone_mode='icl'.")

        self.model_id = model_id
        self.ref_audio_path = ref_audio_path
        self.ref_text = ref_text
        self.clone_mode = mode
        self.streaming_interval = streaming_interval
        self.sample_rate = sample_rate
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.top_p = top_p
        self.lang_code = lang_code
        self.max_trailing_silence_sec = max_trailing_silence_sec
        self.speaker_lock_threshold = speaker_lock_threshold
        self.speaker_lock_prefill_sec = speaker_lock_prefill_sec
        self.speaker_lock_max_attempts = max(1, speaker_lock_max_attempts)

        self._model = None
        self._ref_audio_mx: mx.array | None = None
        self._extract_speaker_emb_raw: Callable[..., mx.array] | None = None
        self._ref_speaker_emb: np.ndarray | None = None
        self._warmed_up = False

    @property
    def _effective_ref_text(self) -> str | None:
        # ICL preserves the user's exact accent/prosody (e.g. American English), while
        # x_vector omits ref_text to condition strictly on the ECAPA-TDNN speaker embedding.
        return self.ref_text if self.clone_mode == "icl" else None

    @classmethod
    def from_config(
        cls, cfg: VoiceConfig, *, base_dir: Path | None = None
    ) -> QwenVoiceSynthesizer:
        def _resolve(raw: str) -> Path:
            p = Path(raw).expanduser()
            return p if (p.is_absolute() or base_dir is None) else (base_dir / p)

        mode = cfg.clone_mode.strip().lower()
        ref_text_path = _resolve(cfg.ref_text_path)
        ref_text = ""
        if ref_text_path.is_file():
            ref_text = ref_text_path.read_text(encoding="utf-8").strip()
        elif mode == "icl":
            raise FileNotFoundError(
                f"Reference transcript file not found: {ref_text_path}"
            )
        return cls(
            model_id=cfg.model,
            ref_audio_path=_resolve(cfg.ref_audio),
            ref_text=ref_text,
            clone_mode=mode,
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
        # Keep reference audio untrimmed: chopping leading/trailing room tone clips soft
        # onsets/tails and shifts Mimi causal-conv framing, which triggers ICL speaker switches.
        self._ref_audio_mx = mx.array(np.ascontiguousarray(data, dtype=np.float32))
        self._install_speaker_embedding_cache()
        logger.info("Loaded %s in %.2fs", self.model_id, time.perf_counter() - t0)

    def _install_speaker_embedding_cache(self) -> None:
        """Cache extract_speaker_embedding for self._ref_audio_mx and store it for voice-lock checks."""
        model = self._model
        ref_mx = self._ref_audio_mx
        if model is None or ref_mx is None:
            return
        orig_fn = getattr(model, "extract_speaker_embedding", None)
        if not callable(orig_fn) or getattr(model, "speaker_encoder", None) is None:
            return
        self._extract_speaker_emb_raw = orig_fn
        cached: dict[int, mx.array] = {}

        def _cached_extract(audio: mx.array, sr: int = 24000) -> mx.array:
            if audio is ref_mx:
                emb = cached.get(sr)
                if emb is None:
                    emb = orig_fn(audio, sr=sr)
                    mx.eval(emb)
                    cached[sr] = emb
                    if sr == self.sample_rate:
                        self._ref_speaker_emb = np.asarray(emb, dtype=np.float32)
                return emb
            return orig_fn(audio, sr=sr)

        model.extract_speaker_embedding = _cached_extract
        # Eagerly prime reference speaker embedding for fast (~5ms) ICL drift verification.
        ref_emb = _cached_extract(ref_mx, sr=self.sample_rate)
        self._ref_speaker_emb = np.asarray(ref_emb, dtype=np.float32)

    def _prefill_speaker_similarity(self, audio: np.ndarray) -> float | None:
        if (
            self._ref_speaker_emb is None
            or self._extract_speaker_emb_raw is None
            or audio.size < int(self.sample_rate * 0.25)
        ):
            return None
        emb = self._extract_speaker_emb_raw(
            mx.array(np.ascontiguousarray(audio, dtype=np.float32)),
            sr=self.sample_rate,
        )
        mx.eval(emb)
        return _cosine_similarity(self._ref_speaker_emb, np.asarray(emb, dtype=np.float32))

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
            ref_text=self._effective_ref_text,
            lang_code=self.lang_code,
            stream=True,
            streaming_interval=self.streaming_interval,
            max_tokens=48,
            temperature=self.temperature,
            top_p=self.top_p,
            split_pattern="",
        ):
            mx.eval(result.audio)
        self._warmed_up = True
        logger.info(
            "Qwen3-TTS (%s) warmup complete in %.2fs",
            self.clone_mode,
            time.perf_counter() - t0,
        )

    def _iter_clean_chunks(
        self,
        stream: Iterator[object],
        *,
        cancel: threading.Event | None,
        state: dict[str, object],
    ) -> Iterator[np.ndarray]:
        started_speech = bool(state.get("started_speech", False))
        silent_samples = int(state.get("silent_samples", 0))
        max_silent_samples = int(self.sample_rate * self.max_trailing_silence_sec)

        for result in stream:
            if cancel is not None and cancel.is_set():
                state["early_stop"] = True
                break
            arr = np.asarray(getattr(result, "audio"), dtype=np.float32).reshape(-1)
            if arr.size == 0:
                continue
            if cancel is not None and cancel.is_set():
                state["early_stop"] = True
                break
            if not started_speech:
                arr, started_speech = _trim_leading_silence(arr, self.sample_rate)
                state["started_speech"] = started_speech
                if not started_speech or arr.size == 0:
                    continue
            else:
                if float(np.max(np.abs(arr))) < 0.005:
                    silent_samples += arr.size
                    state["silent_samples"] = silent_samples
                    if max_silent_samples > 0 and silent_samples >= max_silent_samples:
                        logger.warning(
                            "Qwen3-TTS trailing silence exceeded %.1fs; ending utterance cleanly.",
                            self.max_trailing_silence_sec,
                        )
                        state["early_stop"] = True
                        break
                else:
                    silent_samples = 0
                    state["silent_samples"] = 0
            if getattr(result, "is_final_chunk", False):
                arr = _trim_trailing_silence(arr, self.sample_rate)
                if arr.size == 0:
                    continue
            yield arr

    def stream_pcm(
        self, text: str, *, cancel: threading.Event | None = None
    ) -> Iterator[bytes]:
        self._ensure_loaded()
        assert self._model is not None and self._ref_audio_mx is not None
        text = " ".join(text.split())
        if not text:
            return

        use_speaker_guard = (
            self.clone_mode == "icl"
            and self._ref_speaker_emb is not None
            and self._extract_speaker_emb_raw is not None
            and self.speaker_lock_max_attempts > 1
            and self.speaker_lock_threshold > 0.0
        )

        if not use_speaker_guard:
            state: dict[str, object] = {}
            try:
                # Never pass `voice`/speaker to Qwen3-TTS Base checkpoints.
                stream = self._model.generate(
                    text=text,
                    ref_audio=self._ref_audio_mx,
                    ref_text=self._effective_ref_text,
                    lang_code=self.lang_code,
                    stream=True,
                    streaming_interval=self.streaming_interval,
                    max_tokens=self.max_tokens,
                    temperature=self.temperature,
                    top_p=self.top_p,
                    split_pattern="",
                )
                for arr in self._iter_clean_chunks(stream, cancel=cancel, state=state):
                    yield _to_pcm16(arr)
            finally:
                if state.get("early_stop"):
                    self._reset_decoder()
            return

        # ICL speaker-identity guard: verify the first ~0.65s of speech against the cached
        # reference speaker embedding (~5ms on GPU) BEFORE yielding any audio to LiveKit/Anam.
        prefill_target = int(self.sample_rate * self.speaker_lock_prefill_sec)
        max_attempts = self.speaker_lock_max_attempts
        best_short_fallback: tuple[float, list[np.ndarray]] | None = None

        for attempt in range(max_attempts):
            if cancel is not None and cancel.is_set():
                return
            attempt_temp = min(0.95, self.temperature + attempt * 0.12)
            attempt_top_p = min(0.98, self.top_p + attempt * 0.04)
            state = {}
            stream = self._model.generate(
                text=text,
                ref_audio=self._ref_audio_mx,
                ref_text=self._effective_ref_text,
                lang_code=self.lang_code,
                stream=True,
                streaming_interval=self.streaming_interval,
                max_tokens=self.max_tokens,
                temperature=attempt_temp,
                top_p=attempt_top_p,
                split_pattern="",
            )
            chunk_iter = self._iter_clean_chunks(stream, cancel=cancel, state=state)
            buffered: list[np.ndarray] = []
            buffered_samples = 0
            finished_in_prefill = True

            try:
                for arr in chunk_iter:
                    buffered.append(arr)
                    buffered_samples += arr.size
                    if buffered_samples >= prefill_target:
                        finished_in_prefill = False
                        break

                if cancel is not None and cancel.is_set():
                    state["early_stop"] = True
                    return
                if not buffered:
                    continue

                prefill_audio = (
                    buffered[0] if len(buffered) == 1 else np.concatenate(buffered)
                )
                sim = self._prefill_speaker_similarity(prefill_audio)
                is_last = attempt == max_attempts - 1

                if sim is not None and sim < self.speaker_lock_threshold and not is_last:
                    logger.info(
                        "Qwen3-TTS ICL prefill voice drift detected (sim=%.3f < %.2f); retrying (%d/%d).",
                        sim,
                        self.speaker_lock_threshold,
                        attempt + 1,
                        max_attempts,
                    )
                    if finished_in_prefill and (
                        best_short_fallback is None or sim > best_short_fallback[0]
                    ):
                        best_short_fallback = (sim, buffered)
                    if not finished_in_prefill:
                        state["early_stop"] = True
                    continue

                if (
                    is_last
                    and sim is not None
                    and sim < self.speaker_lock_threshold
                    and best_short_fallback is not None
                    and best_short_fallback[0] > sim
                ):
                    if not finished_in_prefill:
                        state["early_stop"] = True
                    for arr in best_short_fallback[1]:
                        yield _to_pcm16(arr)
                    return

                for arr in buffered:
                    yield _to_pcm16(arr)
                if not finished_in_prefill:
                    for arr in chunk_iter:
                        yield _to_pcm16(arr)
                return
            finally:
                if state.get("early_stop"):
                    self._reset_decoder()


if sys.platform == "win32":
    from antitype.voice.qwen_cuda import CudaQwenVoiceSynthesizer as QwenVoiceSynthesizer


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
