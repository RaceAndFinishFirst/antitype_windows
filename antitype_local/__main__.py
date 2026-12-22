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
import time
import webbrowser
from .audio import cuda_check, has_voice_reference, QwenVoice, SystemVoice, FliteVoice, offline_environment, read_wav
from .brain import OllamaBrain
from .config import load_config
from .personal import Personal
from .runtime import Conversation
from .server import LocalServer


def prefetch(cfg, include_qwen: bool):
    # Only this explicitly requested command contacts a model hub.
    # Plain HTTP downloads continue from the partial file; the hub's Xet transfers start over.
    os.environ["HF_HUB_DISABLE_XET"] = "1"
    from .pinned_models import download_model
    for repo, location in [(cfg.whisper_repo, cfg.whisper_path)] + ([(cfg.qwen_repo, cfg.qwen_path)] if include_qwen else []):
        path = cfg.path(location)
        print(f"Downloading {repo} -> {path}", flush=True)
        for wait in (3, 10, 30, 60, None):
            try:
                download_model(repo, path)
                break
            except RuntimeError:  # A checksum mismatch; trying again can't help.
                raise
            except Exception as exc:  # The hub raises its HTTP library's own errors.
                if wait is None:
                    raise RuntimeError(f"Download of {repo} did not finish; run it again to continue: {exc}") from exc
                print(f"The download stopped ({type(exc).__name__}). Continuing in {wait} seconds.", flush=True)
                time.sleep(wait)
    print(f"For the brain, run: ollama pull {cfg.model}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Antitype local-only runtime")
    parser.add_argument("--config", type=Path, default=Path("antitype-local.toml"))
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("prefetch", help="Explicitly download local model weights")
    setup.add_argument("--qwen", action="store_true", help="Also download Qwen voice cloning weights")
    optional = sub.add_parser("prefetch-optional", help="Explicitly download and verify optional English models")
    optional.add_argument("--kokoro", action="store_true")
    optional.add_argument("--sherpa", action="store_true")
    check = sub.add_parser("check-models", help="Check optional local CPU provider assets; no downloads")
    check.add_argument("--kokoro", action="store_true")
    check.add_argument("--sherpa", action="store_true")
    sub.add_parser("gpu-check", help="Run a CUDA tensor operation and report VRAM")
    sub.add_parser("doctor", help="Check local model installation and voice references")
    serve = sub.add_parser("serve", help="Start the loopback-only assistant")
    serve.add_argument("--voice", choices=["qwen", "system", "flite", "kokoro", "off"])
    serve.add_argument("--preview", choices=["whisper", "sherpa"], help="Choose local live caption provider")
    serve.add_argument("--preload-brain", action="store_true", default=None, help="Warm the model in the background at startup (CPU voice/text only)")
    serve.add_argument("--model", help="Use an explicitly selected installed local Ollama model for this session")
    serve.add_argument("--face", action="store_true", default=None, help="Show the optional lifelike face instead of the robot")
    serve.add_argument("--ignore-web-settings", action="store_true", help="Start with CLI/config/tray settings instead of browser preferences")
    serve.add_argument("--no-browser", action="store_true")
    serve.add_argument("--connect", "--phone", dest="phone", action="store_true", help="Enable Global Connect on your own Tailscale devices; see PHONE.md")
    serve.add_argument("--pair-connect", "--pair-phone", dest="pair_phone", action="store_true", help="Like --connect, and show a code to pair another device")
    face = sub.add_parser("face-check", help="Render one sample with the lifelike face and report its speed")
    face.add_argument("--wav", type=Path, help="Speech to use instead of the built-in sample")
    face.add_argument("--half-rate", action="store_true", help="Render every second frame, as with the cloned voice")
    face.add_argument("--out", type=Path, help="New MP4 filename (existing files are never overwritten)")
    smoke = sub.add_parser("smoke", help="Run one actual local text turn and optionally validate synthesized WAV audio")
    smoke.add_argument("--model", help="Use an explicitly selected installed local Ollama model for this test")
    smoke.add_argument("--voice", choices=["system", "qwen", "flite", "kokoro", "off"], default="off")
    smoke.add_argument("--synthetic-audio", action="store_true", help="Also validate actual Whisper transcription using a locally synthesized test phrase")
    test = sub.add_parser("test-voice", help="Generate a local voice sample and report duration")
    test.add_argument("--provider", choices=["system", "qwen", "flite", "kokoro"], default="qwen")
    test.add_argument("--speaker", choices=["af_heart", "af_bella", "am_michael", "am_onyx", "bf_emma"], help="Kokoro English speaker preset")
    test.add_argument("--text", default="Hello, I am Antitype, running locally on your computer.")
    test.add_argument("--out", type=Path, help="New WAV filename (existing files are never overwritten)")
    hands = sub.add_parser("hands", help="Experimental: let a local vision model use this Windows PC")
    hands.add_argument("--task", help="What to do, in plain words")
    hands.add_argument("--check", action="store_true", help="Test the screenshot and emergency stop only; no clicks, typing or model")
    hands.add_argument("--dry-run", action="store_true", help="Show the first step the model would take, without doing it")
    hands.add_argument("--auto", action="store_true", help="Don't ask before each step")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
        if args.command == "prefetch":
            prefetch(cfg, args.qwen)
        elif args.command in {"prefetch-optional", "check-models"}:
            if not args.kokoro and not args.sherpa:
                raise ValueError("Select --kokoro, --sherpa, or both.")
            if args.command == "prefetch-optional":
                from .optional_models import prefetch_kokoro, prefetch_sherpa, optional_setup_lock
                with optional_setup_lock(cfg):
                    if args.kokoro:
                        prefetch_kokoro(cfg)
                    if args.sherpa:
                        prefetch_sherpa(cfg)
            else:
                offline_environment()
                import importlib.util
                if importlib.util.find_spec("sherpa_onnx") is None:
                    raise ImportError("Optional sherpa-onnx dependency is not installed. Run setup-local-windows.ps1 with -WithKokoro or -WithSherpa.")
                if args.kokoro:
                    from .kokoro import check_kokoro_assets
                    check_kokoro_assets(cfg)
                    print("Kokoro assets present; native inference still needs test-voice.")
                if args.sherpa:
                    from .streaming_stt import check_sherpa_assets
                    check_sherpa_assets(cfg.path(cfg.sherpa_path))
                    print("Sherpa assets verified; native incremental inference still needs the benchmark.")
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
                checks["qwen"] = "files present" if (cfg.path(cfg.qwen_path)/"config.json").is_file() and has_voice_reference(cfg) else "missing weights or reference; see LOCAL.md"
            if cfg.voice_provider == "kokoro" or cfg.preview_provider == "sherpa":
                import importlib.util
                checks["sherpa_onnx"] = "ready" if importlib.util.find_spec("sherpa_onnx") is not None else "missing optional dependency"
            if cfg.voice_provider == "kokoro":
                from .kokoro import check_kokoro_assets
                try:
                    check_kokoro_assets(cfg)
                    checks["kokoro"] = "files present"
                except (RuntimeError, ValueError, OSError) as exc:
                    checks["kokoro"] = str(exc)
            if cfg.preview_provider == "sherpa":
                from .streaming_stt import check_sherpa_assets
                try:
                    check_sherpa_assets(cfg.path(cfg.sherpa_path))
                    checks["sherpa"] = "files present"
                except (RuntimeError, ValueError, OSError) as exc:
                    checks["sherpa"] = str(exc)
            print(json.dumps(checks, indent=2))
            if (checks["ollama"] != "ready" or checks["whisper"] != "ready" or checks.get("qwen", "files present") != "files present"
                    or checks.get("kokoro", "files present") != "files present" or checks.get("sherpa", "files present") != "files present"
                    or checks.get("sherpa_onnx", "ready") != "ready"):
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
            import wave
            from io import BytesIO
            offline_environment()
            if args.speaker is not None and args.provider != "kokoro":
                raise ValueError("--speaker is only available for the Kokoro voice provider.")
            cfg = replace(cfg, voice_provider=args.provider, kokoro_speaker=args.speaker or cfg.kokoro_speaker).validated()
            start = time.perf_counter()
            if args.provider == "kokoro":
                from .kokoro import KokoroVoice
                provider = KokoroVoice
            else:
                provider = {"system":SystemVoice, "qwen":QwenVoice, "flite":FliteVoice}[args.provider]
            audio = provider(cfg).synthesize(args.text)
            elapsed = time.perf_counter() - start
            with wave.open(BytesIO(audio)) as w:
                seconds = w.getnframes()/w.getframerate()
            output = (args.out or Path(f"data/local-voice-test-{args.provider}-{time.time_ns()}.wav")).resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("xb") as file:
                file.write(audio)
            print(f"{output}: {seconds:.2f}s audio, {elapsed:.2f}s generation; RTF {elapsed/seconds:.2f}")
        elif args.command == "hands":
            from .hands import run_command
            return run_command(cfg, task=args.task, auto=args.auto, dry_run=args.dry_run, check=args.check)
        elif args.command == "face-check":
            from .face import private_folder, run_check
            return run_check(cfg, args.out or private_folder(cfg) / f"face-check-{time.time_ns()}.mp4", args.wav, args.half_rate)
        elif args.command == "serve":
            cfg = replace(cfg, voice_provider=args.voice or cfg.voice_provider, model=args.model or cfg.model,
                          preview_provider=args.preview or cfg.preview_provider,
                          face_enabled=args.face or cfg.face_enabled,
                          preload_brain=cfg.preload_brain if args.preload_brain is None else args.preload_brain).validated()
            launch_cfg = cfg
            if not args.ignore_web_settings:
                from .web_settings import apply_saved
                cfg = apply_saved(cfg)
            face = None
            if cfg.face_enabled:
                from .face import Face
                face = Face(cfg)
            with LocalServer(Conversation(cfg, personal=Personal(cfg)), face=face, settings_defaults=launch_cfg) as server:
                server.conversation.start_preload()
                if face is not None:
                    face.start()
                print(f"Antitype Local: {server.origin}\nStage for OBS:  {server.origin}/stage\nNo cloud APIs. Ctrl+C stops the server.", flush=True)
                if args.phone or args.pair_phone:
                    from .phone import start_phone
                    start_phone(server, new_phone=args.pair_phone)
                if not args.no_browser:
                    webbrowser.open(server.origin)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    if face is not None:
                        face.stop()
    except (RuntimeError, ValueError, ImportError, OSError) as exc:
        print(f"Antitype: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
