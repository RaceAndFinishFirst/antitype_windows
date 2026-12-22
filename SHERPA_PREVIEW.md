# Optional incremental English captions (sherpa-onnx)

Implemented as an opt-in local preview provider; the default remains rolling
Whisper to avoid adding a mandatory installation or model download. Antitype's
final submitted voice turn always uses the existing English Whisper recognition
path. Partial captions are provisional, cannot execute actions, and do not enter
conversation history or prompt the LLM/TTS.

## Setup and use (Windows / RTX 3060)

From the development worktree, after ensuring the ordinary local setup is ready:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-local-windows.ps1 -OptionalOnly -WithSherpa
```

The explicit optional setup installs `requirements-local-sherpa.txt` (pinned
`sherpa-onnx==1.12.28`) and stages the English Zipformer weights. This version
also matches the optional Kokoro voice backend's sherpa dependency. The package
has a Windows x64 CPython 3.12 wheel in its release listing; that does not by
itself establish successful native inference on this PC. If setting up Kokoro
too, combine both flags in the same explicit setup command:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-local-windows.ps1 -OptionalOnly -WithKokoro -WithSherpa
```

If the optional package is already installed, explicitly prefetch and validate
the model only:

```powershell
.\.venv-local\Scripts\python.exe -m antitype_local prefetch-optional --sherpa
.\.venv-local\Scripts\python.exe -m antitype_local check-models --sherpa
```

Then select preview provider at launch (example using existing CPU Flite voice):

```powershell
.\start-local.ps1 -Voice flite -Preview sherpa -Preload
```

Choose `-Preview whisper` to return to the existing preview mode; this does not
uninstall or remove the optional assets. The native preview provider runs on
CPU, defaults to two threads, and does not reserve CUDA memory. Config supports
`preview_provider`, `sherpa_path`, and `sherpa_threads` under `[speech]`.

## Model provenance and integrity

The fixed English streaming transducer comes from the Apache-2.0 model repository
[`csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26`](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26/tree/672fbf1b30579d6585301139bb363f42a0ad4a24),
at pinned revision `672fbf1b30579d6585301139bb363f42a0ad4a24`. The staged files
are stored in `data/local-models/sherpa-zipformer-en/` (gitignored). The model
subset is approximately 73 MB of disk storage plus dependency overhead, not a
measured memory requirement. Model files from other variant directories are not
interchangeable. Runtime loads these exact local names:

| File | Published SHA256 (where available) |
| --- | --- |
| `encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx` | `563fde436d16cf7607cf408cd6b30909819d03162652ef389c2450ced3f45ac1` |
| `decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx` | `98da299f471e38bb4e1a8df579b8cc9122d6039576a77e357b3c60f17dd83b02` |
| `joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx` | `d944208d660d67c8d72cd2acaeac971fa5ceb8c80e76c1968148846fedd6e297` |
| `tokens.txt` | Exact pinned source; structured vocabulary verification (IDs 0–501, 502 unique tokens) rather than a published SHA256 |

The asset checker resolves each path inside the local model directory, rejects
network-share/escaping paths, verifies nonempty files and checks all three ONNX
SHA256 hashes before native construction. Tokens are pinned at explicit setup
and checked for the expected vocabulary shape; no publisher SHA256 value for
that small plain-text file was listed. This does not authenticate independently
modified tokens with the same vocabulary shape. Respect Apache-2.0 notices and
retain the model card/metadata for redistributions. No implicit model name lookup,
cloud credentials, downloads, or GPU setup happen during recognition. Use actual
resident files on disk; online-only OneDrive placeholders do not ensure offline
availability.

## Runtime contract and state

The frontend's current transport is bounded accumulated PCM16 WAV snapshots, not
a continuous WebSocket or audio stream. The optional native recognizer is truly
incremental **inside that existing snapshot transport**: the server validates
mono, 16 kHz PCM16 WAV and passes the PCM with a per-recording ID and sequence;
the adapter verifies that each newer snapshot extends the previously accepted
PCM. It stores a digest and byte length, not a second raw PCM copy, and only
passes the newly appended samples to the native `OnlineRecognizer` stream. New
recordings create new native stream state; an initial all-zero recording does not
load weights. A later first nonzero snapshot includes earlier silence and starts
the stream exactly once. Existing native stream state is maintained across
silence while recording.

- Snapshot payload: `{"recording": "<base64 WAV>", "recording_id": "<fresh ID>", "sequence": 1}`.
  IDs are 1–64 ASCII letters/digits/underscores/hyphens, and sequence is a strict
  increasing integer between 1 and 1000. New IDs per recording are mandatory
  for this provider. The ordinary Whisper legacy payload still works.
- JSON response is a whole revisable provisional caption (not an appended delta).
  The browser remains responsible for dismissing late responses on stop/cancel.
- The adapter rejects stale sequence numbers, shrinking buffers and changed
  prefixes without advancing the decoder. Newer identical snapshots return the
  same caption without extra decode. A bounded decoder drain loop avoids a broken
  runtime repeatedly reporting the stream as ready indefinitely.
- The inference lock serializes preview, cancellation and final Whisper turns.
  `/api/partial/reset` with a recording ID releases just that ID, and `/api/turn`
  and conversation reset release current preview state. Recent retired IDs
  (bounded 32-entry replay guard) are rejected even after cancel or after a fresh
  recording has begun. Native failures invalidate that recording; use a fresh ID.
- An inactive session expires on the next provider access after 60 seconds.
  This is lazy expiry, not a background timer; if a browser disappears without
  issuing cancel, bounded native decoder state/caption can remain in memory until
  the next preview/turn/reset or process exit. No audio/transcript persistence
  is introduced. The recognizer weights remain resident for fast next use, but
  no native stream is shared between utterances.

Transport still sends snapshots at the UI's existing bounded cadence and across
loopback only. This makes the underlying compute incremental but does not yet
promise sub-second caption refresh or eliminate repeated HTTP/WAV serialization.
Measure actual caption onset, final delay and memory before changing cadence.

## Validation status

15 GPU-free automated provider tests passed, covering model file paths, checksum
rejection, vocabulary shape, missing package/weights errors, exact local CPU
constructor arguments, PCM normalization and suffix-only forwarding, ordering,
same-length repeats, mutating snapshots, distinct streams, bounded replay and
decoder loops, resets, expiry and silence. Native API calls are mocked; no real
ASR quality or DLL/hardware compatibility conclusion follows from these tests.

The optional package and native model were absent at initial inspection; network
access is restricted in the managed development environment, so no download or
install was performed here. The real sherpa decoder **requires validation** after
explicit setup. No physical microphone is available, so use the standalone
synthetic/local-WAV benchmark first:

```powershell
.\.venv-local\Scripts\python.exe -m unittest discover -s tests -p test_sherpa_preview.py -v
.\.venv-local\Scripts\python.exe .\tests\benchmark_streaming_stt.py --self-test
.\.venv-local\Scripts\python.exe .\tests\benchmark_streaming_stt.py --provider sherpa
.\.venv-local\Scripts\python.exe .\tests\benchmark_streaming_stt.py --provider whisper
```

Use the same authorized 16 kHz mono PCM16 WAV and reference words for both
providers to compare timing/accuracy. Benchmark's virtual audio timeline is not
microphone/browser latency; repeat a browser smoke test and collect cold/warm
CPU RAM/RTX VRAM measurements with Ollama resident. See also
[`LIVE_TRANSCRIPTION_PLAN.md`](LIVE_TRANSCRIPTION_PLAN.md) for additional gates.

Primary implementation references: pinned [PyPI 1.12.28 release](https://pypi.org/project/sherpa-onnx/1.12.28/),
[sherpa Python online recognition example](https://github.com/k2-fsa/sherpa-onnx/blob/master/python-api-examples/online-decode-files.py),
[model catalog](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/online-transducer/index.html),
and the publisher's [encoder](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26/blob/main/encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx),
[decoder](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26/blob/main/decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx),
[joiner](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26/blob/main/joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx)
and [token](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26/blob/main/tokens.txt) listings.
