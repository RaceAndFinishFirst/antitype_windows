# Antitype — Product Brief & Technical Handover Guide (v1.2 — Architecture Locked)

> **Purpose:** Finalized context handover for technical planning and phased weekend implementation by a **Neon XHigh** planning agent.
> **Project Name:** `Antitype`
> **Project Type:** Open-source weekend tech demo / research proof-of-concept (MIT or Apache-2.0).
> **Optimization Goal:** Maximize sci-fi impact, minimize integration surface, and ship a rock-solid 45-second real-time demo. No SaaS billing, multi-tenancy, or commercial product-market-fit scope.

---

## 1. Locked-In Architectural Decisions (v1.2)

Further framework comparisons are closed. The following decisions are locked for implementation:

| Dimension | Locked-In v1.2 Decision |
| :--- | :--- |
| **Host Hardware** | MacBook Pro 16-inch (2021), **Apple M1 Max**, **64 GB unified memory**, macOS (Apple Silicon) |
| **Transport & Real-Time Pipeline** | Single **LiveKit Cloud** room + **LiveKit Agents (Python `~=1.8`)**. **No Pipecat** and **no custom `aiortc` relay.** |
| **LLM Stack** | **Single provider — Anthropic SDK (`anthropic`) only**, using **`claude-sonnet-5-5`** for both the conversational brain (`effort="low"`) and the async macOS computer-use worker (`effort="medium"`, `computer_toolset_20260801`). No multi-provider abstraction layer. |
| **Voice & STT (100% Local)** | Custom LiveKit `tts.TTS` adapter over **`mlx-audio` (`Qwen3-TTS-12Hz-Base`, 24 kHz mono, unpaced streaming)** + local **`mlx-whisper`** + **Silero VAD**. |
| **Real-Time Avatar Rendering** | **`livekit-plugins-anam`** (`AvatarSession` attached to `AgentSession`) as the v1 primary renderer behind a thin swappable boundary (Tavus/Simli optional; local `MuseTalk-1.5-MLX` deferred post-v1). |
| **Desktop Control Mode** | Drives the **actual host macOS desktop** directly via native Python `Quartz` (`CGEvent`) + `ScreenCaptureKit` / `screencapture` + Accessibility (`AXUIElement`). Independent global emergency kill-switch (`Cmd+Shift+Esc`) is mandatory. |
| **Desktop PiP & Filming** | **Native OBS Display Capture** layered over the `/stage` Browser Source. **Do NOT stream the Mac desktop over WebRTC.** |
| **Frontend & iPhone HTTPS** | Use LiveKit's hosted **Agent Console / Playground** for Gates A–D. For the demo, serve lightweight `/phone` (iPhone Safari) over a separate **HTTPS origin** (Tailscale HTTPS `tailscale serve` or static HTTPS host) and `/stage` locally for OBS. |
| **Hologram & Identity UI** | **Client-side 60 FPS WebGL/Canvas overlay** inside `/stage` and `/phone` (driven by LiveKit data messages / WebSocket state events), paired with a minimal `AI CLONE` corner telemetry HUD. |
| **Mission & Language** | **Open / configurable** (`antitype spawn --mission "..."`), multilingual-ready (English primary; German/bilingual supported natively by `mlx-whisper` + `Qwen3-TTS`). |

---

## 2. Vision & Core Experience

**Antitype** creates a live, interactive digital clone of its user by composing late-2026 building blocks—local zero-shot voice cloning, cloud real-time avatar rendering, native macOS computer use, and LiveKit WebRTC—into a single personal runtime.

### Core User Flow
1. **Onboarding (`antitype onboard`):**
   * **Voice:** Records or ingests a clean 10–15 second conversational voice sample (`voice_ref.wav`, ≥24 kHz mono) and stores its exact literal transcript (`voice_ref.txt`) for `Qwen3-TTS`.
   * **Communication Style:** Distills tone, phrasing, pacing, humor, and habits from voice transcripts and text snippets into a compact `persona.md` system prompt (under 1,500 tokens; no LLM fine-tuning).
   * **Appearance (Desk Scan):** Captures a clean desk-setup reference frame matching the exact chair, desk lamp, clothing, and webcam framing of the demo and registers it as a custom Anam avatar.
2. **Spawning a Mission (`antitype spawn --mission "..."`):**
   * The user spawns Antitype with any natural-language mission and walks away from the Mac.
   * Antitype takes direct control of the host macOS desktop—capturing screenshots, moving the cursor, clicking, typing, and operating real apps.
3. **Live Phone Video Call:**
   * While away (e.g., making coffee), the user opens `/phone` on iPhone Safari and joins the active LiveKit room.
   * Antitype answers in the user's cloned voice and communication style, reports real-time mission progress, and accepts live spoken redirects mid-task—continuing to operate the Mac on screen while talking.
4. **Hologram Scan Bar & Identity Cue:**
   * A sci-fi **hologram scan bar** sweeps bottom-to-top across the clone's video feed on spawn, on call connect/state changes, and periodically every 8–10 seconds, paired with an understated `AI CLONE` corner telemetry HUD.

---

## 3. Target Demo Video Storyboard (Definition of Done)

Every architectural and UX decision in v1 serves filming this exact ~45-second real-time split-screen demo cleanly:

| Beat | Time | Left Pane (Real User) | Right Pane (Antitype Clone — OBS Composite) | Capabilities Proven |
| :--- | :--- | :--- | :--- | :--- |
| **1. Spawn** | 0:00–0:06 | Full-screen desk webcam: *"I'll spawn a clone now and let it work for me."* User triggers `antitype spawn`. | *(Not yet visible)* | Baseline real lighting, room, chair, and voice. |
| **2. Mitosis Split** | 0:06–0:12 | Frame duplicates and smoothly slides left; real user stands up and leaves the desk for coffee. | Duplicate slides right, remaining seated in the exact same setup. Hologram scan bar sweeps upward; native OBS Mac desktop PiP fades in; cursor moves autonomously. | Pixel-matched desk framing, hologram overlay, autonomous macOS computer use. |
| **3. Autonomous Work** | 0:12–0:20 | Cuts to user in kitchen making coffee, opening `/phone` (HTTPS) on iPhone Safari, tapping **Call**. | Clone stays seated in idle/working state while visibly executing mission steps in the OBS desktop PiP. | Unattended macOS execution + LiveKit Cloud room + iPhone HTTPS client. |
| **4. Live Call & Redirect** | 0:20–0:45 | User speaks on phone: *"Hey, how's it going? Can you also do X?"* | Hologram pulse fires; clone replies in user's voice/style, then visibly executes the live redirect on screen in the PiP. | Full-duplex LiveKit call, local voice cloning, real-time Anam lip-sync, dual-process voice + hands coordination. |

### OBS Composition & Audio Hygiene
* **Canvas Layout:** Real webcam capture (left) + `/stage` Browser Source (right, avatar + WebGL hologram + HUD) + native macOS Display Capture layered as a corner PiP over the right pane.
* **Audio Anti-Doubling Rule:** Enable **"Control audio via OBS"** on the `/stage` Browser Source and exclude browser audio from macOS desktop audio capture so the clone's voice is never recorded twice.

---

## 4. Hardware Profile & Resource Strategy (M1 Max, 64 GB)

Offloading both LLM reasoning (`claude-sonnet-5-5`) and real-time avatar rendering (`Anam`) eliminates Metal GPU contention:
* **Local Footprint:** `mlx-whisper` (~1.5–2 GB) + `Qwen3-TTS-12Hz-1.7B-Base-bf16` (~3.5–4 GB) + Silero VAD + Python orchestrator ≈ **6–8 GB out of 64 GB unified memory**.
* **GPU Headroom:** The M1 Max GPU is dedicated solely to fast local speech synthesis/transcription and OBS recording—keeping local TTS synthesis comfortably faster than real time (>1× RTF).

---

## 5. System Architecture

### 5.1 Single LiveKit Room + Dual-Process "One Brain, Two Outputs"
Antitype must **never** speak aloud to trigger a voice-controlled computer-use tool. Run two concurrent `asyncio` loops coordinated through an in-memory **Mission State Bus**, connected to a single **LiveKit Cloud** room:

```text
                       ┌──────────────────────────────────────────┐
                       │          LiveKit Cloud Room (EU)         │
                       │  (WebRTC Audio/Video + Data Messages)    │
                       └───────┬─────────────┬──────────────┬─────┘
                               │             │              │
            ┌──────────────────┘             │              └──────────────────┐
            ▼                                ▼                                 ▼
  [/phone — iPhone Safari]       [Anam Avatar Worker]               [/stage — OBS Browser]
  (Served via Tailscale HTTPS     (Joined via livekit-plugins-anam;  (Watch-only + 60 FPS
   or static HTTPS host)           publishes synced A/V to room)      WebGL Hologram + HUD)
            ▲                                ▲
            │                                │ 24 kHz unpaced PCM +
            │ User Audio                     │ LiveKit clear_buffer
            ▼                                │
┌────────────────────────────────────────────┴──────────────────────────────────────────┐
│                         Antitype Agent Process (MacBook Pro M1 Max)                   │
│                                                                                       │
│  [LiveKit AgentSession (resume_false_interruption=False)]                             │
│     ├── Silero VAD + Local mlx-whisper STT                                            │
│     ├── Brain: claude-sonnet-5-5 (effort="low") + persona.md + MissionBus snapshot    │
│     └── Custom LiveKit tts.TTS ──▶ Local Qwen3-TTS MLX (stream=True, 24 kHz PCM)      │
│                    │                                                                  │
│          Control tools (status / redirect / pause)                                    │
│                    ▼                                                                  │
│           [Mission State Bus] ◀── Progress events & Hologram state triggers           │
│                    ▲                                                                  │
│                    │                                                                  │
│  [Async Computer-Use Worker]                                                          │
│     ├── claude-sonnet-5-5 (effort="medium") + computer_toolset_20260801 + caching     │
│     ├── Retina-normalized macOS Screen Capture + Accessibility hints                  │
│     └── Native Quartz Input (CGEvent) ◀── [Independent Cmd+Shift+Esc Kill-Switch]     │
└───────────────────────────────────────────────────────────────────────────────────────┘
```

### 5.2 Key Coordination Mechanics
* **LiveKit-Native Interruption Handling:** Use LiveKit Agents' built-in interruption and remote avatar buffer-clearing mechanisms—do **not** introduce Pipecat. Set `resume_false_interruption=False` on `AgentSession` so interrupted turns cleanly clear Anam's remote audio buffer and reset rather than attempting unsupported pause/resume.
* **Non-Blocking Live Redirects:** The Brain exposes lightweight tools (`get_mission_status()`, `redirect_mission(instruction)`, `pause_mission()`, `resume_mission()`) backed by `MissionBus`. The Computer-Use Worker checks the bus between action turns so spoken redirects take effect cleanly without crashing mid-click.
* **Event-Driven Hologram Pulses:** Publish lightweight LiveKit data messages (`spawn`, `call_connected`, `speaking_start`, `mission_redirect`, `mission_step`) to `/stage` and `/phone` to trigger immediate hologram scan sweeps alongside the 8–10s ambient sweep.

---

## 6. Critical Component & Integration Notes

### 6.1 LiveKit Cloud + Anam Plugin Gotchas (Must Account For in Planning)
1. **Publicly Reachable `LIVEKIT_URL` Required:** Anam's remote renderer joins the room externally, so `localhost` / private LAN LiveKit servers will not work. Use **LiveKit Cloud** (select an **EU region** to minimize round-trip latency with Anam's EU infrastructure).
2. **Separate HTTPS Origin for `/phone`:** LiveKit Cloud secures the WebRTC media connection, *not* your custom `/phone` HTML page. iPhone Safari blocks `getUserMedia()` on non-HTTPS origins.
   * **Gates A–D:** Use LiveKit's hosted **Agent Console / Playground** (zero frontend code needed).
   * **Gates E–F:** Serve `/phone` via **`tailscale serve`** (private HTTPS) or a static HTTPS host, using LiveKit's dev token server for the prototype.
3. **Anam 480 ms Prefill Buffer:** Anam buffers **480 ms of audio** at the start of every utterance before emitting video frames. The custom LiveKit `tts.TTS` adapter around `Qwen3-TTS` **must stream 24 kHz mono PCM unpaced and faster than real time (>1× RTF)** to prevent playback stutters.
4. **Session Duration Limits:** Note Anam's free tier (30 min/mo, unlimited custom avatars) has a 3-minute per-session cap (5 minutes on Starter)—plenty for filming a 45-second demo, but plan clean session restart handling.
5. **Interruption Latency Expectations:** Published Pipecat benchmarks (WebRTC.ventures, Oct 2026) measured ~1.03–1.04s stop delay + ~100 ms residual lip motion on Anam. Treat those numbers strictly as **exploratory reference points**, not guarantees for LiveKit + `Qwen3-TTS` + M1 Max. Enforce the **1.2s acceptance gate** in Gate C with a clean fallback.

### 6.2 Local Voice Cloning — `mlx-audio` (`Qwen3-TTS`)
* **Checkpoints:** `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16` (primary) or `0.6B-Base-bf16` (faster TTFA fallback if RTF or prefill latency is tight).
* **Strict API Rules:**
  * Voice cloning works **only on `Base` checkpoints** (not `CustomVoice` or `VoiceDesign`).
  * Pass `ref_audio` (WAV path, ≥24 kHz mono, 10–15s) and `ref_text` as an **exact literal transcript string** (not a file path). **Omit `voice`/speaker** to avoid config conflicts.
  * Call `model.generate(..., stream=True, streaming_interval=0.32)` and cap `max_tokens` per chunk to guard against EOS loops.
  * Output is **24 kHz mono PCM**—matching Anam's native audio passthrough format with zero resampling.
  * Keep `persona.md` instructions biased toward **punchy 1–2 sentence spoken replies** to minimize prefill delay and make turn-taking snappy.

### 6.3 Anthropic (`claude-sonnet-5-5`) & Native macOS Computer Use
* **Single SDK:** `anthropic` async client, model ID **`claude-sonnet-5-5`**.
* **Brain:** `effort="low"` (minimal upfront thinking), streaming short clauses into the `Qwen3-TTS` adapter.
* **Computer-Use Worker:** `effort="medium"`, GA toolset **`computer_toolset_20260801`** (batch actions + default Zoom), with explicit **prompt caching** on the system prompt and sliding screenshot history.
* **Retina 2x Normalization:** Scale screenshot pixel coordinates against `NSScreen.mainScreen().backingScaleFactor()` before dispatching `CGEvent` mouse clicks.
* **Independent Kill-Switch:** Global `Cmd+Shift+Esc` listener running in a dedicated high-priority Quartz event tap / OS thread outside the main `asyncio` loop, plus configurable `blocked_apps` (e.g., `1Password`, `Keychain Access`).

### 6.4 Client-Side 60 FPS WebGL Hologram Overlay & HUD
* Rendered in `/stage` and `/phone` directly over the incoming LiveKit `<video>` element (zero server-side video re-encoding).
* Feathered translucent cyan/white horizontal scan bar (~12–18% opacity + 2–3 px horizontal RGB chromatic offset inside the band), sweeping bottom-to-top in ~0.8s on state events and every 8–10s ambiently.
* Optional browser-side `MediaPipe Selfie Segmentation` (WebGPU/WASM) in `/stage` for body-only masking, with automatic fallback to full-frame scan if browser FPS drops.
* Understated corner HUD (`AI CLONE · MISSION: active`) enabled by default for sci-fi credibility and EU AI Act Article 50 hygiene.

---

## 7. Configuration & CLI Surface

### Config File (`antitype.toml`)
```toml
[livekit]
url_env = "LIVEKIT_URL"          # Public LiveKit Cloud wss:// URL (EU region)
api_key_env = "LIVEKIT_API_KEY"
api_secret_env = "LIVEKIT_API_SECRET"
room_name = "antitype-demo"

[anthropic]
api_key_env = "ANTHROPIC_API_KEY"
model = "claude-sonnet-5-5"
brain_effort = "low"
hands_effort = "medium"
computer_toolset = "computer_toolset_20260801"

[voice]
model = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
streaming_interval = 0.32
sample_rate = 24000
max_tokens = 1024

[stt]
model = "mlx-community/whisper-large-v3-turbo"
vad_silence_ms = 500

[avatar]
provider = "anam"
api_key_env = "ANAM_API_KEY"
avatar_id = ""
resume_false_interruption = false
allow_interruptions = true       # Set false (push-to-talk / turn-based) if Gate C fails

[ui]
hologram_ambient_interval_sec = 9.0
body_masked_scan = true
show_hud = true

[safety]
kill_switch = "cmd+shift+escape"
allow_shell_tool = false
blocked_apps = ["1Password", "Keychain Access"]
```

### CLI Commands
1. `antitype onboard` — Records/ingests 10–15s `voice_ref.wav` + exact `voice_ref.txt`, distills `persona.md`, captures desk reference frame for Anam, and verifies macOS Screen Recording & Accessibility permissions.
2. `antitype test-voice` — Runs Gate A offline/streaming benchmark on M1 Max (measuring TTFA and real-time factor).
3. `antitype spawn --mission "..."` — Boots `MissionBus`, starts the `LiveKit` AgentSession (`Qwen3-TTS` + `Anam` + `claude-sonnet-5-5` Brain), starts the async macOS Computer-Use Worker + independent kill-switch, and prints the `/phone` HTTPS URL / QR code and local `/stage` OBS URL.

---

## 8. Mandatory Execution Gates (Gates A → F)

Implementation must progress strictly through these six vertical validation gates. Do not start desktop integration until Gate D passes cleanly:

| Gate | What to Test | Acceptance Criterion | Fallback / Action on Failure |
| :--- | :--- | :--- | :--- |
| **Gate A — Voice** | Local `Qwen3-TTS` MLX on M1 Max | Recognizable cloned voice, streaming **>1× real-time** (unpaced) with acceptable TTFA | Drop to `Qwen3-TTS-12Hz-0.6B-Base-bf16` or adjust `streaming_interval` |
| **Gate B — Avatar** | `Qwen3-TTS` → `livekit-plugins-anam` → LiveKit Cloud (via LiveKit Agent Console) | Synchronized audio/video in browser, clean lip-sync, measured end-to-end latency | Verify 24 kHz unpaced PCM framing and 480 ms prefill behavior; swap to `Simli`/`Tavus` only if Anam blocks |
| **Gate C — Interruption** | Interrupt a 10-second spoken utterance using LiveKit-native interruption / buffer clearing | Old audio stops within **1.2 s**, no substantial residual speech or lingering lip drift | **Do not stall the weekend:** set `allow_interruptions = false` and switch `/phone` to push-to-talk or clean turn-based mode |
| **Gate D — Continuous Conversation** | 5 conversational turns + 2 interruptions in one continuous session | Zero deadlocks, zero audio duplication, zero accumulating A/V delay | Fix queue flushing / MLX thread isolation before touching computer use |
| **Gate E — Computer Use** | Safe desktop mission + live spoken redirect + `Cmd+Shift+Esc` kill-switch test | Worker acknowledges and applies redirect cleanly between actions; kill-switch halts input immediately | Restrict mission scope / tighten `DesktopController` coordinate scaling |
| **Gate F — Demo Recording** | Full OBS split-screen recording (`/stage` Browser Source + native OBS Display Capture + iPhone `/phone` over HTTPS) | Complete 45-second mitosis-to-call-to-redirect sequence with no doubled audio and no manual intervention | Final OBS audio routing & lighting lock |

---

## 9. Deliverables Requested From the Neon XHigh Planning Agent

Using this locked **v1.2** brief, please produce a concrete **Technical Implementation Plan** for the **M1 Max 64 GB** host:

1. **Gate A–C Spike Code & Verification Plan:** Exact minimal scripts and commands to validate `Qwen3-TTS` RTF/TTFA (Gate A), custom LiveKit `tts.TTS` + `livekit-plugins-anam` via LiveKit Agent Console (Gate B), and 10-second utterance interruption timing (Gate C).
2. **Concrete Repo Architecture & Concurrency Map:** Exact folder tree, `pyproject.toml` (`uv`) dependencies (`livekit-agents[anam,anthropic,silero]~=1.8`, `mlx-audio`, `mlx-whisper`, `anthropic`, `pyobjc-framework-Quartz`), and thread/process isolation so MLX Metal calls never block the LiveKit `asyncio` loop and the Quartz kill-switch remains completely independent.
3. **Custom `Qwen3-TTS` LiveKit Adapter Spec:** Exact implementation design for streaming unpaced 24 kHz mono PCM into LiveKit's `tts.ChunkedStream` / `AudioEmitter` with clean task cancellation on interruption.
4. **Lightweight Frontend & HTTPS Setup Plan:** Minimal `/phone` (served via `tailscale serve` or static HTTPS host, including push-to-talk fallback toggle) and `/stage` (OBS Browser Source with 60 FPS WebGL hologram scan bar + HUD) wired to LiveKit room tracks and data messages.