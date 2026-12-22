# Windows hardware validation

This is a log in the order things were tested, from 2026-12-21 on. Early entries describe the app as it was then, so where two entries disagree, the later one is right. For where things stand now, see [What has been tested](docs/PROJECT_GUIDE.md#what-has-been-tested) and [What is still open](docs/PROJECT_GUIDE.md#what-is-still-open).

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

## Initial hardware gates (before the connected installation)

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

## Follow-up: connected installation and actual speech backend tests

The user ran the installer in ordinary Windows PowerShell. The first Whisper download was interrupted mid-transfer; rerunning setup completed the download and Ollama verified the Qwen3 digest. `pip check` now passes. The installed speech environment includes faster-whisper 1.2.1, CTranslate2 4.9.4, and a complete 483,546,902-byte Whisper Small model. The Qwen3 4B manifest is present.

- Actual Whisper Small CPU INT8 transcription of a 4.665-second synthetic English sentence: 4.840 s cold and 2.213 s warm; the words were correctly recognized, with punctuation normalized. No microphone or personal recordings were used.
- FFmpeg 9.1's installed libflite filter generated the synthetic PCM16 16 kHz audio in 0.123 s. SAPI still failed in the managed session. An explicit `flite` CPU voice provider now offers a basic local English fallback; its speech is not realistic voice cloning. Input text is passed only via a fixed-name file in a private temporary directory and safely removed afterwards.
- Qwen3 4B (Q4_K_M) was successfully loaded entirely onto the RTX 3060, with `/api/ps` reporting size and size_vram both 2,876,160,081 bytes (about 2.68 GiB). Cloud-disable and CUDA discovery verified. A raw 8-token warm generation took 0.143 s, but consisted of unfinished reasoning and is **not** a valid conversational benchmark.
- The installed Qwen3 template opens a thinking block even when `think=False`. Soft `/no_think` and hard-prefix experiments did not reliably suppress it. With `think=True`, the API returned reasoning separately and a final answer. A bounded 768-token generation returned `LOCAL OK.` in 55.764 s cold and answered a different question in 6.066 s warm. These remain controlled samples, not a conversational latency guarantee. The client now uses separated thinking for the original Qwen3 family only, applies a bounded additional generation allowance, discards reasoning, rejects length-exhausted turns, and keeps ordinary reply text capped. No reasoning is persisted or synthesized by the repaired runtime.
  - Reference: [Qwen thinking controls](https://qwen.readthedocs.io/en/latest/inference/transformers.html) and [Ollama thinking output](https://docs.ollama.com/capabilities/thinking). The behavior above was verified on the installed version and template rather than assuming the soft switch works.
- New smoke-test validation requires the expected answer and, with `-SyntheticAudio`, recognizable input and valid selected voice output. This catches incomplete reasoning or incorrect answers rather than crediting any nonempty response as success.
- **Full synthetic voice pipeline passed:** `start-local.ps1 -Smoke -Voice flite -SyntheticAudio` with the installed default Qwen3 4B returned exit 0 and reported transcription, brain and voice all passed. Cold timings: Whisper 3.977 s, Qwen3 55.493 s, Flite 0.068 s, total 59.537 s. The response was the expected 10-character answer; its WAV was 1.31 seconds at 16 kHz. The launcher stopped its dedicated server on completion. This verifies the actual local pipeline, not the browser or physical microphone.
- 33/33 automated tests pass; Python and JavaScript syntax and the four PowerShell script parser checks pass.

The physical microphone, browser playback, avatar visual rendering, offline network-disconnect test and CUDA Qwen3 TTS voice cloning remain open. The user does not need to redownload the installed Whisper or Qwen3 models.

## Live processing telemetry follow-up

- The conversation runtime now exposes a thread-safe phase and elapsed-time snapshot independent of the inference lock. A launch-token-protected `/api/progress` endpoint adds cached read-only NVIDIA GPU 0 memory/utilization and Ollama model residency. Hardware or server failures are represented as unavailable, not as false zero usage; telemetry probes have two-second timeouts and do not load or change the model.
- The dashboard shows actual VRAM usage (used/total GiB, including other processes), compute utilization when reported, model residency and an indeterminate activity bar for model preparation, answer generation, transcription and voice synthesis. The bar is not an estimated model-load completion percentage. It polls in the background without overlapping requests and slows polling when the browser is hidden.
- Tests validated measured GPU data, malformed or unavailable telemetry, model state and caching, token/Host/Origin protections, and concurrent phase reporting during a held inference request. All 39 local-runtime tests, Python compilation and JavaScript syntax checks passed. A real `nvidia-smi` sample from this PC reported 967 of 12,288 MiB on the RTX 3060. Visual confirmation in the interactive browser is still pending; the existing running session was intentionally not restarted.
- The user reported no physical microphone or webcam. Typed conversation, audio playback and procedural avatar do not require them; physical microphone verification is deferred until hardware is available.

## English-only speech profile

- Fixed Whisper to English (`language="en"`, `task="transcribe"`) instead of calculating language probabilities on each recording. The assistant is prompted to respond in English; SAPI selects an enabled English voice; Qwen TTS synthesizes with an explicit English language setting. Flite was already English-only. The multilingual Whisper model already downloaded is reused.
- On this PC, a controlled A/B test used the same warmed Whisper Small CPU INT8 model and a 6.260-second Flite-generated English phrase. Automatic language detection took 2.735 and 2.700 seconds (mean 2.718 seconds); fixed English took 1.512 and 1.466 seconds (mean 1.489 seconds). Fixed English was about 45.2% shorter in this small test. Both modes returned identical transcripts, including minor errors in recognizing the synthetic pronunciation of the project name. This is not an accuracy guarantee or a generalized performance claim. Cold fixed-English measured 4.441 seconds. The auto-detection log was absent in fixed-English runs; the language probability 1.0 reflects the specified language, not measured detection confidence.
- All 41 baseline automated tests passed, including English language selection and mocked Qwen voice generation. PowerShell syntax passed. Actual SAPI remains unverified in the managed session and CUDA Qwen TTS is still not installed; no GPU model or microphone was used for this test.

## Provisional live transcription: actual CPU hardware gate

- Implemented a bounded, authenticated `/api/partial` endpoint that reuses local Whisper for provisional recognition of an accumulated recording snapshot. It never invokes Ollama, synthesizes audio, changes conversation history, or stores recordings. It serializes access with final turns, rate-limits preview starts, and returns an empty provisional text for silence/no detected speech. Only the authoritative `/api/turn` performs a full transcription and calls the language model.
- `tests/hardware_live_preview.py` generated a 4.665-second synthetic English phrase with local Flite and posted growing 2-, 4- and 4.665-second audio snapshots to a real ephemeral loopback server. Using actual Whisper Small CPU INT8 with fixed English, cold preview took 2.445 s, warm previews 1.171 s and 1.258 s, and authoritative final transcription 1.220 s. The recognized text grew from the first sentence fragment to the full correct phrase. Previews left history untouched and invoked no brain; the final turn invoked a mocked brain once (no actual GPU model started during this isolated test). The hardware gate passed.
- This is periodically updated, revisable transcription, not a streaming-native ASR model or a verified physical microphone session. The final transcript remains authoritative. The user currently has no microphone or webcam; synthetic testing is not proof of browser microphone capture or live audio quality.

- Final integrated regression: all 41 baseline runtime tests, eight preview endpoint tests and ten Node mocked-browser lifecycle tests passed (59 automated tests), along with Python compilation, JavaScript syntax, and the benchmark harness self-test. Mocked browser cases cover explicit capture, revisable previews, recording limits, legacy server fallback, stopping and disconnect, preview deadline, explicit 409 retry, bounded rejected-audio recovery, and no retry on ambiguous failure.
- Repeated the actual CPU hardware gate after backend hardening: cold 2-second preview 2.814 s, warm 4-second preview 1.303 s, warm 4.665-second preview 1.464 s, final 1.323 s, correct final phrase. Real browser rendering and capture remain unvalidated. See `docs/history/live-transcription-plan.md` for the offline streaming-provider benchmark and `docs/history/voice-provider-plan.md` for the reference-free speech synthesis proposal; neither optional provider is installed or approved as a default.

## Optional Kokoro voice and Sherpa captions: real models

Run on 2026-12-21 on the same RTX 3060 PC, in the existing local installation. Its files matched PR #1 commit `fe4faa1`. All speech was synthetic; no physical microphone was used.

- **Setup passed.** `setup-local-windows.ps1 -OptionalOnly -WithKokoro -WithSherpa` installed sherpa-onnx 1.12.28, downloaded both models and passed their integrity checks. `pip check` reported no conflicts.
- **Kokoro passed for the four American voices.** Whisper Small read back one sentence from each of `af_bella`, `am_michael` and `am_onyx`, and three from `af_heart`. The only error was one spelling of "Antitype". For `af_heart`, the first sentence took 2.75 s including model load (4.06 s in an earlier separate `test-voice` run). Warm sentences took 1.20-1.40 s for 3.08-3.63 s of audio (real-time factor 0.38-0.39). The worker process used about 639 MB of RAM.
- **`bf_emma` failed, and is now fixed.** Every request raised `Failed to set eSpeak-ng voice`. The runtime rejects the language `en-gb` with this bundle and accepts `en-gb-x-rp`, which the provider now uses. The mocked tests had expected `en-gb`, so they did not catch it. With the fix, Whisper read back three `bf_emma` sentences without errors.
- **Sherpa passed.** `tests/benchmark_streaming_stt.py` simulates audio arriving in real time, starting from a cold process:

| Clip and provider | First preview | Processing time | Word error rate of the provider's own final text |
| --- | ---: | ---: | ---: |
| Flite sentence, 5.455 s, Sherpa | 2.155 s | 0.288 s | 16.7% |
| Flite sentence, 5.455 s, Whisper | 5.207 s | 6.986 s | 0% |
| Kokoro question, 4.512 s, Sherpa | 1.982 s | 0.216 s | 0% |
| Kokoro question, 4.512 s, Whisper | 4.974 s | 4.805 s | 0% |

Sherpa's processing time excludes about 2 s of model loading; Whisper's includes it. Sherpa captions are uppercase and unpunctuated. Whisper still writes the submitted transcript.

- **The full application passed.** `start-local.ps1 -Voice kokoro -Preview sherpa -Preload -NoBrowser` was driven through its real page in headless Chrome, with a WAV file as the microphone and the real Qwen3 4B model. Both runs showed live captions, answered correctly and reached the Speaking state, with no page errors or remote page requests. The WebGL avatar rendered. Qwen3 preload took 6.0 s; total GPU memory in use afterwards was 4,261 of 12,288 MiB, including other programs.

| Measurement | First recording | Second recording |
| --- | ---: | ---: |
| First caption after recording started | 4.4 s | 2.1 s |
| Stop recording to spoken reply | 9.8 s | 6.2 s |
| Whisper final transcription | 3.4 s | 1.2 s |
| Qwen3 answer | 2.6 s | 3.5 s |
| Kokoro speech | 3.7 s | 1.5 s |

These are single samples, not performance guarantees. Still open: a physical microphone, audible playback through speakers (Chrome was muted), a run with the network disconnected, and Qwen voice cloning.

## Language model choice: qwen3:4b against qwen3:4b-instruct

Run on 2026-12-22 on the same RTX 3060 PC, with typed questions and no speech. Each model gave 30 answers: ten short questions without a persona, and twice with a made-up one.

| Model | Ended in the generation-limit error | Time per successful answer |
| --- | ---: | ---: |
| `qwen3:4b` (reasons first) | 8 of 30 | 1.6-11 s |
| `qwen3:4b-instruct` | 0 of 30 | 0.1-0.6 s |

Other programs may have been using the PC, so the times are approximate. `qwen3:4b-instruct` is now the default. It invents more detail when given a persona, and likes emojis, which are now left out of speech.

## Spoken reply timings with streaming

Run on 2026-12-22 on the same PC (Intel Core i7-12700, RTX 3060 12 GB) with `tests/benchmark_conversation.py`: Whisper Small, the real language model and Kokoro (`af_heart`). The questions were synthetic recordings. Times count from the end of the recording, so they leave out the microphone, the speakers and the 0.7 s hands-free pause. Each median covers three questions with the models loaded.

| Run | Kokoro threads | Median first speech | Range | First question, model not loaded |
| --- | ---: | ---: | ---: | ---: |
| `qwen3:4b-instruct` | 2 | 2.23 s | 1.73-4.10 s | 7.06 s |
| `qwen3:4b-instruct`, repeated | 2 | 2.28 s | 1.93-3.95 s | 5.52 s |
| `qwen3:4b-instruct`, repeated | 2 | 2.23 s | 1.84-4.07 s | 5.67 s |
| `qwen3:4b-instruct` | 4 | 2.27 s | 1.88-3.88 s | 6.14 s |
| `qwen3:4b` | 2 | 6.22 s | 6.05-6.46 s | 11.78 s |

- With `qwen3:4b-instruct`, speech recognition took about 1.2 s of the wait. Four Kokoro threads made the voice faster but speech recognition slower, so the default stays at 2.
- The slowest question, about 4 s in every run, opened with one long sentence that the voice had to finish first. Long openings are now split sooner; that change has not been timed yet.
- After an interruption, the next turn could start within 0.7-1.5 s.
- GPU memory peaked at about 4.1 GB, of which 1.2 GB was in use before the test.

## Personality and saved memory: real models

Run on 2026-12-22 on the same RTX 3060 PC with `tests/hardware_personality.py`: typed questions, a made-up person, no speech. Each run asks 11 short questions; "Remember that..." gets a fixed reply, so 10 reach the model.

- **Memory passed.** In every run where the model answered, it recalled the saved note ("When is my sister visiting?") and an earlier exchange ("What kind of engine did we say the boat needs?") after being reloaded from disk.
- **`qwen3:4b` is not reliable for this.** 8 of 30 model answers ended in the generation-limit error, 2 of them in the 10 without a personality.
- **`qwen3:4b-instruct` gave no errors** in 80 model answers over two rounds, each taking 0.1 to 0.8 s.
- **`qwen3:4b-instruct` invents fewer details since example exchanges replaced stricter rules, but this is still open.** Commit `ef89492`, 4 runs, no errors. Outside the questions about pets, the made-up dog came up in 5 of 52 replies (23 of 36 before), and listed catchphrases are gone because the form no longer has that field. In all 4 runs it still invented a morning and a breed for the dog.
- **Other faults in the same runs.** In 3 of 4 it called the user's sister "my sister" when asked about the last conversation, and in 2 of 4 it opened a dinner suggestion with "I'd rather not guess". It declined to invent a weekend and answered the capital of France every time, but both questions resemble the built-in examples, so they prove little.

Commits tested: `edf7c9e` (both models), then `cb03efe` and `ef89492` (`qwen3:4b-instruct` only). The first two rounds asked 11 questions a run, the last one 16. Between `cb03efe` and `ef89492`, commits moved the files out of the project folder and merged other work, and were checked with automated tests and a stand-in model only.

## Qwen voice cloning: real model on the RTX 3060

Run on 2026-12-22 on the same PC. The reference was an 8-second synthetic Kokoro clip (`am_michael`), not a person. Other programs, including another test, were running on the PC, so treat the times as rough.

The same three replies through each package, model already loaded (`tests/hardware_qwen_voice.py`):

| Package | Time to generate | Generation time / playing time | Reply |
| --- | ---: | ---: | --- |
| `qwen-tts` 0.1.1 (official) | 5.8, 7.0, 9.9 s | 1.9-2.3 | 2.9, 3.8, 4.4 s of speech |
| `faster-qwen3-tts` 0.5.4 (now used) | 1.7, 1.8, 2.1 s | 0.45-0.61 | 2.8, 4.1, 4.4 s of speech |

- **The words were right.** Whisper read all three back, with "clone" for "cloned" and "7.15" for "seven fifteen" as the only differences.
- **The voice was close to its reference.** By Qwen's own speaker encoder, clones scored 0.985-0.988 against the reference and 0.961-0.962 against a different Kokoro voice. The two Kokoro voices scored 0.968 against each other, so this measure separates voices only slightly. Nobody has judged the sound by ear.
- **Loading took 18 s**, including preparing the GPU. `-Preload` does this in the background.
- **Memory:** the voice added about 2.6 GB when loaded and 3.3 GB at its peak. With the earlier package and `qwen3:4b` loaded as well, the whole GPU used 6.9 GB, of which about 1.2 GB was the desktop. The new package peaked about 0.5 GB higher on its own; the pair has not been measured with it.
- **Conversation** (`tests/benchmark_conversation.py --voice qwen --model qwen3:4b-instruct`): first speech 3.17, 3.66 and 4.86 s after the recording ended, and 9.7 s on the first question with the language model not loaded. Speech recognition took 2.0-3.0 s of that, against about 1.2 s in the quieter Kokoro runs above.
- `transformers` 5.24.1 failed to load the model (`property 'upsample' ... has no setter`). 5.15.1 works and is pinned.

## Lifelike face: real model on the RTX 3060

Run on 2026-12-22 on the same PC (Windows 11), at 640 pixels with the package's sample portrait, not a real user's photo.

`face-check`, twice, on 9.12 seconds of speech (228 frames) with TensorRT:

| | First run | Second run |
| --- | ---: | ---: |
| Setup, including compiling for the GPU the first time | 83.3 s | 4.7 s |
| Speed (25 needed) | 62.1 fps | 62.5 fps |
| Wait before speaking | 0.34 s | 0.34 s |
| Whole-GPU memory before and during | 1,101 to 2,002 MiB | 1,101 to 1,988 MiB |

In the real page, with `start-local.ps1 -Voice kokoro -Preload -Face`, `qwen3:4b-instruct`, typed questions and the sound muted (main at `4fee280`):

- **The voice started 3.2 and 2.2 s after the question.** About 0.27 s of that was the wait for the face.
- **No late frames.** In two full replies (8 spoken pieces, 819 frames), every frame reached the page before its moment in the audio. This measures arrival, not drawing.
- **Interrupting worked.** The third reply stopped and the face went back to idle with its mouth closed.
- **Memory:** the whole GPU peaked at 4,873 MiB with the language model loaded, sampled once a second. About 1,100 MiB of that was the desktop. Stopping the app freed it.

**Fault found in the `face-check` video, now fixed.** The head jumped about 15 pixels in a single frame when a nod started and again when it ended. The package holds the head at a constant 2 degrees of pitch, and a nod replaced that value instead of adding to it. `face_worker.py` now adds the two. A second `face-check` on the RTX 3060 with the fix (main at `c49180d`, 62.0 fps) no longer has those jumps. The nods themselves are quick, moving up to about 15 pixels between frames, but they ease in and out over several frames.

The rest of that video looked right: no black, repeated or flickering frames, and blinks and mouth shapes were intact. Mouth movement followed the loudness of the speech with no measurable delay, but the match was weak (correlation 0.28), so it does not prove good lip sync.

### Every second frame, with the cloned voice

Run on 2026-12-22 on the same PC with `tests/benchmark_conversation.py --voice qwen --model qwen3:4b-instruct --face`, a synthetic reference voice and the sample portrait. "Before" is main without this change (`3c68442` for the first set, `040ff39` for the second).

| Questions | | Before | Every second frame |
| --- | --- | ---: | ---: |
| The benchmark's 4 | Silences | 3 in 2 runs, up to 0.18 s | none in 3 runs |
| | Late frames per run | 266 and 354 | 19, 20 and 19 |
| 5 others, mostly about racing | Replies with a silence | 3 of 5 (1 run), up to 0.49 s | 0 of 15 (3 runs) |
| | Late frames per run | 812 | 38, 22 and 19 |

- Only the second set counts the page's wait for the face as part of a silence.
- **Speech did not start sooner.** In the first set, the warm median was 4.1 and 4.2 s before, and 4.3, 4.5 and 4.7 s after.
- **Memory** peaked at 8.8 to 9.0 GB for the whole GPU, against 8.9 to 9.2 GB before.
- **`face-check --half-rate`** delivered 94 and 104 frames per second, against 62 when every frame is rendered.
- **Filling the gaps.** Every second frame of the full-rate video was removed and rebuilt. Moving the pixels halfway came closest to the real frames: an average difference of 0.9 out of 255, against 1.0 for averaging the neighbours and 1.6 for showing a frame twice. Averaging showed a double face during nods. The rebuilt frames looked intact in stills, including the six that differed most.

Not tested: a real person's photo, lip sync judged by eye and ear, and a microphone.

## Speech recognition with more processor threads

Run on 2026-12-22 on the same PC (Core i7-12700). Whisper used 4 threads, its library's default. On a 5-second clip on its own, it took 1.8 to 2.0 s with 4 threads, 1.5 to 1.8 s with 6, 1.4 to 1.8 s with 8 and 1.2 to 1.6 s with 12, and heard the same words every time.

In full conversations with `tests/benchmark_conversation.py --voice kokoro --model qwen3:4b-instruct`, the warm medians were:

| Threads | Recognition, 2 runs | First speech, 2 runs |
| --- | ---: | ---: |
| 4 | 1.94 and 1.93 s | 3.70 and 3.76 s |
| 8 | 1.66 and 1.46 s | 3.56 and 3.10 s |

- No reply had a silence inside it. Antitype now picks 4 to 8 threads from the number of processor cores. 12 threads were not tried in a conversation.
- With the cloned voice, the face and 8 threads, the one undisturbed run started speaking after 4.4 s (warm median). These times are slower than earlier ones on this page. Other programs were using the PC, which may be why.
- **A shorter opening piece looks promising but is not in use.** With the cloned voice and face, `--first-piece 40` started after 3.5 and 3.6 s without silences, but one of its six warm questions took 8.2 s for an unknown reason. It needs a repeat on a quiet PC, and someone to listen to it.

## Silences inside spoken replies on the RTX 3060

Run on 2026-12-22 on the same PC with `tests/benchmark_conversation.py --model qwen3:4b-instruct`, a synthetic reference voice and the sample portrait. Each run asks the same 4 questions. A silence is time between the end of one spoken piece and the arrival of the next.

| Setup | Silences before, per run | Silences now, per run | Longest, before and now | Median start of speech, before and now |
| --- | --- | --- | --- | --- |
| Cloned voice | 2.3 and 1.9 s | none in 2 runs | 2.3 s, none | 3.0 s, 3.4 s |
| Cloned voice and face | 6.4 and 6.1 s | 0, 0.6 and 0.04 s | 2.7 s, 0.5 s | 3.2 s, 4.3 s |
| Kokoro | 1.2 s (1 run) | none (1 run) | 1.2 s, none | 3.0 s, 3.3 s |

- **Why there were silences.** The second piece was often much longer than the first. With the face on, the cloned voice also takes about as long to prepare a piece as the piece takes to hear, against about half that without it.
- **What changed.** Pieces are now sized by how much speech is still to be heard. The first piece is longer when the face shares the GPU with the cloned voice.
- **Longer replies still had silences with the face on.** The voice falls a little further behind with each piece. In 5 questions about karting and racing, asked twice, 7 of 10 replies had a silence, and 4 of 10 with the version in the table. The longest was 0.6 s, or 0.8 s with the page's wait for the face added. A separate check in the real page found silences of 0.85 and 1.13 s.
- **A lighter face closed them.** With the cloned voice, the GPU now renders every second frame. The same 5 questions then left no silence in 15 replies; see "Every second frame, with the cloned voice" above. Making the renderer wait for the speech was tried too: it did not close the silences and made more frames late.
- **Memory:** the whole GPU peaked at about 9.3 GB with the cloned voice, the face and the language model together, including about 1.5 GB for the desktop.
- "Now" was measured at `a8c9783`. A later change avoids breaking a phrase between two words. Two runs of each were too few to tell their silences apart.
