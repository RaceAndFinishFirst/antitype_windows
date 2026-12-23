<p align="center">
  <img src="docs/media/antitype-windows.svg" alt="Antitype Windows — Your AI. Your hardware. Your choices." width="100%">
</p>

# Antitype Windows

**A modular, Windows-first AI clone you can talk to, personalize and connect with from any supported browser. Your AI. Your hardware. Your choices.**

Run the active local profile on your Windows PC with no recurring AI API fees. Build your clone with guided voice recording, a selfie or uploaded portrait, and private personality and memory. **Global Connect** extends both conversation and clone setup to your phone, tablet or another computer over a private Tailscale connection. The roadmap adds interchangeable providers, free-tier and premium cloud options, and hybrid configurations.

> **Development status:** the local Windows version is active and usable on the reference NVIDIA RTX 3060 (12 GB). The hosted Windows prototype has not completed an end-to-end run. The local module selector is implemented; free-tier, premium and hybrid cloud profiles are planned.

[Quick start](#quick-start) · [Global Connect](#global-connect) · [Capabilities](#capabilities) · [Architecture](#modular-architecture) · [Roadmap](docs/ROADMAP.md) · [Developer guide](docs/PROJECT_GUIDE.md)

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
| Conversation | Local Ollama/Qwen3, streaming text, estimated word-by-word reveal timed to audio, and interruptible speech | Provider interface, faster opening replies and more model choices |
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
4. Click **Modules & settings** to choose installed local models, voices, live captions and avatar rendering options. Save for next start and restart using the tray.
5. Click **Set up my clone** to read a guided voice passage, review the recording and exact words, and take a selfie or choose a photo. Save each sample only after confirming permission. Enable the optional Qwen voice and Lifelike face in the tray (install if needed); restart to apply replacements.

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

## Global Connect

Use a phone, tablet or computer as the microphone, camera and speaker for your Windows-hosted clone. No dedicated mobile app is required; your models continue running on the PC.

- **Talk from another device:** enable Global Connect on the Windows host, connect both devices to your private Tailscale network, and pair the remote browser using the host-issued pairing code.
- **Train from another device:** on the host, open **Set up my clone → Generate training code**. On the paired browser, choose **Set up my clone**, enter the separate one-time training code and unlock.
- **Capture your voice:** choose a standard 8–12 second passage or extended 18–25 second reference, listen back, confirm the exact words and save. The previous browser-enrolled voice can be restored.
- **Capture your face:** take a front-facing selfie or upload a portrait, review it, confirm permission and save.
- **Apply your clone:** enable the optional Qwen voice and lifelike face on the Windows tray and restart Antitype to load the references.

The temporary training grant expires after ten minutes and can be revoked. Only explicitly saved references are transferred to the Windows host via private HTTPS; they remain in the local Antitype data folder, not GitHub or a hosted AI provider. Remote computer control is not available.

[Set up Global Connect](PHONE.md) · [Remote voice and portrait training](PHONE.md#train-your-clone-from-another-device)

## Module selector

Open **Modules & settings** on the Windows host browser, or on Global Connect with a separate host-issued module settings code. Select installed local providers and independently tune response length, context, model retention, speech chunk length, Whisper CPU threads, hands-free pause, and avatar rendering resolution and GPU load. The selector shows active settings, pending changes, sample readiness, and shortcuts to enrollment and memory. Selections are saved for the next start so a conversation is never interrupted by an engine change.

The free local profile is available now; free-tier cloud, premium cloud and hybrid profiles are shown as planned. Global Connect remains opt-in via the Windows tray, and experimental computer control stays outside the selector. See [module selector setup](docs/EASY_START.md#choose-your-modules).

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

Local components are implemented in `antitype_local/`; the existing hosted prototype is in `antitype/`. The local module selector stages validated settings; cross-profile provider interfaces and plug-in lifecycle are roadmap items.

<p align="center">
  <img src="docs/media/module-selector.svg" alt="Proposed modular controls: deployment profile, speech, model, voice, avatar, Global Connect, and computer control" width="100%">
</p>

*Original design concept, not a screenshot. The implemented local module selector is available in the browser; hosted profiles and additional adapters remain planned.*

## Performance and validation

Reference hardware: Windows, NVIDIA RTX 3060 (12 GB VRAM), Intel Core i7-12700.

| Measured capability | Results reported on the reference PC |
|---|---|
| Warm streamed response (Kokoro) | ~3.1–3.8 s after end of speech in later runs; earlier run ~2.2 s |
| Warm cloned voice response | ~3.2–4.9 s after end of speech using a synthetic reference recording |
| Local talking face with Kokoro | 62 frames/s in a measured test, above 25 frames/s playback target |
| Automated Windows checks | PR checks, browser integration, installer/recovery and network-blocked local smoke tests |

See [validation and methods](VALIDATION_WINDOWS.md) for test details. Actual performance depends on models, hardware and workload. Successful remote voice and portrait enrollment on an Android phone has been user-reported; actual clone quality, remote call performance, OBS, and fully offline runs of every optional model still need systematic validation. Not all tests use real models.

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

Antitype Windows builds on the original open-source [antitype project by Dominik Braun](https://github.com/dominikbraun/antitype). This fork focuses on an independent Windows-first modular user experience while preserving the upstream history and license. The fork retains the same [Apache License 2.0](LICENSE) as the upstream project. Redistribution must preserve applicable copyright and attribution notices, include the license, and identify modified files as required by the license. Optional models, weights and libraries may have separate licensing and commercial-use restrictions; review their individual terms before bundling or redistribution. An Apache 2.0 license on the application does not automatically cover its optional dependencies.
