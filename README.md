# Antitype

## Windows / local-only runtime

See [LOCAL.md](LOCAL.md) for the independent RTX 3060 profile: Ollama intelligence, CPU Whisper, Windows or CUDA Qwen voice, and an animated local avatar. No cloud API keys are needed. The original Apple Silicon cloud-enabled runtime below is unchanged.

## Windows + NVIDIA RTX 3060 (12 GB)

For the Windows CUDA port, see [WINDOWS.md](WINDOWS.md). It uses local 0.6B Qwen
voice synthesis on the GPU and small INT8 Whisper on the CPU. Desktop control
is disabled on Windows until a native implementation is validated. The
original macOS instructions below remain applicable on Apple Silicon.

**A live AI clone with your face, voice, and computer.**

https://github.com/user-attachments/assets/04f800ae-2382-404c-a758-7063b24bd3f9

Live, interactive digital clone runtime for Apple Silicon (M1 Max, 64 GB, macOS). Combines local zero-shot voice cloning, local speech-to-text, cloud real-time avatar lip-sync, and native macOS computer use behind a single LiveKit Cloud room.

## Features
- **Local Zero-Shot Voice & STT:** 100% local Apple Silicon MLX speech (`Qwen3-TTS` unpaced 24 kHz streaming with cached reference speaker embeddings + single-pass `mlx-whisper` + Silero VAD) with barge-in interruption and phantom-hallucination filtering.
- **Real-Time Avatar & Instant Webcam Snap:** Lip-synced Anam (`cara-4.1-express`) avatar over LiveKit Cloud, plus `antitype snap-avatar` / `--snap-avatar --cleanup-avatar` to mint (and optionally hard-delete on exit) an ephemeral avatar from your webcam.
- **Conversational Brain with On-Demand Screen Eyes:** `claude-sonnet-5-5` voice brain (`effort="low"`) that tracks live task state, applies non-blocking voice redirects (`redirect_task`, `pause_task`, `resume_task`), and inspects the live desktop on demand via `look_at_screen` (reusing recent frames with zero latency overhead on non-visual turns and pruning old screenshots automatically).
- **Autonomous macOS Computer Use ("Hands"):** Async `claude-sonnet-5-5` desktop worker (`computer_toolset_20260801`) with in-memory CoreGraphics downscaling, rolling prompt caching, smooth ease-in-out cursor glides, interpolated drags, layout-independent Unicode typing (QWERTZ/QWERTY/umlauts), primary-display Retina coordinate normalization, `Active app:` feedback, and visual-verification guardrails before confirming Spotlight queries.
- **OBS `/stage`, Interactive `/stage?mic=1`, & iPhone `/phone` Clients:** Token-authenticated web server serving `/stage` (watch-only OBS Browser Source with 60 FPS WebGL hologram scan bar + minimal frosted-glass live intent HUD), `/stage?mic=1` (one-tab Mac browser view with a `Talk (M)` mic toggle), and `/phone` (mobile Safari HTTPS voice/video call UI with Push-to-Talk fallback). Any LiveKit room participant publishing audio (including LiveKit Playground) is linked automatically.
- **Safety & Privacy Guards:** Independent OS-thread `Cmd+Shift+Esc` Quartz kill-switch, `[safety].blocked_apps` enforcement blocking both desktop input and screen capture when sensitive apps (`1Password`, `Keychain Access`) are frontmost, and room-locked `/api/token` auth.

## Stack (v1.2)
- **Voice & STT (100% local MLX):** `Qwen3-TTS-12Hz-1.7B-Base-bf16` (24 kHz mono unpaced streaming) + `mlx-whisper` (`whisper-large-v3-turbo`) + Silero VAD, serialized on a single MLX GPU worker thread.
- **Brain & Hands:** Anthropic `claude-sonnet-5-5` (`effort="low"` conversational brain with `TaskBus` tools; `effort="medium"` async macOS computer-use worker using `computer_toolset_20260801`).
- **Avatar & Transport:** `livekit-agents` + `livekit-plugins-anam` over LiveKit Cloud (EU).
- **Desktop Control & Safety:** Native macOS `Quartz` (`CGEvent`) + `AppKit` + `screencapture`, `blocked_apps` guard, and an independent OS-thread `Cmd+Shift+Esc` Quartz `CGEventTap` kill-switch.
- **Stage & Phone UI:** `/stage` (OBS Browser Source with 60 FPS WebGL hologram scan bar + `AI CLONE` HUD) and `/phone` (iPhone Safari HTTPS call client with Push-to-Talk fallback).

## Prerequisites
- macOS on Apple Silicon + [`uv`](https://docs.astral.sh/uv/) (Python 3.12 auto-managed by `uv`)
- API keys for **LiveKit Cloud**, **Anam**, and **Anthropic**
- *(Optional, for `snap-avatar`)* `ffmpeg` (`brew install ffmpeg`)
- For desktop control & kill-switch: enable your Terminal in **System Settings → Privacy & Security** under **Screen & System Audio Recording**, **Accessibility**, and **Input Monitoring**.

## Quickstart
```bash
# 1. Install all dependencies (Python 3.12 + voice + LiveKit/Anam/Anthropic + macOS Quartz)
uv sync

# 2. Configure credentials
cp .env.example .env
# Fill in LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET, ANTHROPIC_API_KEY, ANAM_API_KEY
# Optionally set [avatar].avatar_id in antitype.toml (or ANAM_AVATAR_ID in .env)

# 3. Add an 8-12s mono 24 kHz declarative voice sample + exact literal transcript:
#    data/voice_ref.wav  and  data/voice_ref.txt  (avoid ending on a question)

# 4. Pre-download local MLX voice/STT models + Silero VAD (avoids first-run delay)
uv run antitype prefetch

# 5. Verify setup, audio format, model cache & macOS permissions (exits non-zero on missing items)
uv run antitype onboard

# 6. (Optional) Snap a live webcam photo to create a custom Anam avatar on the fly
uv run antitype snap-avatar --list-cameras
uv run antitype snap-avatar --camera 0

# 7. Benchmark local voice cloning (Gate A)
uv run antitype test-voice

# 8. Spawn the full clone (prewarms MLX once on startup; add --snap-avatar [--cleanup-avatar] for an ephemeral avatar)
uv run antitype spawn --task "Open TextEdit and draft a short coffee-break summary"
```

## OBS `/stage`, Interactive Mac & iPhone `/phone` Setup
- **OBS Browser Source (`/stage`):** Copy the authenticated `http://127.0.0.1:8787/stage?k=<token>` URL printed by `antitype spawn` (or set `ANTITYPE_WEB_TOKEN` in `.env` for a stable OBS URL across restarts). Plain `/stage` is watch-only (`can_publish=false`). Enable **"Control audio via OBS"** and exclude browser audio from macOS desktop audio capture to prevent doubled audio. Layer native OBS **macOS Screen Capture** as a corner PiP.
- **Interactive Mac Browser (`/stage?mic=1`):** Open `http://127.0.0.1:8787/stage?k=<token>&mic=1` on your Mac to watch the avatar/HUD and talk in one tab using the **Talk (M)** pill (or press `M`), with no HTTPS tunnel required.
- **iPhone Safari (`/phone`):** iOS Safari requires HTTPS for `getUserMedia()`. Expose port `8787` privately to your own devices with `tailscale serve https / http://127.0.0.1:8787` (recommended), or use `cloudflared tunnel --url http://127.0.0.1:8787` (keep the `?k=<token>` URL private and stop the tunnel after your session). Open `<https-url>/phone?k=<token>` and tap **Call Clone**.
- **Other LiveKit Clients:** Any non-agent participant that publishes microphone audio to the active LiveKit room (such as LiveKit Agents Playground or LiveKit SIP) is automatically linked as the active voice caller.

## Safety
- `/api/token` requires the per-session bearer/query token (`?k=<token>` or `ANTITYPE_WEB_TOKEN`) and is locked to the active LiveKit room. Never share tunnel URLs with `?k=` publicly while desktop control is enabled.
- Press **`Cmd+Shift+Esc`** anywhere on macOS to immediately halt all desktop input (runs on an independent Quartz OS thread outside `asyncio`).
- Apps listed in `[safety].blocked_apps` in `antitype.toml` (e.g. `1Password`, `Keychain Access`) are refused automatically for both desktop input and screen capture.

## Tests & Validation Spikes
Run the fast GPU-free unit test suite (config loading, `InMemoryTaskBus`, brain/worker pruning & caching, and `/api/token` auth/room-locking):
```bash
uv run python -m unittest discover -s tests -v
```

Hardware/live integration spikes:
- `spikes/gate_a_tts.py` — Local `Qwen3-TTS` TTFA & RTF benchmark
- `spikes/gate_b_avatar.py` — `Qwen3-TTS` → Anam → LiveKit Cloud lip-sync check
- `spikes/gate_c_interrupt.py` — 10-second utterance interruption (`≤ 1.2 s` gate)
- `spikes/gate_d_convo.py` — Continuous 5-turn + 2-interruption conversation
- `spikes/gate_e_hands.py` — Standalone macOS computer-use + live redirect + kill-switch test

See [BRIEF.md](BRIEF.md) and [PLAN.md](PLAN.md) for the full architecture and gate criteria.
