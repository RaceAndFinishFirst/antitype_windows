"""Run using python -m antitype_local (the cloud runtime is not imported)."""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import logging
import os
from pathlib import Path
import re
import sys
import webbrowser
from .audio import cuda_check, QwenVoice, SystemVoice, FliteVoice, offline_environment, read_wav
from .brain import OllamaBrain
from .config import load_config
from .runtime import Conversation
from .server import LocalServer


def prefetch(cfg, include_qwen: bool):
    # Only this explicitly requested command contacts a model hub.
    from huggingface_hub import snapshot_download
    for repo, location in [(cfg.whisper_repo, cfg.whisper_path)] + ([(cfg.qwen_repo, cfg.qwen_path)] if include_qwen else []):
        path = cfg.path(location)
        path.mkdir(parents=True, exist_ok=True)
        print(f"Downloading {repo} -> {path}", flush=True)
        snapshot_download(repo_id=repo, local_dir=str(path))
    print(f"For the brain, run: ollama pull {cfg.model}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Antitype local-only runtime")
    parser.add_argument("--config", type=Path, default=Path("antitype-local.toml"))
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("prefetch", help="Explicitly download local model weights")
    setup.add_argument("--qwen", action="store_true", help="Also download Qwen voice cloning weights")
    sub.add_parser("gpu-check", help="Run a CUDA tensor operation and report VRAM")
    sub.add_parser("doctor", help="Check local model installation and voice references")
    serve = sub.add_parser("serve", help="Start the loopback-only assistant")
    serve.add_argument("--voice", choices=["qwen", "system", "flite", "off"])
    serve.add_argument("--model", help="Use an explicitly selected installed local Ollama model for this session")
    serve.add_argument("--no-browser", action="store_true")
    smoke = sub.add_parser("smoke", help="Run one actual local text turn and optionally validate synthesized WAV audio")
    smoke.add_argument("--model", help="Use an explicitly selected installed local Ollama model for this test")
    smoke.add_argument("--voice", choices=["system", "qwen", "flite", "off"], default="off")
    smoke.add_argument("--synthetic-audio", action="store_true", help="Also validate actual Whisper transcription using a locally synthesized test phrase")
    test = sub.add_parser("test-voice", help="Generate a local voice sample and report duration")
    test.add_argument("--provider", choices=["system", "qwen", "flite"], default="qwen")
    test.add_argument("--text", default="Hello, I am Antitype, running locally on your computer.")
    test.add_argument("--out", type=Path, default=Path("data/local-voice-test.wav"))
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
        if args.command == "prefetch":
            prefetch(cfg, args.qwen)
        elif args.command == "gpu-check":
            _, stats = cuda_check(cfg.min_free_vram_gib, kernel=True)
            print(json.dumps({**stats, "kernel_test":"passed"}, indent=2))
        elif args.command == "doctor":
            offline_environment()
            checks = {}
            try:
                OllamaBrain(cfg).ensure_local_model()
                checks["ollama"] = "ready"
            except RuntimeError as exc:
                checks["ollama"] = str(exc)
            checks["whisper"] = "ready" if (cfg.path(cfg.whisper_path)/"model.bin").exists() else "missing; run prefetch"
            checks["voice"] = cfg.voice_provider
            if cfg.voice_provider == "qwen":
                checks["qwen"] = "files present" if all(p.is_file() for p in (cfg.path(cfg.qwen_path)/"config.json", cfg.path(cfg.reference_audio), cfg.path(cfg.reference_transcript))) else "missing weights or reference; see LOCAL.md"
            print(json.dumps(checks, indent=2))
            if checks["ollama"] != "ready" or checks["whisper"] != "ready" or checks.get("qwen", "files present") != "files present":
                return 1
        elif args.command == "smoke":
            cfg = replace(cfg, model=args.model or cfg.model, voice_provider=args.voice).validated()
            conversation = Conversation(cfg)
            if args.synthetic_audio:
                sample = FliteVoice(cfg).synthesize("Reply with only the words local okay.")
                result = conversation.turn(audio=sample)
            else:
                result = conversation.turn(text="Reply with only the words: LOCAL OK.")
            audio = result["audio"]
            normalized_reply = " ".join(re.sub(r"[^a-z0-9 ]", " ", result["reply"].casefold()).split())
            report = {"model":cfg.model, "voice":cfg.voice_provider, "brain":"passed" if normalized_reply in {"local ok", "local okay"} else "unexpected response", "timing":result["timing"],
                      "reply_chars":len(result["reply"]), "voice_status":"not requested"}
            if args.synthetic_audio:
                recognized = result["transcript"].casefold()
                report["transcription"] = "passed" if "local" in recognized and ("okay" in recognized or "ok" in recognized) else "failed"
            if cfg.voice_provider != "off":
                if audio:
                    pcm, rate = read_wav(audio, 120, force_16k=False)
                    report.update(voice_status="passed", audio_seconds=round(len(pcm)/2/rate, 2), sample_rate=rate)
                else:
                    report.update(voice_status="failed", warning=result["warning"])
            print(json.dumps(report, indent=2))
            return int(report["brain"] != "passed" or report["voice_status"] == "failed" or report.get("transcription") == "failed")
        elif args.command == "test-voice":
            import time
            import wave
            from io import BytesIO
            offline_environment()
            start = time.perf_counter()
            provider = {"system":SystemVoice, "qwen":QwenVoice, "flite":FliteVoice}[args.provider]
            audio = provider(cfg).synthesize(args.text)
            elapsed = time.perf_counter() - start
            with wave.open(BytesIO(audio)) as w:
                seconds = w.getnframes()/w.getframerate()
            output = args.out.resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(audio)
            print(f"{output}: {seconds:.2f}s audio, {elapsed:.2f}s generation; RTF {elapsed/seconds:.2f}")
        elif args.command == "serve":
            cfg = replace(cfg, voice_provider=args.voice or cfg.voice_provider, model=args.model or cfg.model).validated()
            with LocalServer(Conversation(cfg)) as server:
                print(f"Antitype Local: {server.origin}\nNo cloud APIs. Ctrl+C stops the server.", flush=True)
                if not args.no_browser:
                    webbrowser.open(server.origin)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
    except (RuntimeError, ValueError, ImportError, OSError) as exc:
        print(f"Antitype: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
