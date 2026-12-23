# Product roadmap

Antitype Windows is a modular AI clone. The active, no-AI-API-fee local implementation is the starting point. Future free-tier and paid hosted modules should be optional — not a requirement for installation or ordinary local conversation.

## Profiles and module selection

| Profile | Target behavior | Today |
|---|---|---|
| Free local | Run speech, language model, voice, memory and avatar locally; opt in to private connectivity | Working baseline with optional extras and configuration |
| Free-tier cloud | Allow explicitly configured hosted providers where a free tier is available; respect limits and show any data leaving the device | Planned; provider eligibility, quotas, privacy and terms need evaluation |
| Premium cloud | Optional higher-capability hosted AI, voice or avatar providers; disclose cost, permissions and data flow | Existing cloud Windows prototype is experimental, not end-to-end validated |
| Hybrid | Choose local/hosted per module, respecting compatible combinations | Planned |

Use radio buttons for exclusive provider choices and switches for optional capabilities. A change in provider must not silently enable a network connection, paid service or desktop action. Show installation/readiness state, estimated resource use, and explicit cloud opt-in. The Windows host and authorized Global Connect devices now have a **Modules & settings** selector, with typed next-start preferences, installed provider checks, real performance controls and a restore-defaults action. Tray controls remain available. Hosted profiles are visible but disabled until implemented. Local performance presets stage editable speed/balanced/quality preferences without changing providers. The Diagnostics & quality panel exposes GPU/RAM, preload/residency, browser-local timing samples and a manual validation checklist; hardware comparisons and real-device verification remain open.

### Personal enrollment

The local and Global Connect browsers include a modular **Set up my clone** dialog for guided voice reference capture, review and consent, and webcam selfie or photo selection. The optional Qwen and face engines remain independently selectable. A user has reported successful remote enrollment with an Android phone; next: evaluate voice and portrait quality, validate the new module selector on real GPUs and improve sample-quality feedback. Global Connect enrollment and remote module editing each require their own ten-minute, one-device host grant. Longer voice references and one previous saved voice for rollback are supported; neither grant activates cloud providers.

### Proposed module boundaries

- Speech recognition: Whisper, optional streaming caption provider; future hosted provider interface.
- Conversation brain: Ollama today; explicit adapters for evaluated hosted APIs.
- Speech synthesis: SAPI, Flite, Kokoro, Qwen voice cloning, or off.
- Avatar: robot, local talking face, or off; future hosted provider where explicitly selected.
- Memory: local first; improve source grounding, erasure, loading status and visibility. Never entrust permission decisions to model-generated memory.
- Global Connect: browser-based voice and avatar conversation; private Tailscale transport now, future installable web client and optional WebRTC/provider adapters.
- Computer control: independent experimental capability, disabled by default, supervised and limited by confirmation. No remote call, saved memory, other person's speech or screen text should trigger a computer task.

## Milestones

| Milestone | Status | Exit criteria |
|---|---|---|
| 1. Local foundation | Implemented | Installer, conversation with estimated playback-synchronized word reveal, selectable voices, robot/face, local memory and hosted Windows CI in place |
| 2. Real-world validation | In progress | Test with real microphone, authorized voice and photo, actual Global Connect devices, OBS and offline real models; document latency and limitations |
| 3. Unified modular configuration | In progress (local selector implemented) | Typed provider interfaces, profile presets, readiness/load indicators, settings controls, no automatic cloud activation |
| 4. Cloud provider adapters | Planned | Evaluate free-tier and paid providers, document data flows/costs, validate opt-in authentication, cancellation and graceful fallback |
| 5. Global Connect expansion | Planned | Validate cross-device call reliability and echo/interruption; investigate installable browser and self-hosted real-time conferencing if needed |
| 6. Supervised PC control | Experimental | Independent safety tests, robust confirmation and refusal behavior; keep computer control unavailable through Global Connect |

## Architecture decisions

- Build on the existing browser-based connection rather than tying the product to a phone vendor or messaging platform.
- Use `--connect` and `-Connect` for Global Connect; retain the existing phone flags and pairing storage as compatibility aliases.
- Do not commit plans as shipped capabilities. Each new provider must have a tested readiness check, failure recovery and documented privacy behavior.
- Preserve existing upstream licensing, attribution and the independent project history.
- Run automated checks on GitHub-hosted runners. Use real Windows hardware and authorized media for realistic end-to-end validation.
