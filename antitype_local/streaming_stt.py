"""Optional local English incremental speech preview; final turns use Whisper.

The HTTP client sends bounded WAV snapshots. The caller validates WAV format
and serializes calls under the conversation inference lock; this adapter
independently bounds PCM, validates append-only continuity, and feeds only new
samples into one native streaming decoder per utterance. No network or GPU.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import time
from typing import Any

from .audio import SAMPLE_RATE, offline_environment

SHERPA_REPO = "csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26"
SHERPA_REVISION = "672fbf1b30579d6585301139bb363f42a0ad4a24"
SHERPA_FILES = {
    "encoder": "encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
    "decoder": "decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
    "joiner": "joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
    "tokens": "tokens.txt",
}
# SHA256 from publisher's file listings (not the Xet storage hashes).
SHERPA_SHA256 = {
    "encoder": "563fde436d16cf7607cf408cd6b30909819d03162652ef389c2450ced3f45ac1",
    "decoder": "98da299f471e38bb4e1a8df579b8cc9122d6039576a77e357b3c60f17dd83b02",
    "joiner": "d944208d660d67c8d72cd2acaeac971fa5ceb8c80e76c1968148846fedd6e297",
}
RECORDING_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_SEQUENCE = 1000
MIN_PCM_BYTES = SAMPLE_RATE * 2 // 5
SESSION_IDLE_SECONDS = 60
MAX_RETIRED_SESSIONS = 32


def check_sherpa_assets(model_dir: Path) -> dict[str, Path]:
    """Verify a pinned model's local files before passing them to native code.

    Exact publisher SHA256 values protect the ONNX files against interrupted or
    incorrect downloads. The publisher does not list a SHA256 for tokens.txt;
    validate its vocabulary shape and use the pinned upstream revision at setup.
    """
    folder = Path(model_dir).resolve()
    # UNC paths are network shares, not offline model storage. Ordinary local
    # filesystem paths are expected; staged assets must already be resident.
    if str(folder).startswith("\\\\"):
        raise RuntimeError("Sherpa model directory must be on a local disk, not a network share.")
    try:
        paths = {key: (folder / name).resolve() for key, name in SHERPA_FILES.items()}
        for key, path in paths.items():
            if not path.is_relative_to(folder) or str(path).startswith("\\\\"):
                raise RuntimeError(f"Local Sherpa asset escapes its model directory: {SHERPA_FILES[key]}.")
        for key, path in paths.items():
            if not path.is_file() or not path.stat().st_size:
                raise RuntimeError(f"Local Sherpa weights missing or empty: {path.name}. Run explicit optional model setup.")
            if key in SHERPA_SHA256:
                with path.open("rb") as source:
                    if hashlib.file_digest(source, "sha256").hexdigest() != SHERPA_SHA256[key]:
                        raise RuntimeError(f"Local Sherpa weights failed SHA256 verification: {path.name}. Restage the pinned model.")
        tokens = paths["tokens"]
        if tokens.stat().st_size > 32768:
            raise RuntimeError("Local Sherpa token vocabulary has an unexpected size.")
        rows = tokens.read_text(encoding="utf-8").splitlines()
        if len(rows) != 502 or any(len(row.rsplit(maxsplit=1)) != 2 for row in rows):
            raise RuntimeError("Local Sherpa token vocabulary is invalid; restage the pinned model.")
        entries = [row.rsplit(maxsplit=1) for row in rows]
        if (entries[0] != ["<blk>", "0"] or any(index != str(i) for i, (_, index) in enumerate(entries))
                or len({token for token, _ in entries}) != len(entries)):
            raise RuntimeError("Local Sherpa token vocabulary is invalid; restage the pinned model.")
    except (OSError, UnicodeError) as exc:
        raise RuntimeError("Local Sherpa assets could not be read; verify offline model files.") from exc
    return paths


def _validate_recording_id(recording_id: str) -> None:
    if not isinstance(recording_id, str) or not RECORDING_ID.fullmatch(recording_id):
        raise ValueError("recording_id must contain 1–64 ASCII letters, digits, underscores or hyphens.")


@dataclass
class _PreviewState:
    recording_id: str
    last_seen: float
    sequence: int = 0
    prefix_size: int = 0
    prefix_digest: bytes = b""
    stream: Any = None
    text: str = ""


class SherpaPreview:
    """A lazy English decoder, with one bounded, explicitly identified session.

    Only the previous PCM's length and digest, native stream state and last
    caption remain in memory. The digest verifies prefix continuity without
    keeping a second raw recording buffer in Python. Calling code must hold
    the conversation lock on both preview and reset (also during final turns).
    """

    def __init__(self, model_dir: Path, max_recording_seconds: int, max_input_chars: int,
                 *, num_threads: int = 2, clock=time.monotonic):
        if type(max_recording_seconds) is not int or not 3 <= max_recording_seconds <= 30:
            raise ValueError("Sherpa recording limit must be 3–30 seconds.")
        if type(max_input_chars) is not int or not 1 <= max_input_chars <= 4000:
            raise ValueError("Sherpa preview character limit must be 1–4000.")
        if type(num_threads) is not int or not 1 <= num_threads <= 8:
            raise ValueError("Sherpa CPU threads must be 1–8.")
        self.model_dir = Path(model_dir)
        self.max_pcm_bytes = max_recording_seconds * SAMPLE_RATE * 2
        self.max_decode_steps = max_recording_seconds * 100 + 1
        self.max_input_chars = max_input_chars
        self.num_threads = num_threads
        self._clock = clock
        self._state: _PreviewState | None = None
        self._retired = deque(maxlen=MAX_RETIRED_SESSIONS)
        self._recognizer = None
        self._np = None

    def _initialize(self) -> None:
        if self._recognizer is not None:
            return
        # Explicit local paths only. Do not call any download or model-name API.
        offline_environment()
        paths = check_sherpa_assets(self.model_dir)
        try:
            import numpy as np
            import sherpa_onnx
        except (ImportError, OSError) as exc:
            raise RuntimeError("Optional Sherpa preview dependency failed to load. Install requirements-local-sherpa.txt explicitly.") from exc
        try:
            recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
                **{key: str(path) for key, path in paths.items()}, num_threads=self.num_threads,
                sample_rate=SAMPLE_RATE, feature_dim=80, decoding_method="greedy_search",
                provider="cpu", enable_endpoint_detection=False,
            )
        except (RuntimeError, ValueError, OSError, TypeError, AttributeError) as exc:
            raise RuntimeError("Local Sherpa English model failed to load. Verify optional package and pinned model assets.") from exc
        self._np, self._recognizer = np, recognizer

    def _retire(self, recording_id: str) -> None:
        if recording_id in self._retired:
            self._retired.remove(recording_id)
        self._retired.append(recording_id)

    def reset(self, recording_id: str | None = None) -> None:
        """Release active state; a matching cancel cannot affect another recording.

        Remember recent retired IDs so late requests cannot recreate their
        stream. An unseen ID can be retired too (cancel before first preview).
        This is a bounded replay guard, not a permanent history of recording IDs.
        """
        if recording_id is not None:
            _validate_recording_id(recording_id)
            self._retire(recording_id)
        if self._state is not None and (recording_id is None or recording_id == self._state.recording_id):
            self._retire(self._state.recording_id)
            self._state.stream = None
            self._state = None

    def preview_pcm(self, pcm: bytes, *, recording_id: str, sequence: int) -> str:
        """Return the revisable full caption for this PCM snapshot (never a turn)."""
        _validate_recording_id(recording_id)
        if type(sequence) is not int or not 1 <= sequence <= MAX_SEQUENCE:
            raise ValueError("sequence must be an integer from 1 through 1000.")
        if (type(pcm) is not bytes or len(pcm) % 2 or
                not MIN_PCM_BYTES <= len(pcm) <= self.max_pcm_bytes):
            raise ValueError("Expected bounded 16 kHz mono PCM16 audio (at least 0.2 seconds).")

        now = self._clock()
        if self._state is not None and now - self._state.last_seen >= SESSION_IDLE_SECONDS:
            self.reset()
        if recording_id in self._retired:
            raise ValueError("This recording has ended. Start a new recording.")
        if self._state is None or self._state.recording_id != recording_id:
            self.reset()
            self._state = _PreviewState(recording_id, now)
        state = self._state

        # Reject stale or mutated snapshots before touching native state.
        if sequence <= state.sequence:
            raise ValueError("Preview sequence must advance for this recording.")
        if (len(pcm) < state.prefix_size or (state.prefix_size and
                hashlib.sha256(memoryview(pcm)[:state.prefix_size]).digest() != state.prefix_digest)):
            raise ValueError("Preview PCM must append to the previous snapshot; start a new recording if it changed.")

        # A valid new sequence with identical samples is idempotent. If the
        # session consists solely of initial digital silence, don't load weights.
        if len(pcm) > state.prefix_size:
            try:
                if state.stream is None and not any(pcm):
                    text = ""
                else:
                    if state.stream is None:
                        self._initialize()
                        state.stream = self._recognizer.create_stream()
                        # The first speech snapshot includes preceding silence;
                        # there is no native stream yet, so feed the entire PCM.
                        offset = 0
                    else:
                        offset = state.prefix_size
                    samples = self._np.frombuffer(pcm, dtype="<i2", offset=offset).astype(self._np.float32) / 32768
                    state.stream.accept_waveform(SAMPLE_RATE, samples)
                    # Native is_ready should drain a finite number of frames;
                    # guard against a broken recognizer that reports ready forever.
                    iterations = 0
                    while self._recognizer.is_ready(state.stream):
                        if iterations >= self.max_decode_steps:
                            raise RuntimeError("Sherpa decoder did not drain pending samples.")
                        self._recognizer.decode_stream(state.stream)
                        iterations += 1
                    text = self._recognizer.get_result(state.stream)
                    if not isinstance(text, str):
                        raise RuntimeError("Sherpa returned an invalid preview.")
                    text = text.strip()[:self.max_input_chars]
            except Exception:
                # Can't trust a partially advanced native stream after failure.
                # Keep the LLM and authoritative Whisper path independent.
                self.reset(recording_id)
                raise
            state.text = text
            state.prefix_size = len(pcm)
            state.prefix_digest = hashlib.sha256(pcm).digest()
        state.sequence = sequence
        state.last_seen = self._clock()
        return state.text
