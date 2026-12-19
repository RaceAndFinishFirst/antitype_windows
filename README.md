# Antitype

Live, interactive digital clone runtime for Apple Silicon (M1 Max, 64 GB, macOS). Combines local zero-shot voice cloning, local speech-to-text, cloud real-time avatar lip-sync, and native macOS computer use behind a single LiveKit Cloud room.

## Features
- **Local Zero-Shot Voice & STT:** 100% local Apple Silicon MLX speech (`Qwen3-TTS` unpaced 24 kHz streaming + `mlx-whisper` + Silero VAD) with barge-in interruption and automatic English/German matching.
- **Real-Time Avatar & Instant Webcam Snap:** Lip-synced Anam (`cara-4.1-express`) avatar over LiveKit Cloud, plus `antitype snap-avatar` / `--snap-avatar --cleanup-avatar` to mint (and optionally hard-delete on exit) an ephemeral avatar from your webcam.
- **Conversational Brain with On-Demand Screen Eyes:** `claude-sonnet-5-5` voice brain (`effort="low"`) that tracks live task state, applies non-blocking voice redirects (`redirect_task`, `pause_task`, `resume_task`), and inspects the live desktop on demand via `look_at_screen` (reusing recent frames with zero latency overhead on non-visual turns and pruning old screenshots automatically).
- **Autonomous macOS Computer Use ("Hands"):** Async `claude-sonnet-5-5` desktop worker (`computer_toolset_20260801`) with smooth ease-in-out cursor glides, interpolated drags, layout-independent Unicode typing (QWERTZ/QWERTY/umlauts), primary-display Retina coordinate normalization, `Active app:` feedback, and visual-verification guardrails before confirming Spotlight/launcher queries.
- **OBS `/stage` & iPhone `/phone` Clients:** Token-authenticated web server serving `/stage` (60 FPS WebGL hologram scan bar + minimal frosted-glass live intent HUD for OBS) and `/phone` (mobile Safari HTTPS voice/video call UI with Push-to-Talk fallback).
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
- For desktop control & kill-switch: enable your Terminal in **System Settings → Privacy & Security** under **Screen & System Audio Recording**, **Accessibility**, and **Input Monitoring**.

## Quickstart
```bash
# 1. Install all extras (voice + LiveKit/Anam/Anthropic + macOS Quartz)
uv sync --extra avatar --extra desktop

# 2. Configure credentials
cp .env.example .env
# Fill in LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET, ANTHROPIC_API_KEY, ANAM_API_KEY
# Optionally set [avatar].avatar_id in antitype.toml (or ANAM_AVATAR_ID in .env)

# 3. Add a 10-15s mono >=24 kHz voice sample + exact literal transcript:
#    data/voice_ref.wav  and  data/voice_ref.txt

# 4. Verify setup & macOS permissions
uv run antitype onboard

# 5. (Optional) Snap a live webcam photo to create a custom Anam avatar on the fly
uv run antitype snap-avatar --list-cameras
uv run antitype snap-avatar --camera 0

# 6. Benchmark local voice cloning (Gate A)
uv run antitype test-voice

# 7. Spawn the full clone (add --snap-avatar [--cleanup-avatar] to snap & optionally auto-delete an ephemeral avatar)
uv run antitype spawn --task "Open TextEdit and draft a short coffee-break summary"
```

## OBS `/stage` & iPhone `/phone` Setup
- **OBS Browser Source:** Copy the authenticated `http://127.0.0.1:8787/stage?k=<token>` URL printed by `antitype spawn` (or set `ANTITYPE_WEB_TOKEN` in `.env` for a stable OBS URL across restarts). Enable **"Control audio via OBS"** and exclude browser audio from macOS desktop audio capture to prevent doubled audio. Layer native OBS **macOS Screen Capture** as a corner PiP.
- **iPhone Safari (`/phone`):** iOS Safari requires HTTPS for `getUserMedia()`. Expose port `8787` privately to your own devices with `tailscale serve https / http://127.0.0.1:8787` (recommended), or use `cloudflared tunnel --url http://127.0.0.1:8787` (keep the `?k=<token>` URL private and stop the tunnel after your session). Open `<https-url>/phone?k=<token>` and tap **Call Clone**.

## Safety
- `/api/token` requires the per-session bearer/query token (`?k=<token>` or `ANTITYPE_WEB_TOKEN`) and is locked to the active LiveKit room. Never share tunnel URLs with `?k=` publicly while desktop control is enabled.
- Press **`Cmd+Shift+Esc`** anywhere on macOS to immediately halt all desktop input (runs on an independent Quartz OS thread outside `asyncio`).
- Apps listed in `[safety].blocked_apps` in `antitype.toml` (e.g. `1Password`, `Keychain Access`) are refused automatically for both desktop input and screen capture.

## Validation Spikes
- `spikes/gate_a_tts.py` — Local `Qwen3-TTS` TTFA & RTF benchmark
- `spikes/gate_b_avatar.py` — `Qwen3-TTS` → Anam → LiveKit Cloud lip-sync check
- `spikes/gate_c_interrupt.py` — 10-second utterance interruption (`≤ 1.2 s` gate)
- `spikes/gate_d_convo.py` — Continuous 5-turn + 2-interruption conversation
- `spikes/gate_e_hands.py` — Standalone macOS computer-use + live redirect + kill-switch test

See [BRIEF.md](BRIEF.md) and [PLAN.md](PLAN.md) for the full architecture and gate criteria.
