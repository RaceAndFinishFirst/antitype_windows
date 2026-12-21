"""Run using python -m antitype_local (the cloud runtime is not imported)."""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import logging
import os
from pathlib import Path
import sys
import webbrowser
from .audio import cuda_check, QwenVoice, WhisperSTT, offline_environment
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
    serve.add_argument("--voice", choices=["qwen", "system", "off"])
    serve.add_argument("--no-browser", action="store_true")
    test = sub.add_parser("test-voice", help="Generate a local Qwen voice sample and report duration")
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
        elif args.command == "test-voice":
            import time
            import wave
            from io import BytesIO
            offline_environment()
            start = time.perf_counter()
            audio = QwenVoice(cfg).synthesize(args.text)
            elapsed = time.perf_counter() - start
            with wave.open(BytesIO(audio)) as w:
                seconds = w.getnframes()/w.getframerate()
            output = args.out.resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(audio)
            print(f"{output}: {seconds:.2f}s audio, {elapsed:.2f}s generation; RTF {elapsed/seconds:.2f}")
        elif args.command == "serve":
            if args.voice:
                cfg = replace(cfg, voice_provider=args.voice).validated()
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
