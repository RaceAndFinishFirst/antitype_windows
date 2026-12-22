"""Serialized, bounded conversation pipeline. Audio stays in RAM; only Personal saves text."""
from __future__ import annotations

from collections import deque
import logging
from queue import Queue
import re
import threading
import time
from .config import LocalConfig
from .audio import WhisperSTT, QwenVoice, SystemVoice, FliteVoice, offline_environment, read_wav
from .brain import Cancellation, OllamaBrain
from .kokoro import KokoroVoice
from .personal import Personal, style_prompt, style_text
from .segments import NORMAL, SHARED_GPU, SpeechSegmenter, speakable
from .stage import StageRelay

LOG = logging.getLogger(__name__)
PARTIAL_MIN_INTERVAL_SECONDS = 0.5
PRELOAD_WAIT_SECONDS = 145
# An interrupted turn still finishes the sentence it is synthesizing.
INTERRUPTED_WAIT_SECONDS = 20
_NO_SPEECH_ERRORS = {"No audible speech detected.", "No speech detected. Try again."}


def _valid_recording_id(recording_id) -> bool:
    return isinstance(recording_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", recording_id) is not None


class _StreamedTurn:
    """One streaming turn: what was asked, what was written, and how it was cut short."""

    def __init__(self, turn_id: str):
        self.id = turn_id
        self.cancel = Cancellation()
        self.question = None
        self.written = ""
        self.pieces: list[str] = []  # raw text of each spoken piece, by index
        self.heard: int | None = None  # pieces the user heard; None means the text was read, not heard
        self.discard = False
        self.answer_message: dict | None = None
        self.question_message: dict | None = None
        self.saved: tuple[int, ...] | None = None  # ids in saved memory, once stored

    def remembered_answer(self) -> str:
        """The part of the answer that belongs in history."""
        text = self.written if self.heard is None else " ".join(self.pieces[:self.heard])
        return text.strip()


class BusyError(RuntimeError):
    pass


class Conversation:
    def __init__(self, cfg: LocalConfig, *, brain=None, stt=None, voice=None, preview_stt=None, personal: Personal | None = None):
        self.cfg = cfg.validated()
        offline_environment()
        self.brain = brain if brain is not None else OllamaBrain(cfg)
        self.stt = stt if stt is not None else WhisperSTT(cfg)
        self.voice = voice if voice is not None else ({"qwen": QwenVoice, "system": SystemVoice, "flite": FliteVoice, "kokoro": KokoroVoice}[cfg.voice_provider](cfg) if cfg.voice_provider != "off" else None)
        self.preview_stt = None
        if cfg.preview_provider == "sherpa":
            if preview_stt is None:
                from .streaming_stt import SherpaPreview
                preview_stt = SherpaPreview(cfg.path(cfg.sherpa_path), cfg.max_recording_seconds,
                                             cfg.max_input_chars, num_threads=cfg.sherpa_threads)
            self.preview_stt = preview_stt
        self.personal = personal
        self.history: list[dict[str, str]] = []
        self.lock = threading.Lock()
        self.stage = StageRelay()  # shared by every server that plays this conversation
        self._progress_lock = threading.Lock()
        self._phase = "idle"
        self._turn_started = None
        self._partial_not_before = 0.0
        # Guards history and the streamed-turn records below, never held during inference.
        self._history_lock = threading.Lock()
        self._active: _StreamedTurn | None = None
        self._finished: _StreamedTurn | None = None
        self._cancelled_early: deque[tuple[str, int | None, bool]] = deque(maxlen=8)
        self._memory_lock = threading.Lock()  # Serializes saving a turn with a late interruption of it.
        self._preload_lock = threading.Lock()
        self._preload_finished = threading.Event()
        self._preload_finished.set()
        self._preload_started = None
        self._preload_info = {"state":"disabled", "elapsed_ms":0, "load_ms":None}

    def _set_phase(self, phase: str) -> None:
        with self._progress_lock:
            if phase == "idle":
                self._turn_started = None
            elif self._turn_started is None:
                self._turn_started = time.perf_counter()
            self._phase = phase

    def progress(self) -> dict:
        """Small thread-safe status only; never waits for the inference lock."""
        with self._progress_lock:
            elapsed = 0 if self._turn_started is None else round((time.perf_counter() - self._turn_started)*1000)
            return {"phase":self._phase, "elapsed_ms":elapsed}

    def preload_status(self) -> dict:
        """Startup operation result, not a claim of current model residency."""
        with self._preload_lock:
            info = dict(self._preload_info)
            if info["state"] == "loading" and self._preload_started is not None:
                info["elapsed_ms"] = round((time.perf_counter() - self._preload_started)*1000)
            return info

    def start_preload(self) -> bool:
        """Opt-in, once per launch, before serving requests on dedicated Ollama.

        CPU transcription can still run while Ollama loads weights. The final
        brain call waits on _preload_finished under the normal inference lock;
        no second LLM request can run concurrently with this preload.
        """
        if not self.cfg.preload_brain or not self.lock.acquire(blocking=False):
            return False
        try:
            with self._preload_lock:
                if self._preload_info["state"] != "disabled":
                    return False
                if self.cfg.voice_needs_whole_gpu or self.cfg.keep_alive == 0:
                    self._preload_info.update(state="skipped", reason=("Voice cloning is set to use the GPU alone (release_after_turn)." if self.cfg.voice_needs_whole_gpu else "Model retention is disabled."))
                    return False
                self._preload_started = time.perf_counter()
                self._preload_info.update(state="loading")
                self._preload_finished.clear()
                try:
                    threading.Thread(target=self._run_preload, name="antitype-brain-preload", daemon=True).start()
                except RuntimeError:
                    self._preload_info.update(state="failed", reason="Could not start the local preload worker.")
                    self._preload_finished.set()
                    return False
                try:
                    threading.Thread(target=self._warm_speech, name="antitype-speech-preload", daemon=True).start()
                except RuntimeError:
                    pass  # Speech models still load on first use.
                return True
        finally:
            self.lock.release()

    def _warm_speech(self) -> None:
        """Load the speech models too, so the first spoken turn is not a cold one."""
        for provider in (self.stt, self.voice):
            warm = getattr(provider, "warm", None)
            if warm is None:
                continue
            try:
                warm()
            except Exception as exc:
                # The first turn tries again and reports the problem properly.
                LOG.warning("Speech model warm-up failed: %s", type(exc).__name__)

    def _run_preload(self) -> None:
        state, load_ms, reason = "failed", None, None
        try:
            load_ms = self.brain.preload()
            state = "ready"
        except (ValueError, RuntimeError, ImportError, OSError) as exc:
            reason = str(exc) or "Local model preload failed."
        except Exception as exc:
            # No prompts are sent by preload. Report failure without claiming
            # the model is resident; the first turn can still try.
            reason = "Local model preload failed."
            LOG.warning("Unexpected preload error: %s", type(exc).__name__)
        finally:
            with self._preload_lock:
                self._preload_info.update(state=state, load_ms=load_ms,
                    elapsed_ms=round((time.perf_counter() - self._preload_started)*1000))
                if reason:
                    self._preload_info["reason"] = reason
                self._preload_finished.set()

    def preview(self, audio: bytes, *, recording_id: str | None = None, sequence: int | None = None) -> str:
        """Transcribe a bounded recording snapshot, without creating a conversation turn.

        Whisper is reused under the same inference lock as final turns. A preview
        is a complete, revisable hypothesis, not text to append to history.
        """
        if not isinstance(audio, bytes):
            raise ValueError("recording must be PCM16 WAV bytes.")
        if (self.preview_stt is not None or recording_id is not None or sequence is not None) and (
                not _valid_recording_id(recording_id) or type(sequence) is not int or not 1 <= sequence <= 1000):
            raise ValueError("Preview requires a valid recording_id and integer sequence (1-1000).")
        if not self.lock.acquire(blocking=False):
            raise BusyError("Local inference is already running. Wait for it to finish.")
        try:
            # Validate even if a substitute speech recognizer has been injected.
            try:
                pcm, _ = read_wav(audio, self.cfg.max_recording_seconds)
            except RuntimeError as exc:
                # wave's chunk parser raises RuntimeError for an invalid seek
                # beyond the containing RIFF chunk. That's malformed input,
                # not a failure of speech inference.
                raise ValueError("Invalid WAV audio.") from exc
            now = time.monotonic()
            if now < self._partial_not_before:
                raise BusyError("Wait briefly before requesting another transcription preview.")
            self._partial_not_before = now + PARTIAL_MIN_INTERVAL_SECONDS
            if self.preview_stt is None and not any(pcm):
                # Exact digital silence needs neither model loading nor inference.
                return ""
            self._set_phase("transcribing")
            try:
                if self.preview_stt is not None:
                    # Feed even silent snapshots: the streaming provider tracks
                    # append-only samples and must not skip a recording lifecycle.
                    text = self.preview_stt.preview_pcm(pcm, recording_id=recording_id, sequence=sequence)
                else:
                    text = self.stt.transcribe(audio)
            except ValueError as exc:
                # Whisper uses these for valid WAVs with no recognized speech.
                # Malformed recordings and other validation errors remain errors.
                if str(exc) in _NO_SPEECH_ERRORS:
                    return ""
                raise
            if not isinstance(text, str):
                raise RuntimeError("Local transcription returned an invalid preview.")
            return text.strip()[:self.cfg.max_input_chars]
        finally:
            self._set_phase("idle")
            self.lock.release()

    def reset_preview(self, recording_id: str) -> None:
        """Best-effort cancellation of the matching online preview stream."""
        if not _valid_recording_id(recording_id):
            raise ValueError("Invalid recording_id.")
        if not self.lock.acquire(blocking=False):
            raise BusyError("Local inference is already running. Wait for it to finish.")
        try:
            if self.preview_stt is not None:
                self.preview_stt.reset(recording_id)
        finally:
            self.lock.release()

    def _clear_preview(self) -> None:
        """Do not let optional preview cleanup block an authoritative turn."""
        if self.preview_stt is not None:
            try:
                self.preview_stt.reset()
            except (ValueError, RuntimeError, OSError) as exc:
                LOG.warning("Preview cleanup failed: %s", type(exc).__name__)

    def _messages(self, text: str) -> list[dict[str, str]]:
        """The prompt for one turn: system prompt, history, and the new user message."""
        if self.personal is not None:
            return self.personal.messages(self.history, text)
        return [{"role":"system", "content": self.cfg.system_prompt}, *self.history, {"role":"user", "content": text}]

    def _fixed_reply(self, text: str) -> str | None:
        """A reply that needs no model, if there is one for this message."""
        return self.personal.fixed_reply(text) if self.personal is not None else None

    def turn(self, *, text: str | None = None, audio: bytes | None = None, speak: bool = True) -> dict:
        if (text is None) == (audio is None):
            raise ValueError("Provide exactly one of message or recording.")
        if not self.lock.acquire(blocking=False):
            raise BusyError("A local turn is already running. Wait for it to finish.")
        try:
            tick = time.perf_counter()
            self._clear_preview()
            self._set_phase("transcribing" if audio is not None else "thinking")
            if audio is not None:
                text = self.stt.transcribe(audio)
            stt_ms = round((time.perf_counter() - tick)*1000) if audio is not None else 0
            if not isinstance(text, str) or not text.strip() or len(text) > self.cfg.max_input_chars:
                raise ValueError(f"Enter 1–{self.cfg.max_input_chars} characters.")
            text = text.strip()
            messages = self._messages(text)
            started = time.perf_counter()
            preload_wait_ms = 0
            if not self._preload_finished.is_set():
                self._set_phase("loading_model")
                if not self._preload_finished.wait(PRELOAD_WAIT_SECONDS):
                    raise BusyError("Local model preload is still running. Please wait and try again.")
                preload_wait_ms = round((time.perf_counter() - started)*1000)
            self._set_phase("thinking")
            answer = self._fixed_reply(text) or self.brain.reply(messages)
            llm_ms = round((time.perf_counter() - started)*1000)
            history = self.history + [{"role":"user", "content":text}, {"role":"assistant", "content":answer}]
            n = self.cfg.max_history_turns * 2
            self.history = history[-n:] if n else []
            if self.personal is not None:
                self.personal.record(text, answer)
            wave = None
            warning = None
            started = time.perf_counter()
            if speak and self.voice is not None:
                self._set_phase("synthesizing")
                try:
                    wave = self.voice.synthesize(answer)
                except (RuntimeError, ValueError, ImportError, OSError, TimeoutError) as exc:
                    warning = f"Text response is ready, but speech failed: {exc}"
                    LOG.warning("Voice synthesis failed: %s", type(exc).__name__)
            return {"transcript": text, "reply": answer, "audio": wave, "warning": warning,
                    "timing": {"stt_ms": stt_ms, "brain_ms": llm_ms, "preload_wait_ms": preload_wait_ms, "voice_ms": round((time.perf_counter()-started)*1000), "total_ms": round((time.perf_counter()-tick)*1000)}}
        finally:
            self._set_phase("idle")
            self.lock.release()

    def draft_style(self, samples: str) -> str:
        """Describe a writing style from samples, outside the conversation and its history."""
        messages = style_prompt(samples)
        if not self.lock.acquire(blocking=False):
            raise BusyError("Wait for the current turn before drafting a style.")
        try:
            if not self._preload_finished.wait(PRELOAD_WAIT_SECONDS):
                raise BusyError("Local model preload is still running. Please wait and try again.")
            self._set_phase("thinking")
            return style_text(self.brain.reply(messages))
        finally:
            self._set_phase("idle")
            self.lock.release()

    def _acquire_for_turn(self, message: str) -> None:
        """Take the inference lock; wait only for a turn that is already being stopped."""
        if self.lock.acquire(blocking=False):
            return
        with self._history_lock:
            stopping = self._active is not None and self._active.cancel.is_set()
        if not stopping or not self.lock.acquire(timeout=INTERRUPTED_WAIT_SECONDS):
            raise BusyError(message)

    def interrupt(self, turn_id: str, *, heard: int | None = None, discard: bool = False) -> None:
        """Stop a streamed turn now, and remember only the part the user heard.

        heard counts spoken pieces that started playing; None keeps all text
        written so far. discard forgets the question too, for when the user
        was still talking and the recording will be sent again as one.
        Works before, during and after the turn, because playback lags behind.
        """
        if not _valid_recording_id(turn_id):
            raise ValueError("Invalid turn_id.")
        if heard is not None and (type(heard) is not int or not 0 <= heard <= 1000):
            raise ValueError("heard must be an integer from 0 through 1000.")
        if type(discard) is not bool:
            raise ValueError("discard must be a boolean.")
        with self._history_lock:
            turn, over = self._active, False
            if turn is not None and turn.id == turn_id:
                turn.heard, turn.discard = heard, discard
            elif self._finished is not None and self._finished.id == turn_id:
                turn, self._finished, over = self._finished, None, True
                turn.heard, turn.discard = heard, discard
                self._forget(turn)
            else:
                self._cancelled_early.append((turn_id, heard, discard))
                return
        if over:
            self._save_memory(turn)  # Trim what was already saved.
        else:
            turn.cancel.set()

    def _save_memory(self, turn: _StreamedTurn) -> None:
        """Make saved memory match what the user said and heard; safe to call again."""
        if self.personal is None or not turn.question:
            return
        with self._memory_lock:
            if turn.saved is None:
                turn.saved = () if turn.discard else self.personal.record(turn.question, turn.remembered_answer())
            elif turn.discard:
                self.personal.withdraw(turn.saved)
            else:
                self.personal.revise(turn.saved, turn.remembered_answer())

    def _forget(self, turn: _StreamedTurn) -> None:
        """Trim a finished turn in history. Call with _history_lock held."""
        answer = turn.remembered_answer()
        kept = []
        for message in self.history:
            if message is turn.answer_message:
                if answer and not turn.discard:
                    kept.append({**message, "content": answer})
            elif message is not turn.question_message or not turn.discard:
                kept.append(message)
        self.history = kept

    def _remember(self, turn: _StreamedTurn) -> None:
        """Add a turn that just ended to history. Call with _history_lock held."""
        if turn.discard or not turn.question:
            return
        turn.question_message = {"role": "user", "content": turn.question}
        history = [*self.history, turn.question_message]
        if answer := turn.remembered_answer():
            turn.answer_message = {"role": "assistant", "content": answer}
            history.append(turn.answer_message)
        n = self.cfg.max_history_turns * 2
        history = history[-n:] if n else []
        # An interrupted turn can have no answer; never start on a stray one.
        while history and history[0]["role"] == "assistant":
            history.pop(0)
        self.history = history

    def stream_turn(self, *, turn_id: str, text: str | None = None, audio: bytes | None = None, speak: bool = True):
        """Run one turn as a generator of events, speaking while the answer is written.

        Events: transcript, then any mix of text (a delta), audio (one spoken
        piece as WAV) and warning, then done. Input errors are raised before
        the first event. Closing the generator stops the turn.
        """
        if not _valid_recording_id(turn_id):
            raise ValueError("Invalid turn_id.")
        if (text is None) == (audio is None):
            raise ValueError("Provide exactly one of message or recording.")
        self._acquire_for_turn("A local turn is already running. Wait for it to finish.")
        turn = _StreamedTurn(turn_id)
        workers: list[threading.Thread] = []
        completed = False
        try:
            with self._history_lock:
                self._active, self._finished = turn, None
                for early_id, heard, discard in self._cancelled_early:
                    if early_id == turn_id:
                        turn.heard, turn.discard = heard, discard
                        turn.cancel.set()
            tick = time.perf_counter()
            elapsed = lambda since=tick: round((time.perf_counter() - since)*1000)
            timing = {"stt_ms": 0, "preload_wait_ms": 0, "first_text_ms": None, "first_audio_ms": None, "brain_ms": 0, "voice_ms": 0}
            self._clear_preview()
            if audio is not None and not turn.cancel.is_set():
                self._set_phase("transcribing")
                text = self.stt.transcribe(audio)
                timing["stt_ms"] = elapsed()
            if turn.cancel.is_set():
                # Keep the words if we have them, so a quick follow-up still has context.
                turn.question = text.strip()[:self.cfg.max_input_chars] if isinstance(text, str) else None
                yield {"type": "done", "interrupted": True, "reply": "", "timing": {**timing, "total_ms": elapsed()}}
                return
            if not isinstance(text, str) or not text.strip() or len(text) > self.cfg.max_input_chars:
                raise ValueError(f"Enter 1–{self.cfg.max_input_chars} characters.")
            turn.question = text.strip()
            yield {"type": "transcript", "text": turn.question}

            messages = self._messages(turn.question)
            started = time.perf_counter()
            if not self._preload_finished.is_set():
                self._set_phase("loading_model")
                deadline = started + PRELOAD_WAIT_SECONDS
                while not self._preload_finished.wait(0.1) and not turn.cancel.is_set():
                    if time.perf_counter() > deadline:
                        raise BusyError("Local model preload is still running. Please wait and try again.")
                timing["preload_wait_ms"] = elapsed(started)
            self._set_phase("thinking")

            fixed = self._fixed_reply(text)
            events: Queue = Queue()
            speech: Queue = Queue()
            speaking = speak and self.voice is not None
            # A voice that needs the GPU to itself waits for the whole answer.
            piecewise = not self.cfg.voice_needs_whole_gpu
            sharing = self.cfg.face_enabled and self.cfg.voice_provider == "qwen"

            display_cursor = 0

            def add_piece(piece: str) -> None:
                nonlocal display_cursor
                turn.pieces.append(piece)
                # The browser slices the original reply, not the cleaned TTS text.
                # JavaScript string offsets count UTF-16 code units, including emoji.
                pos = turn.written.find(piece, display_cursor)
                display_end = None
                if pos >= 0:
                    display_cursor = pos + len(piece)
                    display_end = len(turn.written[:display_cursor].encode("utf-16-le", errors="surrogatepass")) // 2
                speech.put((len(turn.pieces) - 1, piece, display_end))

            def write() -> None:
                try:
                    segmenter = SpeechSegmenter(self.cfg.max_chunk_chars, SHARED_GPU if sharing else NORMAL)
                    for delta in [fixed] if fixed else self.brain.stream(messages, turn.cancel):
                        if turn.cancel.is_set():
                            break
                        turn.written += delta
                        events.put({"type": "text", "delta": delta})
                        if speaking and piecewise:
                            for piece in segmenter.feed(delta):
                                add_piece(piece)
                    if speaking and not turn.cancel.is_set():
                        for piece in segmenter.flush() if piecewise else [turn.written]:
                            add_piece(piece)
                except Exception as exc:
                    events.put(exc)
                finally:
                    timing["brain_ms"] = elapsed(started)
                    speech.put(None)
                    events.put(None)

            def say() -> None:
                working = True
                while (item := speech.get()) is not None:
                    index, piece, display_end = item
                    spoken = speakable(piece)
                    if not working or not spoken or turn.cancel.is_set():
                        continue
                    if index == 0:
                        self._set_phase("synthesizing")
                    begun = time.perf_counter()
                    try:
                        wave = self.voice.synthesize(spoken)
                        events.put({"type": "audio", "index": index, "text": spoken, "display_end": display_end, "audio": wave})
                    except Exception as exc:
                        working = False
                        LOG.warning("Voice synthesis failed: %s", type(exc).__name__)
                        events.put({"type": "warning", "text": f"Text response is ready, but speech failed: {exc}"})
                    timing["voice_ms"] += elapsed(begun)
                events.put(None)

            for target in (write, say):
                worker = threading.Thread(target=target, name=f"antitype-{target.__name__}", daemon=True)
                worker.start()
                workers.append(worker)
            running = len(workers)
            while running:
                event = events.get()
                if event is None:
                    running -= 1
                    continue
                if isinstance(event, Exception):
                    raise event
                if turn.cancel.is_set():
                    continue
                if event["type"] in ("text", "audio") and timing[f"first_{event['type']}_ms"] is None:
                    timing[f"first_{event['type']}_ms"] = elapsed()
                yield event
            completed = True
            yield {"type": "done", "interrupted": turn.cancel.is_set(), "reply": turn.written.strip(),
                   "timing": {**timing, "total_ms": elapsed()}}
        finally:
            failed = not completed and not turn.cancel.is_set()
            turn.cancel.set()
            for worker in workers:
                worker.join()
            with self._history_lock:
                # A turn that failed is not remembered, so it can simply be asked again.
                if not failed:
                    self._remember(turn)
                    self._finished = turn
                self._active = None
            if not failed:
                self._save_memory(turn)
            self._set_phase("idle")
            self.lock.release()

    def reset(self) -> None:
        self._acquire_for_turn("Wait for the current turn before resetting.")
        try:
            self._clear_preview()
            with self._history_lock:
                self.history = []
                self._finished = None
        finally:
            self.lock.release()
