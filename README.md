<p align="center">
  <img src="docs/media/antitype-windows.svg" alt="Antitype Windows — Your AI. Your hardware. Your choices." width="100%">
</p>

# Antitype Windows

**A modular, Windows-first AI clone. Make it yours with guided voice recording, a selfie or photo, personality and memory — all from the local browser.**

Choose how and where each part runs. Start with a free local conversation, set up an authorized cloned voice and animated face in the app, or connect to your assistant remotely using **Global Connect**. Hosted providers and hybrid configurations are part of the roadmap.

> **Development status:** the local Windows version is active and usable on the reference NVIDIA RTX 3060 (12 GB). The hosted Windows prototype has not completed an end-to-end run. The unified provider profile screen is a design goal, not an available feature yet.

[Quick start](#quick-start) · [Capabilities](#capabilities) · [Architecture](#modular-architecture) · [Roadmap](docs/ROADMAP.md) · [Developer guide](docs/PROJECT_GUIDE.md)

## Choose your deployment profile

| | Free local | Free-tier cloud | Premium cloud |
|---|---|---|---|
| **Where inference runs** | Your Windows PC | Configurable hosted free-tier provider(s) | Configurable paid hosted provider(s) |
| **Recurring AI API cost** | None for local inference | Subject to availability, limits and provider terms | Usage or subscription fees may apply |
| **Internet** | Initial downloads; optional remote connectivity | Required for hosted modules | Required for hosted modules |
| **Privacy** | Models and conversation operate on the PC | Only explicitly selected modules send data | Only explicitly selected modules send data |
| **Status** | **Available** | **Planned** | **Experimental cloud port; unified profile planned** |

The local profile is the default. A future hybrid configuration can keep sensitive modules on-device while opting into specific hosted capabilities. Free-tier services are never assumed to be unlimited or guaranteed.

## Capabilities

| Module | Available today | Next |
|---|---|---|
| Conversation | Local Ollama/Qwen3, streaming text and interruptible speech | Provider interface, faster opening replies and more model choices |
| Speech recognition | Whisper Small; optional Sherpa live captions | Tune live conversation and echo handling with real microphones |
| Voice | Windows SAPI, Flite, Kokoro, Qwen voice cloning or text only; guided reference recording, playback and confirmation | Real authorized voice validation and quality/latency controls |
| Avatar | Animated robot or optional local talking face; built-in selfie or picture capture | Validate real photos, lip sync and voice/face performance |
| Personality and memory | Private local persona and saved memory | Reduce invented details; improve memory controls and visibility |
| Global Connect | Paired HTTPS browser calling and authorized clone enrollment over private Tailscale | Real-device tests, installable browser experience and optional transport adapters |
| Computer control | Experimental, command line, disabled by default; confirmation required | Reliability and safety testing before any broader interaction |
| Filming | Watch-only stage for OBS | End-to-end OBS and lip-sync validation |
| Installation | Double-click installer, tray extras and updater | Finish manual tray checks and improve onboarding |

Modules are optional where indicated. Do not enable computer control for an unattended or remote caller.

## Quick start

1. Download the repository ZIP from **Code → Download ZIP**, extract it on your Windows PC, then double-click `Antitype.cmd`.
2. Follow the setup prompts. The installer stages Python 3.12, Ollama and missing models; a first install requires internet access and several GB of space.
3. Open Antitype from the system tray. Select a voice and optional extras, then start talking or typing in the browser.
4. Click **Set up my clone** to read a guided voice passage, review the recording and exact words, and take a selfie or choose a photo. Save each sample only after confirming permission. Enable the optional Qwen voice and Lifelike face in the tray (install if needed); restart to apply replacements.

You can also install and start from PowerShell:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-local-windows.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Preload
```

The local page is at `http://127.0.0.1:8790`.

- **[Easy start](docs/EASY_START.md)** — installation, tray, updates.
- **[Local setup](LOCAL.md)** — profiles, settings and troubleshooting.
- **[Personal voice and face](docs/EASY_START.md#make-it-your-clone)** — guided browser enrollment; see [voice settings](LOCAL.md#2-enable-cuda-voice-cloning) and [face settings](FACE_LOCAL.md) for manual setup.
- **[Global Connect](PHONE.md)** — use your other devices for calls, voice sample recording and selfie capture.

## Modular architecture

The goal is to separate the conversation loop from its interchangeable providers. Every local component that can run on the PC should be able to do so without a hosted AI service.

```mermaid
flowchart LR
    UI["Local browser / Global Connect"] --> STT["Speech input / captions"]
    STT --> CORE["Conversation engine"]
    CORE <--> MEM["Local personality & memory"]
    CORE --> BRAIN["Language model provider"]
    BRAIN --> CORE
    CORE --> VOICE["Voice provider"]
    VOICE --> FACE["Avatar / audio output"]
    FACE --> UI
    CORE -. "Future gated integration" .-> HANDS["Optional confirmed PC control"]
```

Local components are implemented in `antitype_local/`; the existing hosted prototype is in `antitype/`. Cross-profile provider interfaces, unified configuration and plug-in lifecycle are roadmap items.

<p align="center">
  <img src="docs/media/module-selector.svg" alt="Proposed modular controls: deployment profile, speech, model, voice, avatar, Global Connect, and computer control" width="100%">
</p>

*Illustrative concept for the future module selector, not a screenshot of the current release. Current options are available through tray menus, configuration and launch flags.*

## Performance and validation

Reference hardware: Windows, NVIDIA RTX 3060 (12 GB VRAM), Intel Core i7-12700.

| Measured capability | Results reported on the reference PC |
|---|---|
| Warm streamed response (Kokoro) | ~3.1–3.8 s after end of speech in later runs; earlier run ~2.2 s |
| Warm cloned voice response | ~3.2–4.9 s after end of speech using a synthetic reference recording |
| Local talking face with Kokoro | 62 frames/s in a measured test, above 25 frames/s playback target |
| Automated Windows checks | PR checks, browser integration, installer/recovery and network-blocked local smoke tests |

See [validation and methods](VALIDATION_WINDOWS.md) for test details. Actual performance depends on models, hardware and workload. Real microphones, a person's authorized voice and photo, real remote calls, OBS, and fully offline runs of every optional model remain to be validated. Not all tests use real models.

## Privacy and safety

- The primary profile runs locally, with conversation memory stored outside GitHub.
- Global Connect is disabled by default. It requires the owner's private Tailscale connection and a device pairing code; training requires a separate temporary host-issued code. It does not expose computer control.
- Experimental desktop control must be explicitly enabled and supervised. Read [HANDS_WINDOWS.md](HANDS_WINDOWS.md).
- Only use voices and images you own or have permission to use. Never commit photos, recordings, transcripts, private enrollment files, memories, private machine names, model files, credentials or keys.
- The local page is not a hardened multi-user server; other local programs may access it. The hosted prototype requires separate security and validation before use.

## Development

- [Roadmap and profiles](docs/ROADMAP.md)
- [Maintainer project guide](docs/PROJECT_GUIDE.md)
- [Cloud Windows prototype](WINDOWS.md)
- [Windows validation](VALIDATION_WINDOWS.md)
- [Optional module manifests](components/README.md)

Changes should be made on a branch, tested on GitHub's hosted Windows runners and reviewed before merging. Never use a personal computer as a runner for this public repository.

## Credits and license

Antitype Windows builds on the original open-source [antitype project by Dominik Braun](https://github.com/dominikbraun/antitype). This fork focuses on an independent Windows-first modular user experience while preserving the upstream history and license. The project is licensed under [Apache 2.0](LICENSE). Optional models and libraries have their own licensing requirements; review the relevant guides before redistribution.
