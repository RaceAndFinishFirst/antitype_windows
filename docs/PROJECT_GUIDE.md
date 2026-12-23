# Project guide

Read this first if you are picking the project up. It covers the Windows-first modular implementation in this fork, as of December 22, 2026. See the [roadmap](ROADMAP.md) for the proposed provider profiles and unified controls.

## Windows implementations and target profiles

This repository is a public fork of [dominikbraun/antitype](https://github.com/dominikbraun/antitype), focused on a modular Windows implementation. The free local implementation is the active baseline. Free-tier cloud, premium cloud and hybrid provider profiles are planned; the existing cloud Windows prototype is not yet fully validated. See the [roadmap](ROADMAP.md).

| | Local Windows (active) | Cloud Windows (experimental) |
|---|---|---|
| Code | `antitype_local/` | `antitype/` |
| Settings | `antitype-local.toml` | `antitype.toml`, `[windows.*]` sections, and `.env` |
| Python environment | `.venv-local` | `.venv` |
| Brain | Qwen3 4B Instruct through Ollama | Claude API |
| Speech to text | Whisper Small on the CPU, with optional Sherpa live captions | Whisper Small on the CPU |
| Voice | Windows voice, Flite, Kokoro, or a Qwen3 clone of an authorized voice | Qwen3 clone of an authorized voice on the GPU |
| Avatar | Animated robot, or optional [talking face](../FACE_LOCAL.md) made from a photo | Hosted Anam avatar |
| Personality and memory | Set on the page, saved in `%LOCALAPPDATA%\Antitype` | `data/persona.md`, no saved memory |
| Conversation | Streaming, interruptible, audio-timed word reveal, optional hands-free and Global Connect | Live call through LiveKit |
| Computer control | Experimental, off by default | Written, off by default, never run end to end |
| Accounts needed | None for local inference; optional Tailscale for Global Connect | LiveKit, Anam and Anthropic |
| Status | Works on the test PC, with the open items below | Installer and code written, never run end to end |

The cloud prototype shares its code with the preserved upstream runtime. A change in `antitype/` can affect both, so retain and test the shared compatibility paths.

## Install and run the local version

Double-click `Antitype.cmd`. It installs what is missing, continues interrupted downloads, and runs Antitype from a tray icon with voices, extras and updates. See [Easy start](EASY_START.md). The code is in `antitype_local/launcher/`, and optional extras are described by files in [`components/`](../components/README.md).

To do it by hand instead:

You need 64-bit Python 3.12, a current NVIDIA driver, [Ollama for Windows](https://ollama.com/download/windows) and a Chromium-based browser. The local inference profile needs internet for the first install; optional Global Connect requires network connectivity. Run these in PowerShell from the repository folder:

```powershell
# First install: Whisper Small and Qwen3 4B Instruct, several GB in total
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-local-windows.ps1

# Optional: the Kokoro voice and Sherpa captions, about 420 MB
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-local-windows.ps1 -OptionalOnly -WithKokoro -WithSherpa

# Run with everything on
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Voice kokoro -Preview sherpa -Preload
```

The app opens at `http://127.0.0.1:8790`. Click **Modules & settings** to configure installed local providers and performance settings for the next start; see [the module selector](EASY_START.md#choose-your-modules). Click **Set up my clone** to record an authorized reference voice and take or choose a portrait; see [Easy start](EASY_START.md#make-it-your-clone). The local enrollment routes require the page token, explicit consent and same-origin POSTs; Global Connect supports the same capture UI only after a paired device unlocks a temporary host-issued training grant, and a separate settings code unlocks validated remote module preferences; see [remote training](../PHONE.md#train-your-clone-from-another-device). Press Ctrl+C to stop it. Without the optional step, use `-Voice system` or `-Voice flite` (Flite needs FFmpeg) and leave out `-Preview sherpa`.

To film the clone with OBS, open the watch-only stage at `/stage`. See [FILMING_WINDOWS.md](../FILMING_WINDOWS.md).

To talk to it from a paired remote browser (including on a phone, tablet or computer with a microphone), use [Global Connect](../PHONE.md).

More detail: [LOCAL.md](../LOCAL.md), [KOKORO_LOCAL.md](../KOKORO_LOCAL.md) and [SHERPA_PREVIEW.md](../SHERPA_PREVIEW.md).

## Install and run the cloud Windows version

You need 64-bit Python 3.12, an NVIDIA driver that supports CUDA 12.8, and paid or trial accounts with LiveKit Cloud, Anam and Anthropic.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-windows.ps1
```

Then:

1. Fill in `.env` with your keys and your own `ANAM_AVATAR_ID`.
2. Add a recording of your own voice as `data/voice_ref.wav`, and its exact words as `data/voice_ref.txt`.
3. Check the setup and start it:

```powershell
.\.venv\Scripts\python.exe -m antitype.cli onboard
.\.venv\Scripts\python.exe -m antitype.cli test-voice
.\.venv\Scripts\python.exe -m antitype.cli spawn --no-hands --task "Talk with me"
```

`--no-hands` is required unless you switch computer control on. Read [HANDS_WINDOWS.md](../HANDS_WINDOWS.md) first. More detail: [WINDOWS.md](../WINDOWS.md).

## What has been tested

On a Windows PC with an RTX 3060 (12 GB), using recorded or synthetic speech in place of a microphone:

- **Local version, full conversation:** passed. With Kokoro, Sherpa and Qwen3 running together, the spoken reply came 9.8 seconds after recording stopped on the first question, and 6.2 seconds once warmed up. That was before replies were streamed.
- **Streamed replies:** passed with Kokoro and `qwen3:4b-instruct`. Speech started about 2.2 seconds after the recording ended once warmed up, and after 5.5 to 7.1 seconds on the first question. Later runs the same day took 3.1 to 3.8 seconds.
- **Voice cloning:** passed with a synthetic voice as the reference. With `qwen3:4b-instruct`, speech started 3.2 to 4.9 seconds after the recording ended once warmed up. Both models fit in video memory together.
- **Lifelike face:** passed with the sample portrait and Kokoro. It rendered 62 frames per second, needs 25, and used about 0.9 GB of video memory. A jump in the head at each nod was fixed, and a second run confirmed it. With the cloned voice it renders every second frame, and replies had no silences inside them.
- **Browser page:** passed in Chrome running without a visible window. The page loaded without errors, the avatar rendered, and it made no requests to outside sites.
- **Sherpa captions:** passed. The first caption appeared after 4.4 seconds, and 2.1 seconds once warmed up. Captions are in capitals without punctuation and can miss a word. Whisper still writes the final text.
- **Kokoro voices:** the four American voices passed. The British voice, `bf_emma`, failed until its language code was corrected to `en-gb-x-rp`.

On GitHub's Windows machines, on every pull request (see [Checks and merging](#checks-and-merging)):

- **The whole app in Chrome:** typing, recording, spoken replies, interrupting, hands-free, clearing, and recovering from a stopped Ollama, with a stand-in for each model.
- **Offline:** a spoken conversation with the real Whisper and the real Windows voice, with Windows Firewall blocking the app. Nothing tried to reach beyond the PC. Ollama was a stand-in, and Kokoro, Sherpa and Qwen voice cloning were not part of it.

[VALIDATION_WINDOWS.md](../VALIDATION_WINDOWS.md) has the measurements and how they were taken.

The cloud Windows version has only passed automated tests with stand-ins for the GPU and cloud services. Its one install attempt stopped while downloading the CUDA packages, on a restricted connection.

## What is still open

Local version:

- Clicking through the tray menu by hand. The installer itself has passed on the RTX 3060 PC, with the lifelike face and the cloned voice.
- Interrupting and hands-free mode with a person talking. They pass in a real browser with simulated speech.
- A real microphone. The test PC did not have one, and hands-free mode needs tuning with one.
- Sound through real speakers.
- Running offline with the real Ollama, Kokoro, Sherpa, Qwen voice cloning or the lifelike face. Whisper, the Windows voice and the app itself have passed offline.
- Windows' built-in voices (`-Voice system`) on the test PC, where they failed in an early restricted session. They work on GitHub's Windows machines.
- The filming stage in OBS itself. It passes in Chromium with stand-ins (`tests/browser_stage.py`).
- Global Connect: a successful Android phone connection and voice/photo enrollment was user-reported on Dec 22, 2026. Real-device call, echo, timing and desktop-device tests remain open.
- Guided clone setup has browser tests using simulated camera and microphone devices, plus a user report of successful real-phone voice and portrait saves. Real voice/face quality still needs validation.
- The [lifelike face](../FACE_LOCAL.md) with a real person's photo, and its lip sync judged by eye and ear.
- Real Qwen clone quality: user reported that the phone-enrolled voice sounds good during longer replies; independently repeat the test after restarts and compare standard vs extended reference length.
- The cloned voice together with computer control on one 12 GB card.

Cloud Windows version:

- Completing `setup-windows.ps1` on a normal connection.
- Voice quality, speed and video memory use on the GPU.
- A first call with real LiveKit, Anam and Anthropic accounts.
- Webcam capture, which is not written for Windows.

Computer control on Windows:

- A first try-out on a real PC. So far it has only run on GitHub's throwaway Windows machines. [HANDS_WINDOWS.md](../HANDS_WINDOWS.md) has the steps.

Shared code:

- The preserved upstream runtime has not been tested on its original target platform; platform-specific tests skip on Windows.

## Finishing the first two product milestones

The local conversation baseline and phone pairing are working. Use the **Diagnostics & quality** panel after real microphone and typed turns to collect numeric-only timing samples. Compare the voice and avatar by ear and eye, check interruption, persistence after a restart, real offline operation, and OBS if needed. Check the active engines and installed options; compare editable performance presets without changing providers. Record repeatable results in VALIDATION_WINDOWS.md only after real hardware testing, without private media or configuration. An automated pass is not a substitute for subjective likeness, a real microphone, or real device testing.

## Checks and merging

[`.github/workflows/checks.yml`](../.github/workflows/checks.yml) runs on every pull request and on every push to `main`. It uses GitHub's own Windows machines to compile the Python code and run the Python and web tests. The tests use stand-ins, so they cannot prove that real voices, models or the GPU work. Test those on an RTX 3060 PC and record the results in `VALIDATION_WINDOWS.md`.

[`.github/workflows/installer.yml`](../.github/workflows/installer.yml) runs when a pull request touches the installer. It does a real install on a GitHub Windows machine, cuts off a download, continues it, starts the app, asks a question, kills it, and updates it.

[`.github/workflows/whole-app.yml`](../.github/workflows/whole-app.yml) uses the local app the way a person does, in a real Chrome with a simulated microphone and the network blocked. It fails if the app, its helper programs or the page try to contact anything beyond the PC. The tests are in `tests/whole_app/`. If you add a feature that people see or hear, add a test there.

The original app's tests, `tests/test_core.py`, need that app's packages, so they run in their own job in `checks.yml`, also on Windows. Platform-specific tests that cannot run on Windows are skipped.

[`.github/workflows/hands-eval.yml`](../.github/workflows/hands-eval.yml) scores local models on computer-control tasks. It runs only when someone starts it by hand.

To make a change:

1. Start a branch from `main` and open a pull request.
2. Wait for the checks to pass.
3. Merge it. Claude merges the pull requests it opens once their checks pass.

GitHub does not enforce this: `main` has no branch protection, so it is a working agreement.

To run the tests yourself on Windows, after the local install:

```powershell
$env:PYTHONPATH = 'tests'
.\.venv-local\Scripts\python.exe -m unittest test_local_runtime test_live_transcription test_live_conversation test_preload_runtime test_streaming_integration test_sherpa_preview test_kokoro test_kokoro_isolation test_optional_setup test_personal test_download_and_port_safety test_face test_windows_profile test_windows_hands test_phone test_stage test_launcher
node --test tests/test_live_captions_web.js tests/test_avatar_web.js tests/test_face_web.js tests/test_stage_web.js
```

To run the whole-app tests, with Google Chrome installed (they take about two minutes):

```powershell
.\.venv-local\Scripts\python.exe -m pip install -r tests/whole_app/requirements.txt
.\.venv-local\Scripts\python.exe -m unittest discover -s tests/whole_app -v
```

On your own PC these check the app's Python code and the page for outside contact. The firewall check, which also covers native libraries and helper programs, runs only on GitHub.

If you change `pyproject.toml`, run `uv lock` and commit `uv.lock` too, or dependency installation with `uv sync --locked` will fail.

## Pinned downloads

The local installer only accepts the exact files that were chosen for it:

- **Python packages:** `requirements-local*.lock.txt` list exact versions with SHA-256 hashes, for 64-bit Windows and Python 3.12. A few packages come as source and are built while they install. The tools for that, such as `setuptools`, are the exception: pip fetches their newest version from PyPI without a hash.
- **Models:** the Whisper and Qwen voice pins are in `antitype_local/pinned_models.py`, Kokoro's in `optional_models.py` and Sherpa's in `streaming_stt.py`. Ollama checks its own downloads. When `Antitype.cmd` installs Python or Ollama itself, Windows' `winget` checks the installer's published SHA-256 first. The lifelike face's models are pinned in `antitype_local/face_worker.py`, by the hash of the list of files that comes with them.

After changing a `requirements-local*.txt` file, rebuild the lock files with [uv](https://docs.astral.sh/uv/), Qwen first so that the first three agree. `transformers` is held at 5.15.1, because newer versions break the Qwen voice, so run `tests/hardware_qwen_voice.py` on a GPU after changing it. Keep the comment lines at the top of each file.

```bash
OPTS="--python-platform windows --python-version 3.12 --generate-hashes --no-header --no-annotate"
printf 'torch==2.8.0\ntorchaudio==2.8.0\n' > torch.tmp
uv pip compile $OPTS requirements-local-qwen.txt -c torch.tmp --no-emit-package torch --no-emit-package torchaudio -o qwen.tmp
grep == qwen.tmp | sed 's/ \\//' > versions.tmp
uv pip compile $OPTS requirements-local.txt -c versions.tmp -o base.tmp
uv pip compile $OPTS requirements-local.txt requirements-local-kokoro.txt requirements-local-sherpa.txt -c versions.tmp -o optional.tmp
```

The lifelike face has its own environment and lock files:

```bash
echo torch==2.5.1 > torch.txt
uv pip compile $OPTS requirements-local-face.txt torch.txt --no-emit-package torch -o face.tmp
uv pip compile $OPTS requirements-local-face-tensorrt.txt -o tensorrt.tmp
```

When you change the TensorRT version, change the address of NVIDIA's library in `requirements-local-face-tensorrt.txt` too. PyTorch itself is in `requirements-local-qwen-torch.lock.txt` and `requirements-local-face-torch.lock.txt`, which are short enough to edit by hand. Take the hash from the file's link on `https://download.pytorch.org/whl/cu128/torch/` (or `cu121`), then rebuild the lock file that goes with it, because PyTorch is installed without its dependencies.

`requirements-launcher.lock.txt` holds the tray icon's packages; the command to rebuild it is in the file.

The cloud version's models and packages are not pinned this way.

## Licenses

The code is under Apache 2.0, from the original project. The optional Kokoro setup also installs components with GPL-related terms, so check [KOKORO_LOCAL.md](../KOKORO_LOCAL.md) before redistributing a bundle that includes it.

## Keep out of the repository

The repository is public. Never commit `.env` files, API keys, voice recordings or their transcripts (including `voice-reference.json` and `voice-reference.previous.json`), photos, personality or saved memory files, or model weights. `.gitignore` covers `.env` files, `data/`, audio and video files, `.jpg` and `.heic` photos, and voice transcripts. It does not cover `.png`, so keep personal photos in `data/`. Also, never run the checks on your own computer as a self-hosted runner, because anyone can open a pull request here.
