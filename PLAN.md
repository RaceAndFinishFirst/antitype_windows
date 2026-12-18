# Antitype — Technical Execution Plan (v1.2 Locked)

**Host:** MacBook Pro 16" (M1 Max, 64 GB, macOS) · **Runtime:** Python 3.12 (`uv`) · **Rule:** Pass Gates A→D before touching desktop control.

## 1. Directory Tree & Minimal `pyproject.toml`

```text
antitype/
├── PLAN.md
├── pyproject.toml           # uv, Python 3.12, gate-scoped optional extras
├── .python-version          # 3.12
├── antitype.toml            # Locked v1.2 runtime config
├── .env.example             # LIVEKIT_*, ANTHROPIC_API_KEY, ANAM_API_KEY
├── spikes/
│   ├── gate_a_tts.py        # Gate A: local Qwen3-TTS streaming benchmark
│   ├── gate_b_avatar.py     # Gate B: Qwen3-TTS -> Anam -> LiveKit Agent Console
│   ├── gate_c_interrupt.py  # Gate C: 10s utterance interruption <= 1.2s test
│   └── gate_d_convo.py      # Gate D: 5-turn + 2-interrupt continuous session
├── antitype/
│   ├── __init__.py
│   ├── config.py            # Typed loader for antitype.toml + env vars
│   ├── protocols.py         # VoiceSynthesizer, DesktopController, MissionBus
│   ├── bus.py               # In-memory MissionBus + LiveKit data-event fanout
│   ├── mlx_worker.py        # Shared single-thread MLX GPU executor (TTS + STT)
│   ├── web_server.py        # Local aiohttp server for /stage, /phone, /api/token
│   ├── voice/qwen_tts.py    # LiveKit tts.TTS adapter + single-thread MLX worker
│   ├── stt/whisper_stt.py   # Local mlx-whisper + Silero VAD adapter
│   ├── brain/agent.py       # claude-sonnet-5-5 (effort="low") + persona.md + bus tools
│   ├── hands/
│   │   ├── desktop.py       # Quartz CGEvent + screencapture/ScreenCaptureKit + AX + Retina
│   │   ├── killswitch.py    # Independent Cmd+Shift+Esc Quartz CGEventTap thread
│   │   └── worker.py        # claude-sonnet-5-5 (effort="medium", computer_toolset_20260801)
│   └── cli.py               # antitype onboard | test-voice | spawn
└── web/
    ├── stage/index.html     # OBS Browser Source: LiveKit watch-only + 60 FPS WebGL hologram + HUD
    └── phone/index.html     # iPhone Safari (HTTPS): Call UI + PTT fallback toggle
```

```toml
[project]
name = "antitype"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
dependencies = ["mlx-audio", "soundfile", "numpy"]

[project.optional-dependencies]
avatar = ["livekit-agents[anam,anthropic,silero]~=1.8", "mlx-whisper", "anthropic"]
desktop = ["pyobjc-framework-Quartz", "pyobjc-framework-Cocoa", "pyobjc-framework-ApplicationServices"]

[tool.uv]
package = false  # Switch to [build-system] + [project.scripts] when adding antitype/ in Gate B/E
```

## 2. Minimal Typed Protocols (`antitype/protocols.py`)

```python
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
import threading
from typing import Any, Literal, Protocol

@dataclass
class MissionState:
    mission: str
    status: Literal["idle", "running", "paused", "halted", "done"]
    last_step: str
    pending_redirect: str | None = None

class VoiceSynthesizer(Protocol):
    sample_rate: int  # 24000 Hz mono PCM16
    def warmup(self) -> None: ...
    def stream_pcm(self, text: str, *, cancel: threading.Event | None = None) -> Iterator[bytes]: ...

class DesktopController(Protocol):
    def screenshot(self) -> tuple[bytes, float]: ...  # (image_bytes, backingScaleFactor)
    def click(self, x: int, y: int, *, button: str = "left", double: bool = False) -> None: ...
    def move(self, x: int, y: int) -> None: ...
    def type_text(self, text: str) -> None: ...
    def hotkey(self, keys: list[str]) -> None: ...
    def scroll(self, x: int, y: int, dx: int, dy: int) -> None: ...
    def active_app(self) -> str: ...
    def halt(self) -> None: ...

class MissionBus(Protocol):
    def get_status(self) -> MissionState: ...
    def redirect(self, instruction: str) -> None: ...
    def pause(self) -> None: ...
    def resume(self) -> None: ...
    def report_step(self, summary: str) -> None: ...
    def pop_redirect(self) -> str | None: ...
    async def emit(self, kind: str, payload: dict[str, Any] | None = None) -> None: ...
    def events(self) -> AsyncIterator[dict[str, Any]]: ...
```

## 3. Concurrency & Thread Isolation

- **Single Process, Dual Loops:** LiveKit `AgentSession` + Brain and Computer-Use Worker run as concurrent `asyncio` tasks.
- **MLX Worker Thread:** All `Qwen3-TTS` / `mlx-whisper` Metal calls run on a dedicated single-thread executor so MLX never blocks `asyncio` and cancels cleanly via `threading.Event`.
- **Non-Blocking Redirects:** Brain exposes `get_mission_status`, `redirect_mission`, `pause_mission`, `resume_mission` via `MissionBus`; Worker polls `pop_redirect()` between action turns.
- **Independent Kill-Switch:** `Cmd+Shift+Esc` runs in a dedicated OS thread (`Quartz` `CGEventTap` + `CFRunLoop`) calling `DesktopController.halt()` directly outside `asyncio`.
- **Client-Side Visuals:** `/stage` and `/phone` render 60 FPS WebGL hologram + HUD from LiveKit data messages; OBS captures macOS desktop natively (no desktop WebRTC).

## 4. Mandatory Execution Gates (A → F)

### Gate A — Local Voice Spike
- **Targets:** `spikes/gate_a_tts.py`, `pyproject.toml`, `antitype.toml`
- **Checklist:** Load `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16` (`--model` flag for `0.6B-Base-bf16`); pass `--ref-audio` WAV (≥24 kHz mono, 10–15s) + exact literal `--ref-text` (never pass `voice`/speaker to Base); call `stream=True`, `streaming_interval=0.32`, `max_tokens=1024`; force chunk evaluation for true TTFA/RTF; save 24 kHz mono PCM16 `out_gate_a.wav`.
- **Pass:** Recognizable cloned voice; RTF well under `1.0×` (faster than real-time to satisfy Anam's 480 ms prefill); acceptable TTFA.
- **Fail / Fallback:** Drop to `Qwen3-TTS-12Hz-0.6B-Base-bf16` or tune `streaming_interval`.

### Gate B — Avatar + LiveKit Cloud
- **Targets:** `antitype/voice/qwen_tts.py`, `spikes/gate_b_avatar.py` (install `avatar` extra)
- **Checklist:** Wrap `VoiceSynthesizer` in LiveKit `tts.TTS` + `ChunkedStream`/`AudioEmitter` pushing unpaced 24 kHz mono PCM from the MLX worker thread; attach `livekit-plugins-anam` `AvatarSession` to `AgentSession` in a public LiveKit Cloud EU room; test via LiveKit Agent Console; handle Anam 3-min free-tier session cap with clean restart.
- **Pass:** Synced A/V in browser, clean lip-sync, zero stutter across Anam's 480 ms prefill buffer.
- **Fail / Fallback:** Verify 24 kHz unpaced framing and prefill throughput; swap to Simli/Tavus only if Anam blocks.

### Gate C — Interruption Gate (1.2s + PTT Fallback)
- **Targets:** `spikes/gate_c_interrupt.py`
- **Checklist:** Configure `AgentSession(resume_false_interruption=False, allow_interruptions=True)`. Trigger a 10s spoken utterance, barge in mid-sentence, set MLX `cancel` event immediately, and let LiveKit clear Anam's remote audio buffer.
- **Pass:** Old audio stops in `≤ 1.2 s` with no substantial residual speech or lingering lip drift.
- **Fail / Fallback:** Do not stall—set `allow_interruptions = false` in `antitype.toml` and switch `/phone` to push-to-talk / turn-based mode.

### Gate D — Continuous Conversation (Hard Gate Before Desktop)
- **Targets:** `antitype/bus.py`, `antitype/stt/whisper_stt.py`, `antitype/brain/agent.py`, `spikes/gate_d_convo.py`
- **Checklist:** Wire local `mlx-whisper` + Silero VAD + `claude-sonnet-5-5` (`effort="low"`, `persona.md` <1,500 tokens, punchy 1–2 sentence reply bias) + 4 `MissionBus` control tools.
- **Pass:** 5 conversational turns + 2 interruptions in one session with zero deadlocks, zero audio duplication, zero accumulating A/V drift.
- **Fail / Fallback:** Fix queue flushing / MLX thread isolation before starting Gate E.

### Gate E — Computer Use + Kill-Switch
- **Targets:** `antitype/hands/desktop.py`, `antitype/hands/killswitch.py`, `antitype/hands/worker.py`, `antitype/cli.py` (install `desktop` extra)
- **Checklist:** `claude-sonnet-5-5` (`effort="medium"`, `computer_toolset_20260801`, explicit prompt caching on system prompt + sliding screenshots). Normalize screenshot coords via `NSScreen.mainScreen().backingScaleFactor()` before `CGEvent`. Enforce `blocked_apps` (`1Password`, `Keychain Access`) and independent `Cmd+Shift+Esc` Quartz kill-switch. Wire `antitype onboard | test-voice | spawn`.
- **Pass:** Safe desktop mission completes; live spoken redirect applies cleanly between turns; `Cmd+Shift+Esc` halts all input immediately.
- **Fail / Fallback:** Restrict mission scope or tighten Retina coordinate scaling.

### Gate F — Demo Recording & Web UI
- **Targets:** `web/stage/index.html`, `web/phone/index.html`
- **Checklist:** Serve `/phone` over HTTPS (`tailscale serve` or static HTTPS host; includes PTT fallback toggle) and `/stage` locally for OBS Browser Source (60 FPS WebGL feathered cyan/white scan bar sweeping bottom-to-top in ~0.8s on LiveKit data events + every 9s ambiently; optional MediaPipe body mask with full-frame FPS fallback; `AI CLONE` corner HUD). OBS: webcam left + `/stage` right + native OBS macOS Display Capture PiP; enable **"Control audio via OBS"** on `/stage` and exclude browser audio from desktop capture.
- **Pass:** Complete 45s mitosis → coffee call → live redirect recording with zero doubled audio and zero manual intervention.
