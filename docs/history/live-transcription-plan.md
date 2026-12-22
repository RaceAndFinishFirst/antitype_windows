# English live transcription — engineering plan

> **Kept for history.** The Sherpa captions proposed here are built and tested. For how they work now, see [SHERPA_PREVIEW.md](../../SHERPA_PREVIEW.md).

Research and experiment recorded 2026-12-21. Target: Windows x64, Python 3.12,
NVIDIA RTX 3060 (12 GiB), no mandatory cloud services, and currently no physical
microphone. This is a proposed provider roadmap, not a claim that an uninstalled
provider has already passed hardware validation.

## Decision

**Ship bounded rolling Whisper captions first; prototype a true incremental
CPU decoder (sherpa-onnx) next.** Keep the final full-turn English Whisper pass
authoritative until measurements justify replacing it. The LLM and voice engine
do not see partial guesses or execute anything on their basis.

The existing `faster-whisper` CPU INT8 Small model already stores its weights
locally; explicitly passing `language="en"` and `task="transcribe"` skips language
detection. It does not by itself turn Whisper into a streaming model. Decoding
snapshots while recording gives useful early feedback at the expense of repeated
work, especially toward the end of long utterances and on cold startup.

### Provider comparison

| Provider | Live mechanism | Windows/Python 3.12 feasibility | Resource and integration tradeoff | Licensing |
|---|---|---|---|---|
| Existing faster-whisper / Small | Repeated inference on accumulated PCM snapshots; approximates live captions | Already installed for this project; force English | No new dependencies/downloads. Additional CPU work and potential caption revisions; CPU avoids taking VRAM from Ollama and Qwen voice | MIT runtime; retain model notices |
| sherpa-onnx / English streaming Zipformer | Stateful transducer accepts fresh PCM chunks, retaining decoder state | PyPI provides Windows x64 CPython 3.12 wheel; native DLL/model load still needs validation | CPU first, 2 threads initially; quantized model subset ~73 MB disk, not a RAM figure. Can give frequent provisional captions without repeatedly encoding the entire utterance | Apache-2.0 runtime and selected model |
| Vosk / small English US | Stateful Kaldi decoder, partial/final result APIs | PyPI 0.3.45 publishes a generic Python 3 Windows x64 wheel (2022); Python 3.12 runtime compatibility not confirmed here | ~40 MB small model download; model catalog gives ~300 MB runtime memory as a general estimate for small models. Good low-footprint comparison; accuracy and maintenance need testing | Apache-2.0 runtime and selected model |
| whisper.cpp / quantized English model | Example repeatedly recognizes audio windows; not a stateful streaming transducer | Native Windows executable/library available; Python wrapper choice and package compatibility would need separate validation | Potential CPU acceleration and lower model footprint depending on model/quantization; CUDA is optional but competes with other GPU tasks. Introduces native build/binary management and a second Whisper model format | MIT runtime; retain model notices |

Published sizes are approximate storage figures for named variants, **not**
measured memory usage or latency. Accuracy depends heavily on speech, accent,
noise and model configuration. Do not compare WER numbers from dissimilar public
corpora as though they were a benchmark of this machine. A wheel listing proves
artifact availability, not successful installation or inference. No new package
or weight downloads were performed in this development pass.

## Integration phases

1. **Baseline (current release):** only allow explicit recording and fixed
   English. Accumulate bounded local PCM, fire occasional snapshots after a
   minimum buffered duration, and permit only one preview inference in flight.
   Preview captions remain separate from submitted text. No inference or
   listening in the background when recording is not active. On stop, prioritize
   the complete recording; discard late previews by recording ID/sequence.
   Preserve the text-input path, original audio size/duration limits, loopback
   endpoints and final Whisper behavior. Stop/discard also clears preview state.
2. **Prototype:** independently evaluate sherpa and Vosk on CPU with the same
   local WAV files and chunk cadence, not by enabling live microphones. Model
   loading must be a separately measurable stage. Keep models optional and
   report a clear missing-weights/dependency error; baseline Whisper remains
   usable. Test whether CPU tradeoffs improve live-caption time without causing
   Ollama/voice stalls. Never silently switch to a network API.
3. **True incremental preview provider:** add an opt-in transducer with a local
   session lifecycle (`begin`, `accept` fresh chunks, `end`/`cancel`). Each
   session has a bounded 16 kHz mono PCM16 buffer, ordered chunk IDs, expiry,
   and no unbounded worker backlog. Capture on user action only. Decode chunks
   without triggering the LLM, TTS, history, automation or computer control.
   Continue retaining complete audio within the existing recording limit so
   the authoritative English Whisper result can correct the preview on stop.
   On any failure, clear/discard session and keep the normal final path available.
4. **Optimize only after measurements:** try dedicated English Whisper weights,
   smaller/quantized models or native whisper.cpp only if accuracy and latency
   improve enough to justify more model storage and dependency surface. Explore
   end-of-utterance detection separately; voice activation and hotword capture
   should not be enabled implicitly.

## Optional offline assets

For the first sherpa-onnx prototype, select the Apache-2.0 English streaming model
`csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26`. Its model repository
includes multiple variants, so download just **one matched set** of weights:

```
data/local-models/sherpa-zipformer-en/
  encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx
  decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx
  joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx
  tokens.txt
```

Model repository lists sizes approximately 71.1 MB, 1.31 MB, 259 kB and
5.05 kB respectively. Do not mix different left-context or quantization variants.
For Vosk the candidate is `vosk-model-small-en-us-0.15`, extracted into
`data/local-models/vosk-model-small-en-us-0.15/`. Both folders are gitignored.
Treat prefetch and dependency installation as explicit setup activities, with
verified versions, source revision, file checksums and model/runtime license
notices. Neither runtime should fetch resources using a model name or language
lookup; pass explicit verified local paths. Avoid redistributing a bundled model
without reviewing its license and required notices. Do not automatically store
or upload microphone recordings, transcripts, reliability measurements or voice
references.

## Local reproducible benchmark

`tests/benchmark_streaming_stt.py` is a standalone experiment (not run by regular
test discovery). It uses an existing local PCM WAV or a fixed synthetic English
sentence via the existing FFmpeg/Flite provider. It creates no microphone or
server session. Installed environments can compare the same local audio, e.g.:

```powershell
.\.venv-local\Scripts\python.exe .\tests\benchmark_streaming_stt.py --self-test
.\.venv-local\Scripts\python.exe .\tests\benchmark_streaming_stt.py --provider whisper
.\.venv-local\Scripts\python.exe .\tests\benchmark_streaming_stt.py --provider sherpa
.\.venv-local\Scripts\python.exe .\tests\benchmark_streaming_stt.py --provider vosk
# Or supply a bounded, authorized 16 kHz mono PCM16 WAV and expected words:
.\.venv-local\Scripts\python.exe .\tests\benchmark_streaming_stt.py --provider whisper --wav .\data\test.wav --reference "hello Antitype"
```

The optional sherpa and Vosk commands require locally installed CPU dependencies
and the assets above (or `--model-dir`); neither automatically installs/downloads.
Transcripts are omitted from stdout unless `--show-text` is specified. There is
no test recording generated in `data/` by the default run: Flite uses a temporary
directory. Avoid copying a personal recording into issue reports or GitHub.

The experiment measures actual wall time for computational work and simulates
arrival of 200 ms PCM chunks on a serial decoder. Whisper previews begin after
2 seconds, with 3-second spacing by default; while the virtual decoder is busy,
new preview requests are coalesced. Stateful decoders accept every chunk in
order. These default timings are experimental, not a guarantee of the exact
browser scheduler. Output reports first nonempty partial arrival and estimated
display time, changed nonempty previews, computational cost versus audio length
(real-time factor), chunk deadline misses, final compute/delay and optional
normalized word error rate (WER). Setup uses the simulated clock's origin;
Whisper loads lazily during first decode while streaming providers load during
setup. This intentionally captures process-cold cost (filesystem caches may
remain warm). A chunk deadline miss means projected computation extends past
the next simulated chunk arrival; it is not packet loss, especially for rolling
Whisper which coalesces previews. It does not measure browser,
microphone, real network/HTTP, scheduler or LLM latency, exact word-onset lag,
RAM/VRAM use, or warm repeat sessions; repeat using real audio for those stages.
The optional providers' final text is their own finalized result for comparison;
the actual proposed application will still use Whisper for its final pass.

### Recorded test of the existing CPU Whisper path

One cold Python process, 5.455 seconds of locally synthesized English speech,
200 ms chunks, 2-second minimum preview and 3-second spacing: first preview
used 2 seconds of audio and became available at projected 4.594 seconds; two
changed nonempty previews, 16 simulated chunk deadline misses, 4.999 seconds
total compute including the final pass (RTF 0.916, including lazy model load),
1.198 seconds final compute, 1.949 seconds projected end-to-final delay, and
0.0 normalized WER for this single synthetic sample. This is not a representative
accuracy result; the simulated timing also excludes capture, HTTP and browser
work. It suggests why an incremental decoder is worth investigating rather than
assuming that repeated Whisper previews will feel instantaneous. The fake
provider harness self-test and optional missing model error paths passed; no
sherpa or Vosk native library or model was installed, so their adapter calls and
performance remain unvalidated.

### Acceptance criteria and later hardware test

- Correctness: no partial captions after submit/cancel or across recording IDs;
  no duplicate conversation turns; final transcript comes exclusively from the
  authoritative final path. Silence fails cleanly; configured duration caps work.
- Cold and warm separately: record process start to model ready, first caption,
  end-of-audio to final transcript, then LLM/TTS timing. Test with Ollama resident
  and nonresident, record RAM and VRAM peaks, and avoid allocating GPU for preview.
- Engineering goals for a stateful decoder (not measured claims): first usable
  caption within about one second of enough voiced audio arriving, updates every
  few hundred milliseconds when words change, sustained processing RTF below
  0.8, and no growing backlog. Final quality must remain acceptable with real
  speech; collect several authorized samples across accents, names, noise, pauses
  and 3–25 second utterances. Normalize case/punctuation for WER, compare against
  identical references and also inspect provisional caption instability.
- Maintain offline behavior. Smoke-test after all models installed with network
  unavailable; no background audio or optional cloud transmissions. Hardware
  microphone capture, browser permissions and physical audio still need real
  device validation; no synthetic benchmark can establish them.

## Primary references (checked 2026-12-21)

- [sherpa-onnx streaming transducer models](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/online-transducer/index.html)
- [sherpa-onnx English model card](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26) and [exact file listings](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26/tree/main)
- [sherpa-onnx Python release wheel listing](https://pypi.org/project/sherpa-onnx/) and [Python API offline streaming decode example](https://github.com/k2-fsa/sherpa-onnx/blob/master/python-api-examples/online-decode-files.py)
- [Vosk models and licenses](https://alphacephei.com/vosk/models), [Windows wheel listing](https://pypi.org/project/vosk/), and [official Python result API example](https://github.com/alphacep/vosk-api/blob/master/python/example/test_simple.py)
- [faster-whisper implementation, requirements and license](https://github.com/SYSTRAN/faster-whisper)
- [whisper.cpp runtime, platforms, license](https://github.com/ggml-org/whisper.cpp) and [windowed microphone example](https://github.com/ggml-org/whisper.cpp/tree/master/examples/stream)
