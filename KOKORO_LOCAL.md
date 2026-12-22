# Optional local English voice: Kokoro

Kokoro gives Antitype a reference-free English voice from a small neural speech
model running on the CPU. It needs no microphone, camera, voice upload, CUDA
allocation, account or API key. It is **opt-in**: existing text-only, Flite,
Windows system voices and Qwen cloning are preserved.

## Provision explicitly, then run offline

This provider supports the specific upstream
[kokoro-multi-lang-v1_0 model bundle](https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/kokoro.html),
converted from [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M).
Do not substitute v0.19 or v1.1: speaker IDs and runtime inputs differ.

From the project root, in PowerShell, with the current branch's local setup:

    powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-local-windows.ps1 -WithKokoro

This explicitly provisions the optional wheel and verified local asset bundle.
If the regular local environment is already installed, the model-only command
is:

    .\.venv-local\Scripts\python.exe -m antitype_local prefetch-optional --kokoro

The optional requirements are recorded in requirements-local-kokoro.txt,
and setup installs the exact versions in requirements-local-optional.lock.txt.
Use the 64-bit CPython 3.12 Windows wheel of sherpa-onnx==1.12.28 and matching
CPU dependencies; this specific API supports the v1.0 bundle's eSpeak NG data
directory. The upstream newer v2 API deprecates that integration and must
not be substituted without adapting and revalidating the provider.

The official asset URL, size and digest used for provisioning:

- URL: https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-multi-lang-v1_0.tar.bz2
- Exact compressed file size (bytes): 349886476
- SHA-256: 60703707bc05ccd48d60e1eb723f38b07d6e474795a0b6a588d7220400e0f7a4
- Metadata: https://api.github.com/repos/k2-fsa/sherpa-onnx/releases/tags/tts-models

The archive digest is published in GitHub release metadata. It is checked by the
explicit model provisioner, not recalculated on every assistant launch.
Do not replace an existing checkpoint or extract an unverified archive. The
compressed download alone is roughly 350 MB; extracted weights, optional
runtime/dependencies and temporary provisioning space are additional.

The expected model directory is data/local-models/kokoro-multi-lang-v1_0,
separate from existing Whisper and Qwen weights. At minimum, the selected
English path requires these non-empty local assets:

    model.onnx
    voices.bin
    tokens.txt
    lexicon-us-en.txt            # US presets
    lexicon-gb-en.txt            # UK preset bf_emma
    espeak-ng-data/phondata
    espeak-ng-data/phonindex
    espeak-ng-data/phontab
    espeak-ng-data/intonations
    espeak-ng-data/en_dict

Retain the complete official bundle, including license notices and the
remaining language and phoneme data; the list above is just a startup
completeness check. Runtime check_kokoro_assets rejects missing or empty
files and paths outside the project, and native runtime configuration is
validated before constructing the model. There is no runtime download path.

## Voice selection and usage

Once setup succeeds, run:

    powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Voice kokoro

Or generate a standalone test sample before starting the app:

    .\.venv-local\Scripts\python.exe -m antitype_local test-voice --provider kokoro --text "Antitype is speaking locally." --out data/local-voice-test.wav

The voice configuration is in the existing [voice] section of
antitype-local.toml:

    kokoro_path = "data/local-models/kokoro-multi-lang-v1_0"
    kokoro_speaker = "af_heart"
    kokoro_threads = 2

Allowed English preset names mapped to their release-specific IDs:

| Preset | Voice-bank ID | Accent |
| --- | ---: | --- |
| af_heart | 3 | American |
| af_bella | 2 | American |
| am_michael | 16 | American |
| am_onyx | 17 | American |
| bf_emma | 21 | British |

The configuration chooses an English locale and the corresponding lexicon,
rather than performing language identification. Thread count must be 1–8.
The two-thread default is a tuning choice, not a performance claim.
No model is loaded until a response needs speech; a persistent spawn-isolated worker owns the native engine and keeps it in CPU memory
for subsequent turns. The inference uses sherpa-onnx provider="cpu".
The provider bounds assistant text to 800 characters, splits into the existing
configured chunk size, caps each audio chunk at 30 seconds and the completed
reply at 120 seconds, rejects invalid/non-finite or oversized samples, and
returns mono 24 kHz PCM16 WAV. A failed or timed-out worker is stopped and a new one is created on the next request. The native engine is dropped when release() is
called or a synthesis failure occurs. Existing CUDA-specific brain eviction
is not required for CPU Kokoro turns.

## Validation status and licensing

- GPU-free mocked tests run with:

      .\.venv-local\Scripts\python.exe -m unittest discover -s tests -p test_kokoro*.py -v

  The tests exercise lazy startup, persistent CPU model, matching English
  preset/lexicon, no optional dependency download, bounded waveform conversion,
  required files, bad input/output and model release. These are not proof
  that the actual native engine works on this Windows PC. Isolation tests additionally exercise a spawned Windows worker, simulated native process exit, timeouts, malformed or oversized replies, recovery and explicit shutdown. The engine handles text/WAV over a bounded byte-only pipe, and the default synthesis deadline is 90 seconds (includes lazy load). A native process exit does not terminate the assistant dashboard.
- The pinned API signatures, required phonemizer data and model metadata were checked against the upstream v1.12.28 source. Real
  synthesis has since run on the target Windows PC; see VALIDATION_WINDOWS.md
  for the results by voice.
- First test the standalone sample, then compare typed dialogue with Flite or
  other installed voices. Record cold startup, warm model reuse, RTF,
  CPU/RAM use, and whether Ollama remains resident during the CPU turns.
  Check combined CPU pressure if live transcription is later enabled.
- Upstream Kokoro-82M and sherpa-onnx code have Apache-2.0 metadata, but the
  pinned old phonemization integration includes eSpeak NG/piper-phonemize
  GPL-related dependencies. The maintainers describe this in
  [sherpa-onnx issue #3731](https://github.com/k2-fsa/sherpa-onnx/issues/3731).
  Keep it optional, audit the exact runtime binaries and the model/voice data
  notices before any redistribution or commercial bundling, and do not assume
  a permissive combined package solely from top-level metadata. See
  VOICE_PROVIDER_PLAN.md for alternative providers and the licensing gates.

Sources: [sherpa-onnx release-compatible v1.0 speaker mapping and model assets](https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/kokoro.html),
[pinned v1.12.28 Python synthesis example](https://github.com/k2-fsa/sherpa-onnx/blob/v1.12.28/python-api-examples/offline-tts.py),
[64-bit Windows Python 3.12 runtime wheel](https://pypi.org/project/sherpa-onnx/1.12.28/).
