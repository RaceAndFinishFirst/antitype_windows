# Windows hardware validation — 2026-12-21

## Environment and source recovery

- Target: Windows, NVIDIA GeForce RTX 3060 (12,288 MiB), driver 621.40, NVIDIA-SMI reports CUDA UMD 13.5. Python 3.12, Ollama 0.40.18, Node and FFmpeg are installed. Approximately 72 GiB disk space was free before setup.
- The initial workspace was an older Windows source snapshot, without `.git`. Direct GitHub Git access failed to resolve the host in the restricted execution session. The draft PR #1 head `85e5f297c54fe83c69190ef2c4ffe36397c158e8` was recovered into a separate `local-first-phases-1-4` directory via the GitHub connector: all 56 tracked blobs were verified against their original Git SHA-1 and size before writing. Existing files and the original virtual environment were not overwritten.
- The dedicated Ollama server successfully reported cloud mode disabled and detected the RTX 3060 as CUDA compute capability 8.6. Its shared existing model store contained `qwen2.5:3b` (Q4_K_M, 3.1B parameters); the requested `qwen3:4b` was not present. The existing model was tested explicitly, without silently switching the default configuration.

## Actual performance

Initial real Antitype Ollama client turn: `qwen2.5:3b` answered the test prompt in 63.5 seconds. Ollama reported CUDA buffers and the model load. No paid API was used.

A separate controlled cold/warm comparison used the same local model, 2,048 context tokens, 8 maximum output tokens, temperature 0 and two short prompts. Before the warm call, `/api/ps` reported size and size_vram both 2,085,974,179 bytes (about 1.94 GiB), confirming full GPU placement.

| Metric | Cold turn | Warm turn |
| --- | ---: | ---: |
| Client wall time | 61.521 s | 2.989 s |
| Ollama model load | 24.539 s | 0.006 s |
| Prompt evaluation | 28.367 s | 2.863 s |
| Output evaluation | 8.612 s | 0.102 s |
| Output tokens | 4 | 4 |

The warm test retained the model for two minutes and requested immediate unload on the final turn. The 20.6x improvement applies to these short samples only; it includes first-run GPU warm-up, not solely model loading. It is not a conversational latency guarantee or a Qwen3 benchmark. The application now keeps the language model warm for up to two minutes by default in system-voice/text mode, with a validated 0–300-second setting; CUDA cloning always forces `keep_alive=0` to preserve headroom. The dedicated server is stopped after validation.

## Changes and automated evidence

- Fixed native Python argument quoting for Windows PowerShell 5.1 in setup and launch scripts, which previously failed with `NameError: name 'P' is not defined` before dependency installation.
- Added dependency-free `-TextOnly` setup and explicit installed-model selection, `-Smoke` and `-NoBrowser` launcher switches. The local CLI can smoke-test an actual text/audio turn, report timings without printing conversational content and fail if requested audio does not validate; standalone voice testing supports system or Qwen providers.
- Added short metadata-request timeouts, malformed Ollama JSON error handling, and disabled automatic model-store pruning in the dedicated launcher.
- Added tests for bounded warm retention, CUDA voice unload, the CLI smoke report including WAV validity and speech failures, and malformed server responses.
- Final test run: 27/27 local-runtime automated tests passed; Python and JavaScript syntax checks and all four Windows PowerShell script parser checks passed. The actual `start-local.ps1 -Smoke -Voice off -Model qwen2.5:3b` command completed successfully on the target machine with a 59.342-second cold text turn and clean server shutdown.

## Remaining hardware gates

| Gate | Result |
| --- | --- |
| Windows/Python compatibility | Passed isolated text-only setup on Windows PowerShell 5.1 |
| NVIDIA device discovery | Passed |
| Local Ollama CUDA inference | Passed with cached Qwen2.5 3B; Qwen3 4B not yet tested |
| Text-only HTML/API and mocked runtime | Automated tests pass; real interactive browser still unverified |
| CPU Faster-Whisper | Blocked: package installation returned no matching distribution from the restricted session, and model weights were absent |
| CUDA PyTorch / Qwen3 TTS | Not installed; reference audio and transcript also needed |
| System SAPI | Failed: `System.Speech` threw `NullReferenceException` during voice enumeration and WAV output setup despite registered David/Zira voice tokens. Recheck in unrestricted interactive Windows; do not assume the machine lacks voices. |
| Microphone | Not validated; no recording or personal voice data captured |
| WebGL avatar | Not validated; installed Chrome headless process exited without DOM output, and Playwright is unavailable |
| Offline isolation | Ollama cloud-disabled flag and local endpoint verified; physical network-disconnect test not performed |

Direct GitHub DNS access and package-index installation were unavailable in the managed session. This is a limitation of the observed execution environment, not proof that the user's normal PowerShell cannot access those services. First-time package and model installation require ordinary connected PowerShell access; after setup no mandatory cloud API is required. Do not merge the draft into `main` until the remaining gates are tested.
