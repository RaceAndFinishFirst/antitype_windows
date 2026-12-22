# Antitype Local — phases 1–4

An independent, offline-first Windows runtime for a PC with an RTX 3060 12 GiB. The original Apple/LiveKit/Anthropic/Anam runtime remains unchanged. Replies are spoken while they are being written and can be interrupted, and hands-free mode takes turns by itself. The assistant page has no desktop-control tools or webcam access. A separate, experimental computer-control command is off by default; see [HANDS_WINDOWS.md](HANDS_WINDOWS.md).

## What is included

- Phase 1: isolated Windows installer, optional CUDA PyTorch/Qwen voice cloning, CUDA kernel/VRAM diagnostic, and no MLX/Quartz dependency.
- Phase 2: loopback Ollama with Qwen3 4B, capped context and reply lengths, no API keys, one model at a time. The PowerShell launcher starts a dedicated Ollama process with `OLLAMA_NO_CLOUD=1` on port 11435.
- Phase 3: browser microphone capture to mono PCM16 WAV, faster-whisper Small on CPU INT8, optional incremental English Sherpa-ONNX previews, the last few turns in RAM, optional personality and saved memory (see section 3), Windows SAPI/Flite or optional Kokoro CPU and Qwen3-TTS CUDA voices. Text mode works if speech synthesis fails. A reply can be interrupted at any point; see [Live conversation](#live-conversation).
- Phase 4: original procedural 3D WebGL robot avatar with listening/thinking/speaking expressions, smoothed amplitude-and-spectrum-driven mouth motion, reduced-motion support, CSS fallback, and no external assets. This is lightweight animation, not photorealistic face cloning or phoneme-level lip sync.

## 1. Install on Windows

The easy way is to double-click `Antitype.cmd`, which installs everything and adds a tray icon: see [Easy start](docs/EASY_START.md). The PowerShell steps below do the same by hand, with more control.

Prerequisites: Python 3.12 (64-bit), a current NVIDIA driver, Ollama for Windows from <https://ollama.com/download/windows>, and a modern Chromium-based browser. Internet is needed for first-time packages and model downloads only. Several GB of storage will be required. The launcher starts its **own** Ollama server with cloud features disabled; it does not stop or modify your existing Ollama application.

Open PowerShell in the repo folder. Start with the lightweight system-voice environment. This already supports local intelligence, speech recognition, speech synthesis, and the animated avatar without needing Qwen TTS or any API key.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-local-windows.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1
```

The installation creates `.venv-local`, installs CPU transcription dependencies, downloads Whisper Small, and pulls Qwen3 4B Instruct through Ollama. The launcher opens `http://127.0.0.1:8790` and starts a cloud-disabled Ollama instance on port 11435. Press Ctrl+C to stop the assistant and its dedicated Ollama process. Do not expose either port to the internet or network. If a port is already in use, stop only the previous Antitype local session or change the configured ports; the launcher refuses to take over another process.

If Ollama was missing when setup ran, install it, open a new PowerShell, and rerun setup. If remote model downloads are restricted, perform setup from a connected machine. `-SkipPrefetch` and `-SkipOllamaPull` are available for an already-populated cache. No credentials or `.env` file are required.

If the package index is unavailable but you already have a local Ollama model, you can validate and run text-only mode without third-party Python packages. Select the installed model explicitly (the default remains Qwen3 4B):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-local-windows.ps1 -TextOnly -SkipOllamaPull
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Smoke -Voice off -Model qwen2.5:3b
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Voice off -Model qwen2.5:3b
```

The `-Smoke` option starts its own cloud-disabled Ollama process, runs one real text turn, reports the result and timings as JSON, and stops that process. It checks that the model returns the expected short answer, rather than simply accepting a nonempty output. Use `-Voice system`, `-Voice flite`, or `-Voice qwen` to additionally require successful WAV synthesis. `-NoBrowser` starts the normal server without automatically opening a browser. `-TextOnly` does not install or prefetch Whisper/Qwen TTS; rerun normal setup to enable microphone/voice features. Test the Windows system voice independently with `.\.venv-local\Scripts\python.exe -m antitype_local test-voice --provider system`.

### Start model initialization immediately (optional)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Voice flite -Preload
```

`-Preload` starts a single background, empty local Ollama chat request using the same model and context settings as a normal turn. It does not send a prompt or create conversation history. The dashboard opens while weights load, and displays measured warm-up state/time separately from actual GPU residency. CPU transcription can proceed during the load; a first answer waits only for any remaining warm-up time. Warm-up does not make the actual GPU loading cost disappear or guarantee a faster model-generated answer. It is skipped when model retention is disabled or CUDA Qwen cloning is selected, to leave GPU memory for TTS. Current default retention is 120 seconds; after the model expires, another cold load may be needed. The switch is opt-in (or set `preload_brain=true` in `[brain]`).

### Optional basic local voice and synthetic speech test

If Windows SAPI is unavailable, `-Voice flite` uses the `flite` filter of an installed FFmpeg build to synthesize a basic English voice on CPU. It requires no additional model download or cloud calls, but it is not a realistic or cloned voice. The default remains system voice; explicitly select Flite when needed. The filter reads a fixed temporary text file rather than interpolating model output into a shell command or filter graph.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Smoke -Voice flite -SyntheticAudio
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Voice flite
```

`-SyntheticAudio` uses a locally generated test phrase to exercise actual Whisper, local Ollama, and selected audio synthesis. It neither records the microphone nor verifies the browser/avatar. The normal launch opens the local dashboard; use its microphone button for an interactive validation.

### Live status while a turn runs

The dashboard's GPU memory meter samples NVIDIA GPU 0 with `nvidia-smi` (total device usage, including other applications) and checks model residency through local Ollama. The activity indicator shows the current stage and elapsed time while transcription, inference or audio generation is underway. It is deliberately indeterminate: Ollama does not expose an accurate model-loading or generation completion percentage to this runtime. If GPU or model telemetry is unavailable, the dashboard labels it as such rather than reporting fabricated progress. Telemetry is read-only, launch-token protected, cached, and uses short probe timeouts; no conversation or audio data is included.

Typed chat, spoken replies, and the procedural avatar do not require a microphone or webcam. A microphone is necessary only to validate physical voice input; high-quality cloning can use a separate authorized reference recording.

Antitype's local profile is English-only: Faster-Whisper is given `language="en"` and `task="transcribe"` explicitly, avoiding automatic language detection. The assistant is instructed to answer in English, Windows SAPI selects an enabled English voice, Flite uses its English voice, and optional Qwen voice cloning requests English synthesis. This uses the existing multilingual Whisper weights without requiring an additional download.

### Live conversation

- **Faster replies.** The answer is spoken piece by piece while the model is still writing it. A long first sentence is split so that speech starts early, very short sentences are spoken together, and no piece is longer than `max_chunk_chars`. That way each piece should be ready before the last one has been heard. This works with `-Voice qwen` too, unless `release_after_turn` is on.
- **Interrupting.** Press **Interrupt**, send a new message, press **Record voice**, or just start talking in hands-free mode. Sound stops at once and Ollama stops generating. The voice finishes the one piece it is working on in the background. The conversation history keeps only the part of the answer you heard.
- **Hands-free.** Tick **Hands-free** to keep the microphone open. Speech starts a recording and a pause of `end_silence_ms` (700 by default, in `[speech]`) sends it. If you carry on before the reply starts, both parts are sent as one question. Speech is found by loudness alone, so a loud sudden noise can count as speech. Interrupting a spoken reply needs louder, longer speech, to keep the speakers from interrupting it; headphones work best.
- **Warm start.** `-Preload` now also loads Whisper and the Kokoro or Qwen voice.

**Model choice.** The default is `qwen3:4b-instruct` (2.5 GB), which answers directly. Ollama's plain `qwen3:4b`, the earlier default, is the Thinking-2507 build: it always writes hidden reasoning first, and nothing can be spoken until that is done. If you installed Antitype before this change, run `ollama pull qwen3:4b-instruct` once. `-Model qwen3:4b` still selects the old one, and `tests/benchmark_conversation.py` compares models on your PC.

The page uses `POST /api/turn/stream`, which returns one JSON event per line, and `POST /api/interrupt`. `/api/turn` still returns a whole reply at once, for scripts.

### Live transcription while recording

Click **Record voice** to start capture explicitly. A provisional caption appears while you speak: after the initial audio buffer, the browser sends bounded, growing PCM16 snapshots to the local Whisper recognizer and schedules another preview about three seconds after the previous one completes. Captions may revise earlier words. Stopping releases the microphone, waits for any outstanding preview, and submits the complete recording for the authoritative transcript and assistant reply. Preview requests never send text to Ollama, generate speech, or alter the conversation. Automatic language detection remains disabled.

By default this is rolling snapshot transcription, not native streaming ASR; the first caption can be delayed by a cold model load, and longer recordings repeat more work. No additional model or cloud service is required. An older server without the preview endpoint still supports final transcription. A preview has a 30-second network deadline; only an explicit server busy (HTTP 409) rejection permits retry of the final recording. If still rejected after the bounded retry window, the dashboard offers Retry or Discard for up to two minutes, holding only that rejected WAV in page memory. Ambiguous network errors are never automatically retried.

### Optional incremental captions and natural English voices

After the base installation is ready, stop the previous Antitype session before adding packages. A single explicit setup adds both optional CPU providers without reinstalling the base or pulling Ollama again:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-local-windows.ps1 -OptionalOnly -WithKokoro -WithSherpa
.\.venv-local\Scripts\python.exe -m antitype_local test-voice --provider kokoro
```

This installs the pinned Windows sherpa-onnx package, downloads about 350 MB of Kokoro archive plus about 73 MB of Sherpa weights, verifies the archive and ONNX hashes before promotion, and checks the staged assets. The cached archive and model downloads remain in ignored `data/`; sufficient additional disk space is required for extraction and caching. If setup is interrupted, rerun the same command; partial downloads are retained, and existing models are never overwritten. `-OptionalOnly -WithKokoro` or `-OptionalOnly -WithSherpa` installs one provider. Explicit standalone voice validation is required before relying on the optional Kokoro provider, and actual native Sherpa inference should be benchmarked using the documented offline harness.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Voice kokoro -Preview sherpa -Preload
```

Kokoro speaks using a built-in English preset, without a reference recording. Sherpa maintains one incremental local CPU recognizer per recording and decodes only verified appended PCM samples from each authenticated snapshot. The final Whisper transcription remains authoritative. The faster preview cadence and bounded session identifiers keep hypotheses separate across utterances. These providers are optional. Both have run with their real models on the target PC, using recorded speech; see `VALIDATION_WINDOWS.md`. Without the optional dependencies, continue using `-Voice flite -Preview whisper -Preload`. See `KOKORO_LOCAL.md`, `SHERPA_PREVIEW.md`, and the earlier `LIVE_TRANSCRIPTION_PLAN.md` / `VOICE_PROVIDER_PLAN.md` for model and licensing notes.

## 2. Enable CUDA voice cloning

Once the basic system voice works, install matched NVIDIA CUDA 12.8 PyTorch and Qwen packages into the same local environment:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-local-windows.ps1 -WithQwen
.\.venv-local\Scripts\python.exe -m antitype_local gpu-check
```

Record 8-12 seconds of clear speech, of yourself or of someone who agreed to it, as a mono 16-bit PCM WAV. Save it as `%LOCALAPPDATA%\Antitype\voice_ref.wav`, and its exact words as `voice_ref.txt` in the same folder. Paste `%LOCALAPPDATA%` into the File Explorer address bar and create the `Antitype` folder if it isn't there. OneDrive does not copy that folder. The older place, `data\voice_ref.wav` and `data\voice_ref.txt`, still works when the new one does not hold both files, but if the project is inside OneDrive the recording is copied to the cloud. Never commit these files. The recording is used only on your computer.

```powershell
.\.venv-local\Scripts\python.exe -m antitype_local test-voice
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Voice qwen -Preload
```

The test writes a new timestamped `data/local-voice-test-*.wav` (or an explicit, unused `--out` path) and reports actual time and real-time factor. The system voice (`-Voice system`) and Flite (`-Voice flite`) are low-memory alternatives; `-Voice off` disables spoken replies. 

The voice runs through [faster-qwen3-tts](https://github.com/andimarafioti/faster-qwen3-tts), a third-party MIT package that runs the official Qwen model with CUDA graphs. On the RTX 3060 it speaks about twice as fast as real time, where the official package was about half as fast as real time. Setup removes the older `qwen-tts` package, because both use the same folder.

The voice and `qwen3:4b-instruct` stay loaded together and use about 7 GB of the 12 GB, desktop included. Set `release_after_turn = true` under `[voice]` on a smaller card, or if you use a larger model or computer control, whose vision model needs most of the card. Then the two take turns in memory, and every reply is many seconds slower. If too little video memory is free, the reply still appears as text with a warning. `tests/hardware_qwen_voice.py` measures speed, memory and similarity on your PC; results are in `VALIDATION_WINDOWS.md`.

## 3. Personality and saved memory

Open **Personality and memory** under the conversation. Everything here is saved in `%LOCALAPPDATA%\Antitype`, outside the project folder, because the project may be in a folder that OneDrive or a similar service copies to the cloud. The page shows the exact location. Every copy of Antitype you run under your Windows account shares it, and deleting the project does not delete it. Neither file is encrypted, so anyone who can use your Windows account can read them. While Antitype is running, any other program or Windows account on this PC can also open its page and read or change them.

**Personality** makes the assistant speak as you. Fill in your name, facts about you (one per line) and how you talk, then save. To get a first draft of "How I talk", paste some of your own writing and press **Describe my style**. The local model writes the description for you to edit, and the samples are not saved. The result is `persona.md` in that folder, which you can also edit by hand; restart Antitype afterwards. The model also gets a few fixed example exchanges, which keep it from inventing details about you better than rules do. It can still make some up. Clearing every field and saving returns to the standard assistant. This is separate from the cloud version's `data/persona.md` in the project.

**Saved memory** is on by default and lives in `memory.json` in that folder:

- **Notes** are things you ask it to keep. Say or type "Remember that my sister visits in May", or add one on the page. It holds up to 50 notes of 200 characters. In hands-free mode anyone it hears can add one, including a visitor or a TV, so the page shows each new note with an **Undo** button.
- **Past conversations** are the last 200 exchanges, each side shortened to 240 characters. For an interrupted reply, only the part you heard is saved. A later question brings back up to two exchanges that share words with it. Only your side is used, so the clone does not build on its own earlier mistakes. It matches words, not meaning, so a question phrased very differently may find nothing.

You can remove single items or erase everything on the page. Untick **Remember between conversations** to stop both saving and using memory; what was saved stays until you erase it. **Clear** at the top of the conversation only starts a new chat and does not erase saved memory. After removing something from memory, press **Clear** too, because the current chat still contains it. Past conversations that mention it are separate items.

Saved text is given to the model as background information that it must not take instructions from. A small model can still be misled, so remove notes you do not recognize. Saved memory must never start or change a computer-control task.

The model's context is 2,048 tokens and includes room for its reply. Personality text is capped at about 1,500 characters and memory at 800 characters per question, with the most relevant notes chosen first. When space runs short, the oldest turns of the current chat are left out.

## 4. Local model and security settings

`antitype-local.toml` is independent of `antitype.toml`. The profile allows a locally installed 4B/8B model, but defaults to `qwen3:4b-instruct`, a 2,048-token context and 128 nominal reply tokens. With a reasoning Qwen3 model such as `qwen3:4b`, the Ollama template emits thinking as plain text when thinking is disabled. Antitype requests separated thinking for that model family, adds up to 640 bounded generation tokens for its reasoning, discards the separate thinking field, and fails rather than speaking a truncated answer if the generation limit is reached. Other models retain the nominal reply-token limit. All returned answers remain capped at 800 characters. The endpoint must be an explicit HTTP loopback address. The launcher sets Ollama's official `OLLAMA_NO_CLOUD=1` environment flag; the client also rejects remote-model metadata, disables proxies and redirects, and never submits to a cloud endpoint. If running the Python server directly, manually start a trusted Ollama server with cloud disabled at the configured loopback URL. Do not connect a proxy or unofficial Ollama-compatible server that forwards prompts externally.

Model download is explicit: `python -m antitype_local prefetch` downloads Whisper, `prefetch --qwen` also downloads Qwen. The default Whisper, Qwen, Kokoro and Sherpa models are fixed versions and their large files are checked by SHA-256 when downloaded; a different `whisper_repo` or `qwen_repo` is not checked. The assistant sets Hub/Transformers offline flags for inference and loads weights from local directories; it does not auto-download models. For strict air-gapped operation, install and prefetch first, then disconnect networking while keeping loopback active. Use `ollama ps` while the model is generating to inspect model placement; GPU use is selected by Ollama, not forced to fit an unmeasured budget.

The HTTP server binds only to 127.0.0.1, and on Windows no other program can listen on its port at the same time. Starting with `-Phone` adds a second loopback server that your own iPhone can reach through Tailscale; see [PHONE.md](PHONE.md). It rejects unexpected Host and Origin headers, requires a random per-launch token for POSTs, forbids third-party scripts, and limits message lengths and recording size. It never stores recordings. Conversation text is stored only in the saved memory file described in section 3, which you can switch off; Windows SAPI uses a private temporary file for speech output and then removes it. Other local programs with access to your computer may still access local data. Desktop control, photos, cloud endpoints and browser camera access are disabled. This is not a hardened multi-user server.

## 5. Verification and remaining tests

```powershell
python -m unittest discover -s tests -p test_local_runtime.py -v
python -m unittest discover -s tests -p test_live_transcription.py -v
python -m unittest discover -s tests -p test_preload_runtime.py -v
python -m unittest discover -s tests -p test_streaming_integration.py -v
python -m unittest discover -s tests -p test_sherpa_preview.py -v
python -m unittest discover -s tests -p test_kokoro.py -v
python -m unittest discover -s tests -p test_optional_setup.py -v
python -m unittest discover -s tests -p test_personal.py -v
python -m unittest discover -s tests -p test_live_conversation.py -v
python -m compileall -q antitype_local
node --test tests/test_live_captions_web.js tests/test_avatar_web.js
```

Automated checks use mocked model backends to exercise text/voice pipeline behavior, offline model paths, loopback safeguards, request validation, serialized inference and history. JavaScript syntax is checked separately. These tests do **not** prove live NVIDIA inference, an installed Windows speech engine, microphone permission handling or WebGL rendering. A browser smoke test is included in `tests/browser_local_smoke.py` (optional Playwright + installed Chromium) and uses synthetic microphone audio. `tests/browser_hands_free.py` does the same for hands-free mode and interruption. The target Windows PC has passed real CUDA-backed tests for Qwen2.5 3B and Qwen3 4B, and an actual Whisper-to-Qwen3-to-Flite synthetic speech turn. The full dashboard has also passed in headless Chrome with a recorded question, Kokoro and Sherpa. Qwen TTS, Windows SAPI, physical microphone, speaker and network-disconnected gates remain open. See `VALIDATION_WINDOWS.md` for the hardware evidence, performance measurements and blockers.

On the target Windows PC:

1. Launch with the system voice and submit a typed question. Check that Ollama reports a local model.
2. Click Record voice, speak, check the provisional caption, stop recording and verify the final transcript, answer and audio. Check Stop speaking and Clear.
3. Confirm avatar mouth movement follows audio, and the lightweight rendering maintains a stable framerate.
4. Disconnect internet (not loopback) after installation and repeat the conversation.
5. Install Qwen cloning optionally and run the CUDA/voice tests. Note peak VRAM with `nvidia-smi`, first response latency and voice quality. Try a larger model only after benchmarks.

## Reference documentation

- Ollama local-only configuration: <https://docs.ollama.com/faq>
- PyTorch CUDA wheels: <https://pytorch.org/get-started/previous-versions/>
- Qwen3-TTS: <https://github.com/QwenLM/Qwen3-TTS>
- Faster-Whisper: <https://github.com/SYSTRAN/faster-whisper>
