"""Optional offline Kokoro 82M speech synthesis via sherpa-onnx on CPU.

Only the staged kokoro-multi-lang-v1_0 assets and English presets are
supported here. No package import, loading, or network access at startup;
the native model is created lazily on first use.
"""
from __future__ import annotations

from pathlib import Path
import threading
from types import MappingProxyType

from .audio import offline_environment, pcm_wav, read_wav, split_text
from .config import LocalConfig

# These IDs are for the *v1.0* bundle, not the v0.19 or v1.1 bundles.
# Source: https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/kokoro.html
KOKORO_SPEAKERS = MappingProxyType({
    "af_heart": 3,
    "af_bella": 2,
    "am_michael": 16,
    "am_onyx": 17,
    "bf_emma": 21,
})
KOKORO_SAMPLE_RATE = 24000
MAX_CHUNK_SECONDS = 30
MAX_AUDIO_SECONDS = 120
MAX_TEXT_CHARS = 800


def _settings(cfg: LocalConfig) -> tuple[int, str, str]:
    if not isinstance(cfg.kokoro_speaker, str) or cfg.kokoro_speaker not in KOKORO_SPEAKERS:
        raise ValueError("Choose a supported English Kokoro speaker: " + ", ".join(KOKORO_SPEAKERS))
    if type(cfg.kokoro_threads) is not int or not 1 <= cfg.kokoro_threads <= 8:
        raise ValueError("kokoro_threads must be an integer from 1 through 8.")
    if type(cfg.max_chunk_chars) is not int or not 32 <= cfg.max_chunk_chars <= 220:
        raise ValueError("max_chunk_chars must be an integer from 32 through 220.")
    if cfg.kokoro_speaker == "bf_emma":
        return KOKORO_SPEAKERS[cfg.kokoro_speaker], "en-gb-x-rp", "lexicon-gb-en.txt"
    return KOKORO_SPEAKERS[cfg.kokoro_speaker], "en-us", "lexicon-us-en.txt"


def _local_within(path: Path, root: Path) -> bool:
    # UNC paths can refer to network shares even without an explicit URI.
    return not str(path).startswith(("\\", "//")) and path.is_relative_to(root)


def check_kokoro_assets(cfg: LocalConfig) -> Path:
    """Check required staged files without importing the runtime or downloading.

    This is a completeness/locality check, not an integrity check. The release
    archive must be verified against its published digest during provisioning.
    """
    _, _, lexicon = _settings(cfg)
    root = cfg.root.resolve()
    # Reject URI and UNC paths before resolve (which can access a share).
    raw = cfg.kokoro_path
    if (not isinstance(raw, str) or not raw or "://" in raw or
            raw.startswith(("\\", "//"))):
        raise ValueError("Kokoro model path must be a local directory in the Antitype project.")
    directory = cfg.path(raw)
    if not _local_within(directory, root) or "," in str(directory):
        raise ValueError("Kokoro model path must be within the Antitype project and contain no commas.")
    required = [
        "model.onnx", "voices.bin", "tokens.txt", lexicon,
        "espeak-ng-data/phondata", "espeak-ng-data/phonindex",
        "espeak-ng-data/phontab", "espeak-ng-data/intonations", "espeak-ng-data/en_dict",
    ]
    missing = []
    for relative in required:
        path = directory / relative
        if (not _local_within(path.resolve(), directory) or not path.is_file() or
                path.stat().st_size == 0):
            missing.append(relative)
    if missing:
        raise RuntimeError(
            "Local Kokoro v1.0 assets missing, empty or outside the model directory: "
            + ", ".join(missing) + ". See KOKORO_LOCAL.md for explicit offline setup."
        )
    return directory


class KokoroVoice:
    """A lazy, persistent English CPU voice; no mic or reference audio needed."""

    def __init__(self, cfg: LocalConfig):
        self.cfg = cfg
        self.model = None
        self._lock = threading.Lock()

    def _load(self) -> None:
        if self.model is not None:
            return
        _, lang, lexicon = _settings(self.cfg)
        directory = check_kokoro_assets(self.cfg)
        offline_environment()
        try:
            import sherpa_onnx
        except (ImportError, OSError) as exc:
            raise RuntimeError(
                "Optional Kokoro runtime not installed. See KOKORO_LOCAL.md and "
                "install requirements-local-kokoro.txt explicitly."
            ) from exc

        try:
            config = sherpa_onnx.OfflineTtsConfig(
                model=sherpa_onnx.OfflineTtsModelConfig(
                    kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                        model=str(directory / "model.onnx"),
                        voices=str(directory / "voices.bin"),
                        tokens=str(directory / "tokens.txt"),
                        data_dir=str(directory / "espeak-ng-data"),
                        lexicon=str(directory / lexicon),
                        lang=lang,
                    ),
                    provider="cpu",
                    num_threads=self.cfg.kokoro_threads,
                    debug=False,
                ),
                max_num_sentences=1,
            )
            if not config.validate():
                raise RuntimeError("Kokoro configuration or staged checkpoint is invalid.")
            model = sherpa_onnx.OfflineTts(config)
            # v1.0 is documented as a 53-speaker bundle; the published ID table
            # also lists ID 53, so accept the documented 53/54 variants only.
            if model.sample_rate != KOKORO_SAMPLE_RATE or model.num_speakers not in (53, 54):
                raise RuntimeError("The Kokoro bundle is not the expected v1.0 model.")
        except (AttributeError, OSError, TypeError, ValueError, RuntimeError) as exc:
            raise RuntimeError(
                "Kokoro could not load the local v1.0 model on CPU. "
                "Verify the model bundle, optional runtime version and Windows dependencies."
            ) from exc
        self.model = model

    def warm(self) -> None:
        """Load the voice before the first reply needs it."""
        with self._lock:
            self._load()

    def synthesize(self, text: str) -> bytes:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("No speech text provided.")
        sid, _, _ = _settings(self.cfg)
        parts = list(split_text(text[:MAX_TEXT_CHARS], self.cfg.max_chunk_chars))
        if not parts:
            raise ValueError("No speech text provided.")
        import numpy as np

        with self._lock:
            self._load()
            pcm_chunks: list[bytes] = []
            frames = 0
            try:
                for part in parts:
                    audio = self.model.generate(part, sid=sid, speed=1.0)
                    if audio.sample_rate != KOKORO_SAMPLE_RATE:
                        raise RuntimeError("Unexpected sample rate returned by Kokoro.")
                    # Check length before copying potentially large native output.
                    if not 0 < len(audio.samples) <= KOKORO_SAMPLE_RATE * MAX_CHUNK_SECONDS:
                        raise RuntimeError("Kokoro returned empty or oversized speech audio.")
                    samples = np.asarray(audio.samples, dtype=np.float32)
                    if samples.ndim != 1 or not np.isfinite(samples).all():
                        raise RuntimeError("Kokoro returned invalid mono speech audio.")
                    frames += samples.size
                    if frames > KOKORO_SAMPLE_RATE * MAX_AUDIO_SECONDS:
                        raise RuntimeError("Synthesized speech exceeds its duration limit.")
                    pcm_chunks.append((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
                wav = pcm_wav(b"".join(pcm_chunks), KOKORO_SAMPLE_RATE)
                read_wav(wav, MAX_AUDIO_SECONDS, force_16k=False)
                return wav
            except Exception:
                # Don't retain a potentially invalid native instance after a generation failure.
                self.model = None
                raise

    def release(self) -> None:
        """Explicitly drop the engine; normal CPU turns keep it resident."""
        with self._lock:
            self.model = None
