# Antitype Windows / RTX 3060 12 GiB

The upstream project uses Apple-only MLX and Quartz. This initial Windows port
runs local speech synthesis and transcription, the cloud conversation brain,
and the LiveKit/Anam avatar pipeline in **voice/avatar-only mode**.

## Install

Prerequisites: 64-bit Windows, Python 3.12, an NVIDIA driver compatible with
CUDA 12.8 (the tested machine reported driver 621.40), internet access, and
free disk space for the virtual environment and multi-GB model downloads.
Use the included PowerShell installer from this project directory:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-windows.ps1
```

It creates a local .venv, installs CUDA PyTorch 2.8, installs the project, checks
CUDA with a real tensor operation, and downloads the model weights. It does not
install system-wide packages or change the NVIDIA driver. Use -SkipPrefetch to
skip model downloads. Do not use the original macOS uv.lock for Windows: the
installer intentionally resolves Windows dependencies using pip.

## Profile and tuning

| Component | Default |
|---|---|
| Voice | Qwen3-TTS-12Hz-0.6B-Base, CUDA, BF16 if supported else FP16 |
| Transcription | faster-whisper-small, CPU, INT8 |
| Voice generation limit | 384 tokens per bounded text chunk |
| Minimum free VRAM | 5 GiB before voice model loading |
| Inference | One shared speech executor; no simultaneous GPU jobs |

The Windows overrides in antitype.toml apply automatically on Windows.
CPU STT avoids a second CUDA runtime and leaves more headroom for voice.
You can experiment with 1.7B voice after measuring the small model.
If you use faster-whisper on CUDA, install compatible cuBLAS and cuDNN
libraries and set device = "cuda" and compute_type = "int8_float16".
Real GPU consumption and response latency must be measured; the memory
threshold is only a preflight guard, not a guarantee.

Unlike the MLX runtime's native streaming generation, the official CUDA Qwen
backend produces bounded sentences and then emits PCM chunks. A voice
interruption stops subsequent sentences/frames but cannot immediately cancel
an in-progress CUDA generation. Speaker prompt features are cached, but the
original MLX-specific speaker drift retry is not present in the CUDA adapter.

## Verify and run

```powershell
.\.venv\Scripts\python.exe -m antitype.cli gpu-check
.\.venv\Scripts\python.exe -m antitype.cli prefetch
```

Fill in .env with your LiveKit, Anthropic and Anam credentials. Set your own
ANAM_AVATAR_ID, not the original developer's avatar ID. Place a clean recording
of your own (or an authorized) voice at data/voice_ref.wav (mono, 24 kHz,
8–12 seconds recommended) and its exact literal transcript at
data/voice_ref.txt. You can use an existing image to create your avatar
with snap-avatar --image PATH, or enter an existing avatar ID.

```powershell
.\.venv\Scripts\python.exe -m antitype.cli onboard
.\.venv\Scripts\python.exe -m antitype.cli test-voice
.\.venv\Scripts\python.exe -m antitype.cli spawn --no-hands --task "Talk with me"
```

The voice test writes data/test_voice.wav and prints time to first audio and
real-time factor. The spawn command prints a local authenticated stage URL.
Keep the stage and phone URLs private; cloud service usage may incur charges.
For webcam capture on Windows, use an existing image until DirectShow is
validated. Desktop control and screenshots are off by default on Windows. Read
[HANDS_WINDOWS.md](HANDS_WINDOWS.md) before you switch them on.

## Validation status

The local GPU was detected with 12,288 MiB VRAM and approximately 10.3 GiB
free. The 10 dependency-free Windows tests passed and the Python and
PowerShell syntax checks passed. Installation created .venv but halted
because the CUDA wheel index returned no available packages in the
restricted session. The full existing test suite also needs the missing
third-party packages (aiohttp, LiveKit, etc.).

The dependency-free checks can be repeated without installing model packages:

```powershell
python -m compileall -q antitype
python -m unittest discover -s tests -p test_windows_profile.py -v
```

The actual CUDA model weights, speech benchmark, and cloud session must be
verified on a connected Windows machine with dependencies and credentials.
