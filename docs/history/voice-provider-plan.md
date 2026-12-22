# Antitype: reference-free English voice provider plan

> **Kept for history.** The Kokoro voice recommended here is built and tested. For how it works now, see [KOKORO_LOCAL.md](../../KOKORO_LOCAL.md).

Research date: 2026-12-21. Target: native 64-bit Windows, Python 3.12, NVIDIA RTX 3060 (12 GB VRAM). This is a proposed milestone, not an installed or hardware-validated implementation. No new provider, package, or checkpoint was downloaded during this research.

## Recommendation

Keep the verified CPU Flite fallback and text-only mode; keep Windows SAPI as an optional fallback (it has not yet passed real synthesis in the managed test environment). Prioritize **Kokoro ONNX on CPU** as the low-startup-cost, natural-voice candidate and **Qwen3-TTS 0.6B CustomVoice** as the optional higher-resource GPU voice candidate. Evaluate Piper as the smaller CPU backup. The default visible voice remains unchanged until real samples are generated, heard, and approved.

The user has no mic/webcam. Every new candidate below speaks typed assistant responses using built-in voices and requires no recording. Voice cloning remains an optional, separate feature for an authorized sample. No cloud service, account, or inference fee is required when the local checkpoint/dependencies have been cached.

## Provider comparison

| Provider | English voice audition shortlist | Published artifact size (not RAM/VRAM) | Dependencies / trade-off |
| --- | --- | --- | --- |
| Kokoro 82M, sherpa-onnx CPU, v1.0 model | af_heart (ID 3), af_bella (2), am_michael (16), am_onyx (17), bf_emma (21) | Model ONNX ~310 M and voice bank ~26 M, plus data and runtime | CPU inference; no CUDA/PyTorch required for this ONNX path. Exact package and model compatibility must be tested. Existing phonemizer licensing requires review. |
| Qwen3-TTS-12Hz-0.6B-CustomVoice | Aiden (US English), Ryan (English) | 2.5 GB checkpoint repository, including speech tokenizer | CUDA PyTorch + qwen-tts; Windows GPU fit and startup speed untested. Start here before the bigger GPU models. Apache-2.0 code and checkpoint metadata. |
| Qwen3-TTS-12Hz-1.7B-CustomVoice | Same native-English shortlist | 4.52 GB checkpoint repository | Same runtime, more weights; optional quality comparison only after 0.6B succeeds. Apache-2.0 checkpoint metadata. |
| Piper (OHF-Voice/piper1-gpl), CPU | en_US-lessac-medium; review model card before any distribution | 63.2 MB ONNX + 4.89 kB config; piper-tts 1.9.2 win_amd64 wheel 34.8 MB before dependencies | CPU ONNX Runtime; persistent engine; optional GPU path unnecessary here. GPL-3.0 runtime; checkpoint/dataset licensing separate. |
| Existing Flite / SAPI / off | Existing fallback voices | Already present or installed locally | Preserve as recovery paths if optional provider unavailable. |

These are published file sizes for the named artifacts, not estimates of total install disk, CPU memory, GPU allocation, model loading time, or speed on this computer. Packages, temporary downloads, extraction, caches and driver libraries can increase actual disk use. No new provider latency or audio quality has been measured on the user's hardware.

References: [Kokoro model](https://huggingface.co/hexgrad/Kokoro-82M), [sherpa-onnx Kokoro packages and speaker IDs](https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/kokoro.html), [Qwen upstream](https://github.com/QwenLM/Qwen3-TTS), [Qwen 0.6B files](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice/tree/main), [Qwen 1.7B files](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice/tree/main), [Piper lessac files](https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_US/lessac/medium), [Piper PyPI](https://pypi.org/project/piper-tts/).

## Milestone A: CPU Kokoro profile

1. Prototype outside the active application process/venv first, then pin the validated packages in a separate optional dependency file. A known published Windows x64 CPython 3.12 wheel is sherpa-onnx==1.12.28 ([PyPI files](https://pypi.org/project/sherpa-onnx/1.12.28/)); this is a candidate compatibility pin, not a recommendation to use an outdated package without security/licensing review. Check the newer package release and phonemization API before selecting the final version.
2. Start with documented Kokoro v1.0 ONNX package, using its exact speaker ID table, English lexicon, and bundled data. Newer v1.1 and INT8 packages exist; their speaker IDs/model input assumptions must not be copied from v1.0. Use the exact asset from the upstream [Kokoro model docs](https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/kokoro.html). Fetch during explicit setup/prefetch only, with retry/resume, SHA-256 verification, safe extraction, and a verified manifest. Keep data in a new ignored directory under data/local-models/; never overwrite the Whisper or cloning checkpoint.
3. Use the upstream offline TTS Python API example from that same release. Configure the CPU provider, model.onnx, voices.bin, tokens.txt, espeak-ng-data and US-English lexicon. Begin with two CPU threads as an untested tuning choice, evaluate larger counts only if throughput benefits without worsening UI and STT latency. For v1.0 select speaker ID 3 (af_heart) as the first audition; use 16 (am_michael) as a second voice. No voice is finalized without listening. Permit IDs 2, 3, 16, 17, 21 only initially; expose friendly displayed names, not arbitrary paths. Preserve native US/UK English, never auto-select a language.
4. Add a lazy, long-lived KokoroVoice implementation with synthesize(text) -> WAV bytes matching the existing provider contract. Validate every returned sample rate, finite nonempty audio, size bounds, convert clipped float waveform to PCM16 WAV, and surface meaningful backend errors. Load once per process and explicitly unload when requested/at shutdown. Encode and return sample rate from provider, not a presumed fixed value.
5. Wire proposed provider name kokoro into config validation, runtime factory, CLI and start-local.ps1 only after mocked and real tests pass. Add an explicit setup switch (proposed -WithKokoro), not a required package of typed-only setup. Keep settings for preset name, CPU thread count and local model directory; store stable name -> release-specific ID mapping. Disallow implied automatic downloads in the app. Leave the current Ollama keep_alive policy undisturbed for this CPU provider.
6. License decision gate: upstream Kokoro model metadata is Apache-2.0 and sherpa-onnx project's own code is Apache-2.0, but this particular older integration uses eSpeak NG/piper-phonemize. The maintainers have identified GPL concerns and discuss removing those dependencies ([upstream issue #3731](https://github.com/k2-fsa/sherpa-onnx/issues/3731)); do not infer a permissive combined binary merely from the top-level licenses. For an actively distributed Antitype package, review the complete dependency and voice/model notices and current phonemization API, or choose the Qwen optional path instead. Local experiments are not a redistribution authorization.

## Milestone B: GPU Qwen CustomVoice profile

The branch already has QwenVoice for Base-model cloning, requiring voice_ref.wav and voice_ref.txt. The installed local profile currently references Qwen/Qwen3-TTS-12Hz-0.6B-Base in data/local-models/qwen-tts and its setup pins qwen-tts==0.1.1, torch==2.8.0 and torchaudio==2.8.0 (CUDA 12.8 wheel index). Do not repurpose this directory for CustomVoice or silently change the existing cloning preset.

Use a separate checkpoint such as data/local-models/qwen-tts-customvoice-0.6b and an explicit provider name qwen-custom. Upstream [Qwen3-TTS instructions](https://github.com/QwenLM/Qwen3-TTS) recommend an isolated Python 3.12 environment; [PyTorch Windows installation guidance](https://docs.pytorch.org/get-started/locally/) documents CUDA wheels. Start from existing matched torch/torchaudio pins only if they work with the selected qwen-tts release and driver; verify pip check, torch.cuda.is_available(), device name, CUDA runtime version, and available VRAM before attempting inference. Do not add FlashAttention compilation as a required Windows step. Continue the branch's existing sdpa attention path and torch.bfloat16 when supported, otherwise torch.float16; this path needs a real CustomVoice smoke test.

Illustrative API shape to implement only after the local checkpoint is verified:

    model = Qwen3TTSModel.from_pretrained(
        str(customvoice_path), device_map="cuda:0",
        dtype=dtype, attn_implementation="sdpa"
    )
    waves, rate = model.generate_custom_voice(
        text=chunk, language="English", speaker="Aiden"
    )

Use get_supported_speakers()/get_supported_languages() to validate chosen preset and explicit English at load time. Ryan is the alternate native-English preset; other built-in speakers are native in different languages. Omit optional instruction/style for the 0.6B first pass, and do not promise controllability parity across model sizes. The official 1.7B CustomVoice supports instruction-based control; VoiceDesign 1.7B is a separate experimental route to a voice from a text description. Neither is required for this milestone.

Preserve bounded text splitting, output limits, error handling and existing CUDA cleanup; treat qwen-custom as consuming the same exclusive-GPU resource as qwen. Initially keep the branch's conservative CUDA preflight/free-VRAM check (4.5 GiB for voice today, an existing policy not a vendor minimum), serialize GPU inference, unload Ollama before CUDA speech, and release the TTS model after each turn as today. Do not assume both GPU models can stay resident just because their checkpoint files add to less than 12 GB; actual runtime allocations, KV cache, activations and other GPU users matter. Gather a memory trace and then tune a separate retention policy only with sufficient measured headroom. The user's cold-start concern makes this a secondary choice until timing data proves otherwise.

Add explicit setup/prefetch selection for CustomVoice in its own directory, preserve existing Base cloning setup, pin validated Hugging Face checkpoint revision and verify files. Never use a remote inference API or a runtime download fallback. For setup, model provisioning needs network once; cached runtime must work without network. Respect Apache-2.0 notices and audit dependencies before bundling.

## Milestone C: smaller CPU Piper backup

The maintained OHF Piper is distinct from the retired historical repository. Its current [Python API](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/API_PYTHON.md) supports a resident PiperVoice, WAV synthesis, and sentence-chunk generation. The current 1.9.2 Windows x64 stable-ABI wheel is compatible with Python 3.12 as a packaging candidate. Using its CPU default avoids adding onnxruntime-gpu. Example API concept:

    from piper_tts import PiperVoice
    voice = PiperVoice.load(str(model_path))
    # voice.synthesize_wav(text, wav_file) or voice.synthesize(text)

Acquire both matching .onnx and .onnx.json in a separate directory. Avoid repeatedly invoking the CLI per spoken sentence (repeated startup costs); reuse a single instance. Implement the same WAV bytes contract and optionally use sentence chunks later. Keep it opt-in until license review: OHF Piper is GPL-3.0 and includes eSpeak NG; [Piper licensing/commercial guidance](https://github.com/OHF-Voice/piper1-gpl) links the provider's current policies. Although the aggregate piper-voices repository displays MIT metadata, the exact [lessac model card](https://huggingface.co/rhasspy/piper-voices/blob/main/en/en_US/lessac/medium/MODEL_CARD) separately links a dataset license that must be reviewed before redistribution/commercial deployment. Do not infer rights from the aggregate repository label or use an obsolete runtime to bypass obligations.

## Acceptance and measured comparison

- Unit tests: provider allowlist; local-path-only validation; English speaker mapping; WAV decode/mono PCM16/rate; empty and invalid input; output caps; optional import missing; missing checkpoint; mocked CUDA failure; cancellation/timeout/release; CPU provider does not evict Ollama; both CUDA Qwen variants preserve serialized, conservative GPU eviction policy; all existing modes still run. Tests must not trigger downloads.
- Real offline tests when packages/models are explicitly provisioned: run the same three fixed text samples (short confirmation; medium natural conversational reply; dates/acronyms/numbers) through each provider from a cold process and three subsequent warm turns. Test full typed conversation (no mic/webcam) and compare existing Flite. Save temporary WAVs for listening and machine-check nonempty, finite valid PCM. English-only output and comprehensible pronunciation are mandatory.
- Log model load time, generation time, audio length and real-time factor (= generation seconds / audio seconds), typed-submit-to-first-audio time, total response time, CPU RAM peak and peak/available GPU VRAM. Cold start must be separately reported, since it is the user's majority workload. CPU TTS and live preview STT may contend for cores; test that combination explicitly. Check Ollama stays loaded on CPU-provider turns and is safely released for CUDA turns. Compare without startup time hidden inside a warm measurement.
- Use audible voice comparison for the same text; artificial voice identity, gender and accent choice remain the user's preference. Start with af_heart and am_michael for Kokoro, and Aiden/Ryan for Qwen. No user recording is required. Actual speaker playback still needs the user's listening check.
- Acceptance: no cloud network calls or API keys during assistant inference; no regression in the existing automated suite; no interrupted user session or unplanned model overwrite; stable hardware operation with no OOM or audio errors over repeated turns. Prioritize lowest cold typed-to-audio latency among voices the user approves. Proposed performance goals must be chosen from measured results, not quoted benchmark claims.
- Document exact runtime pins, model revisions, install/cache sizes, notices, failure modes, measurements and reproducible launch commands in VALIDATION_WINDOWS.md and LOCAL.md at implementation time. The draft PR stays unmerged until hardware validation is complete.

This plan does not assert that any new voice has run locally, that CPU quality will beat Qwen, or that 12 GB VRAM is sufficient to co-reside all providers. It deliberately leaves model download and voice choice to the next explicitly validated change rather than adding unnecessary setup work today.
