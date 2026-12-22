"""Antitype CLI: `antitype onboard`, `antitype prefetch`, `antitype test-voice`, `antitype serve`, `antitype spawn`."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any
import uuid

from antitype.config import AntitypeConfig, load_config, resolve_config_path, resolve_env

logger = logging.getLogger("antitype.cli")

_REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class _SpawnOptions:
    task: str
    no_hands: bool
    max_steps: int
    greeting: str
    avatar_id: str
    ephemeral_avatar_id: str = ""
    prewarmed_synth: Any = None
    prewarmed_vad: Any = None
    prewarmed_stt: Any = None


def _inspect_voice_ref(wav_path: Path, expected_sr: int) -> tuple[bool, bool, str]:
    """Return (exists_ok, format_ok, summary) for the reference voice sample."""
    if not wav_path.is_file():
        return (False, False, "MISSING")
    try:
        import soundfile as sf

        info = sf.info(str(wav_path))
        sr = int(info.samplerate)
        ch = int(info.channels)
        dur = float(info.duration)
        issues: list[str] = []
        if sr != expected_sr:
            issues.append(f"sample rate {sr} Hz (expected {expected_sr} Hz)")
        if ch != 1:
            issues.append(f"{ch} channels (mono recommended)")
        if dur < 3.0 or dur > 30.0:
            issues.append(f"duration {dur:.1f}s (8-12s recommended)")
        detail = f"{sr} Hz, {ch}ch, {dur:.1f}s"
        if issues:
            return (True, False, f"{detail} — {'; '.join(issues)}")
        return (True, True, f"OK ({detail})")
    except Exception as exc:
        return (False, False, f"UNREADABLE ({exc})")


def _resolve_avatar_id(cfg: AntitypeConfig) -> str:
    return (os.environ.get("ANAM_AVATAR_ID") or "").strip() or cfg.avatar.avatar_id.strip()


def _dir_has_model_weights(model_dir: Path) -> bool:
    """Verify a local model/snapshot directory has config.json and complete weight files."""
    if not model_dir.is_dir():
        return False
    if not (model_dir / "config.json").is_file():
        return False
    index_path = model_dir / "model.safetensors.index.json"
    if index_path.is_file():
        try:
            index_data = json.loads(index_path.read_text(encoding="utf-8"))
            weight_map = index_data.get("weight_map")
            if isinstance(weight_map, dict) and weight_map:
                shards = {str(v) for v in weight_map.values() if v}
                return all((model_dir / shard).is_file() for shard in shards)
        except (OSError, json.JSONDecodeError):
            return False
    return any(model_dir.glob("*.safetensors")) or any(model_dir.glob("*.npz")) or (model_dir / "model.bin").is_file()


def _is_hf_model_cached(model_id: str) -> bool | None:
    """Check whether a Hugging Face model's config and weights are present in local cache."""
    local_dir = Path(model_id).expanduser()
    if local_dir.exists():
        return _dir_has_model_weights(local_dir)
    try:
        from huggingface_hub import snapshot_download

        snap_dir = Path(
            snapshot_download(
                repo_id=model_id,
                allow_patterns=["*.json", "*.safetensors", "*.npz", "*.bin"],
                local_files_only=True,
            )
        )
        return _dir_has_model_weights(snap_dir)
    except Exception as exc:
        name = type(exc).__name__
        if name in (
            "LocalEntryNotFoundError",
            "IncompleteSnapshotError",
            "HFValidationError",
            "RepositoryNotFoundError",
        ) or isinstance(exc, (FileNotFoundError, OSError)):
            return False
        return None


def run_preflight(
    cfg: AntitypeConfig,
    *,
    snap_avatar: bool = False,
    no_hands: bool = False,
) -> tuple[list[str], list[str]]:
    """Fast fail-early validation before spawning a live session."""
    errors: list[str] = []
    warnings: list[str] = []

    for env_key in (
        cfg.livekit.url_env,
        cfg.livekit.api_key_env,
        cfg.livekit.api_secret_env,
        cfg.anthropic.api_key_env,
        cfg.avatar.api_key_env,
    ):
        if not os.environ.get(env_key, "").strip():
            errors.append(f"Missing required env var {env_key} (set it in .env or your shell).")

    avatar_id = _resolve_avatar_id(cfg)
    if not snap_avatar and not avatar_id:
        errors.append(
            "Missing Anam avatar_id (set [avatar].avatar_id in antitype.toml, ANAM_AVATAR_ID, or pass --snap-avatar)."
        )

    ref_audio = cfg.resolve_path(cfg.voice.ref_audio)
    ref_text = cfg.resolve_path(cfg.voice.ref_text_path)
    wav_exists, wav_fmt_ok, wav_msg = _inspect_voice_ref(ref_audio, cfg.voice.sample_rate)
    if not wav_exists:
        errors.append(f"Voice reference audio invalid/missing ({ref_audio}): {wav_msg}")
    elif not wav_fmt_ok:
        warnings.append(f"Voice reference audio ({ref_audio}): {wav_msg}")

    if cfg.voice.clone_mode.strip().lower() == "icl":
        if not ref_text.is_file() or not ref_text.read_text(encoding="utf-8").strip():
            errors.append(f"Voice reference transcript missing or empty: {ref_text}")

    has_ffmpeg = shutil.which("ffmpeg") is not None
    if snap_avatar and not has_ffmpeg:
        errors.append("ffmpeg not found on PATH (required for --snap-avatar).")

    if sys.platform == "win32":
        from antitype.cuda_runtime import check_cuda

        try:
            check_cuda(cfg.voice.device, cfg.voice.min_free_vram_gib)
        except (RuntimeError, ValueError) as exc:
            errors.append(str(exc))
        if not no_hands:
            if not cfg.windows_hands.enabled:
                errors.append(
                    "Windows desktop control is off. Use --no-hands for voice/avatar mode, or read "
                    "WINDOWS.md and set enabled = true under [windows.hands] in antitype.toml."
                )
            else:
                warnings.append("Desktop control is on. Press Ctrl+Alt+Backspace to stop it at any time.")
        if snap_avatar:
            errors.append("Windows webcam capture is not yet supported. Use snap-avatar --image PATH first.")
    elif not no_hands:
        try:
            from antitype.hands.desktop import MacDesktopController

            perms = MacDesktopController.permission_status()
            missing_perms = [
                label
                for key, label in (
                    ("screen_recording", "Screen & System Audio Recording"),
                    ("accessibility", "Accessibility"),
                    ("input_monitoring", "Input Monitoring (for Cmd+Shift+Esc kill-switch)"),
                )
                if not perms.get(key, False)
            ]
            if missing_perms:
                warnings.append(
                    "macOS privacy permissions not yet granted for this terminal: "
                    + ", ".join(missing_perms)
                    + ". Enable in System Settings -> Privacy & Security."
                )
        except Exception as exc:
            warnings.append(f"Could not verify macOS permissions ({exc}).")

    uncached = [
        model_id
        for model_id in (cfg.voice.model, cfg.stt.model)
        if _is_hf_model_cached(model_id) is False
    ]
    if uncached:
        warnings.append(
            "Local speech models not yet cached ("
            + ", ".join(uncached)
            + "). Run `uv run antitype prefetch` beforehand to avoid first-run download delays."
        )

    return errors, warnings


def _cmd_onboard(config_path: Path | None = None) -> int:
    resolved_cfg = resolve_config_path(config_path)
    print("=== Antitype Onboarding Check ===")
    if not resolved_cfg.is_file():
        print(f"[FAIL] Config file ({resolved_cfg}): MISSING")
        return 1

    cfg = load_config(resolved_cfg)
    failures = 0
    warnings = 0

    def _ok(label: str, msg: str = "OK") -> None:
        print(f"[OK]   {label}: {msg}")

    def _warn(label: str, msg: str) -> None:
        nonlocal warnings
        warnings += 1
        print(f"[WARN] {label}: {msg}")

    def _fail(label: str, msg: str) -> None:
        nonlocal failures
        failures += 1
        print(f"[FAIL] {label}: {msg}")

    _ok("Config", str(cfg.config_path))

    dotenv_file = cfg.base_dir / ".env"
    if dotenv_file.is_file():
        _ok(".env", str(dotenv_file))
    else:
        _warn(".env", f"not found at {dotenv_file} (copy .env.example to .env)")

    ref_audio = cfg.resolve_path(cfg.voice.ref_audio)
    ref_text = cfg.resolve_path(cfg.voice.ref_text_path)
    wav_exists, wav_fmt_ok, wav_msg = _inspect_voice_ref(ref_audio, cfg.voice.sample_rate)
    if not wav_exists:
        _fail(f"Voice WAV ({ref_audio})", wav_msg)
    elif not wav_fmt_ok:
        _warn(f"Voice WAV ({ref_audio})", wav_msg)
    else:
        _ok(f"Voice WAV ({ref_audio})", wav_msg)

    if ref_text.is_file() and ref_text.read_text(encoding="utf-8").strip():
        _ok(f"Voice TXT ({ref_text})", "OK")
    elif cfg.voice.clone_mode.strip().lower() == "icl":
        _fail(f"Voice TXT ({ref_text})", "MISSING or empty (required for clone_mode='icl')")
    else:
        _ok(f"Voice TXT ({ref_text})", "optional (clone_mode='x_vector')")

    persona_path = cfg.resolve_path("data/persona.md")
    if not persona_path.is_file():
        from antitype.brain.agent import DEFAULT_PERSONA

        persona_path.parent.mkdir(parents=True, exist_ok=True)
        persona_path.write_text(DEFAULT_PERSONA, encoding="utf-8")
        _ok(f"Persona ({persona_path})", "CREATED default")
    else:
        _ok(f"Persona ({persona_path})", "OK")

    for env_key in (
        cfg.livekit.url_env,
        cfg.livekit.api_key_env,
        cfg.livekit.api_secret_env,
        cfg.anthropic.api_key_env,
        cfg.avatar.api_key_env,
    ):
        val = os.environ.get(env_key, "").strip()
        if val:
            _ok(f"Env {env_key}", "SET")
        else:
            _fail(f"Env {env_key}", "MISSING")

    avatar_id = _resolve_avatar_id(cfg)
    if avatar_id:
        _ok("Anam avatar_id", avatar_id)
    else:
        _warn("Anam avatar_id", "UNSET (set in antitype.toml or pass --snap-avatar)")

    ffmpeg_path = shutil.which("ffmpeg")
    if ffmpeg_path:
        _ok("ffmpeg (webcam snap)", ffmpeg_path)
    else:
        _warn("ffmpeg (webcam snap)", "NOT FOUND (optional; needed for snap-avatar: brew install ffmpeg)")

    for label, model_id in (("Voice model", cfg.voice.model), ("STT model", cfg.stt.model)):
        cached = _is_hf_model_cached(model_id)
        if cached is True:
            _ok(f"{label} cache", f"CACHED ({model_id})")
        elif cached is False:
            _warn(f"{label} cache", f"NOT CACHED ({model_id}) — run: uv run antitype prefetch")
        else:
            _warn(f"{label} cache", f"UNKNOWN ({model_id})")

    if sys.platform == "win32":
        from antitype.cuda_runtime import check_cuda

        try:
            _, summary = check_cuda(cfg.voice.device, cfg.voice.min_free_vram_gib)
            _ok("CUDA", summary)
        except (RuntimeError, ValueError) as exc:
            _fail("CUDA", str(exc))
        if cfg.windows_hands.enabled:
            _ok("Windows desktop control", "On. Ctrl+Alt+Backspace stops it.")
        else:
            _ok("Windows desktop control", "Off (the default); use spawn --no-hands.")
    else:
        _check_macos_permissions(_ok, _warn)

    print(f"\nSummary: {failures} failed, {warnings} warning(s).")
    if failures:
        print("Fix the [FAIL] items above, then re-run antitype onboard.")
        return 1
    return 0


def _check_macos_permissions(_ok, _warn) -> None:
    try:
        from antitype.hands.desktop import MacDesktopController

        perms = MacDesktopController.permission_status()
        for key, title in (
            ("accessibility", "macOS Accessibility"),
            ("screen_recording", "macOS Screen Recording"),
            ("input_monitoring", "macOS Input Monitoring"),
        ):
            if perms.get(key, False):
                _ok(title, "GRANTED")
            else:
                _warn(title, "NOT GRANTED")
        if not all(perms.values()):
            print(
                "\nAction needed for desktop control & Cmd+Shift+Esc kill-switch:\n"
                "  System Settings -> Privacy & Security -> enable your Terminal/IDE under:\n"
                "    1. Screen & System Audio Recording\n"
                "    2. Accessibility\n"
                "    3. Input Monitoring (for global Cmd+Shift+Esc kill-switch)"
            )
    except Exception as exc:
        _warn("macOS permissions", f"check skipped ({exc})")

def _cmd_prefetch(config_path: Path | None = None) -> int:
    from huggingface_hub import snapshot_download
    from livekit.plugins import silero

    cfg = load_config(config_path)
    print("=== Antitype Model Prefetch ===")
    for label, model_id in (("Voice TTS", cfg.voice.model), ("Whisper STT", cfg.stt.model)):
        print(f"Downloading / verifying {label}: {model_id} ...", flush=True)
        local_dir = snapshot_download(repo_id=model_id)
        print(f"  Ready: {local_dir}")

    print("Verifying Silero VAD weights ...", flush=True)
    silero.VAD.load(
        min_silence_duration=cfg.stt.vad_silence_ms / 1000.0,
        min_speech_duration=0.15,
    )
    print("  Ready: Silero VAD")
    print("\nAll local models are cached and ready.")
    return 0


def _cmd_test_voice(config_path: Path | None = None) -> int:
    cfg = load_config(config_path)
    if sys.platform == "win32":
        from antitype.voice import QwenVoiceSynthesizer
        import wave

        synth = QwenVoiceSynthesizer.from_config(cfg.voice, base_dir=cfg.base_dir)
        synth.warmup()
        started = time.perf_counter()
        first = None
        audio = bytearray()
        for chunk in synth.stream_pcm("Hello, this is Antitype running on Windows."):
            if first is None:
                first = time.perf_counter() - started
            audio.extend(chunk)
        elapsed = time.perf_counter() - started
        if not audio:
            print("ERROR: Qwen generated no audio.")
            return 1
        output = cfg.resolve_path("data/test_voice.wav")
        output.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(output), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(cfg.voice.sample_rate)
            wav.writeframes(audio)
        duration = len(audio) / (2 * cfg.voice.sample_rate)
        print(f"First audio: {first:.2f}s; generation: {elapsed:.2f}s; RTF: {elapsed/duration:.2f}")
        print(f"Voice test saved to {output}")
        return 0
    ref_audio = cfg.resolve_path(cfg.voice.ref_audio)
    ref_text_path = cfg.resolve_path(cfg.voice.ref_text_path)
    ref_text = (
        ref_text_path.read_text(encoding="utf-8").strip()
        if ref_text_path.is_file()
        else ""
    )
    spike_script = _REPO_ROOT / "spikes" / "gate_a_tts.py"
    cmd = [
        sys.executable,
        str(spike_script),
        "--model",
        cfg.voice.model,
        "--ref-audio",
        str(ref_audio),
        "--clone-mode",
        cfg.voice.clone_mode,
        "--streaming-interval",
        str(cfg.voice.streaming_interval),
        "--max-tokens",
        str(cfg.voice.max_tokens),
    ]
    if ref_text:
        cmd.extend(["--ref-text", ref_text])
    return subprocess.call(cmd)


def _cmd_serve(host: str, port: int, config_path: Path | None = None) -> int:
    from antitype.web_server import resolve_web_auth_token, start_web_server

    cfg = load_config(config_path)
    auth_token = resolve_web_auth_token()

    async def _run() -> None:
        runner, actual_port = await start_web_server(
            cfg, host=host, port=port, auth_token=auth_token
        )
        print(f"OBS /stage URL:   http://{host}:{actual_port}/stage?k={auth_token}")
        print(f"Local /phone URL: http://{host}:{actual_port}/phone?k={auth_token}")
        print(
            f"Remote caller HTTPS tip: tailscale serve https / http://{host}:{actual_port}  (private, recommended)\n"
            f"                  or: cloudflared tunnel --url http://{host}:{actual_port}  (public URL; requires ?k= token)"
        )
        try:
            await asyncio.Event().wait()
        finally:
            await runner.cleanup()

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass
    return 0


_ACTIVE_ROOM_LOCK = threading.Lock()
_ACTIVE_ROOM: str | None = None


def _is_viewer_or_caller(identity: str) -> bool:
    return bool(identity) and not identity.startswith("agent-") and identity != "anam-avatar-agent"


def handle_remote_control(
    payload: bytes,
    *,
    sender_identity: str,
    bus: Any,
    desktop: Any,
) -> str | None:
    """Apply an authenticated remote pause/resume/halt command from /phone or /stage."""
    if not _is_viewer_or_caller(sender_identity):
        logger.warning("Ignoring remote control from unauthorized sender %r", sender_identity)
        return None
    try:
        msg = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        logger.debug("Ignoring malformed remote control packet from %r", sender_identity)
        return None
    if not isinstance(msg, dict):
        return None

    action = str(msg.get("action") or "").strip().lower()
    status = getattr(bus.get_status(), "status", "")
    if action == "pause":
        if desktop is None:
            return None
        if status not in ("halted", "paused", "done", "error"):
            bus.pause()
            bus.emit("task_paused", {"source": sender_identity})
            logger.info("[Remote Control] Paused by %r", sender_identity)
            return "paused"
        return None
    if action == "resume":
        if desktop is None:
            return None
        if status == "paused":
            bus.resume()
            bus.emit("task_resumed", {"source": sender_identity})
            logger.info("[Remote Control] Resumed by %r", sender_identity)
            return "resumed"
        return None
    if action == "halt":
        if desktop is not None:
            desktop.halt()
        if status == "halted":
            return None
        bus.halt()
        logger.warning("[Remote Control] Emergency HALT triggered by %r", sender_identity)
        return "halted"
    return None


def _build_anam_persona_config(cfg: AntitypeConfig, *, avatar_id: str):
    from livekit.plugins import anam

    preset = cfg.avatar.preset_style.strip()
    custom = cfg.avatar.custom_style_prompt.strip()
    if preset and custom:
        raise ValueError(
            "Configure either [avatar].preset_style or [avatar].custom_style_prompt, not both."
        )
    expr = cfg.avatar.expressivity
    if expr is not None and not (0.0 <= float(expr) <= 1.0):
        raise ValueError(f"[avatar].expressivity must be between 0.0 and 1.0 (got {expr}).")

    director_notes = None
    if expr is not None or preset or custom:
        director_notes = anam.DirectorNotes(
            expressivity=float(expr) if expr is not None else None,
            presetStyle=preset or None,
            customStylePrompt=custom or None,
        )

    return anam.PersonaConfig(
        name="Antitype",
        avatarId=avatar_id,
        avatarModel=cfg.avatar.avatar_model or None,
        directorNotes=director_notes,
    )


def _make_spawn_entrypoint(cfg: AntitypeConfig, opts: _SpawnOptions):
    async def _spawn_entrypoint(ctx) -> None:
        global _ACTIVE_ROOM
        from livekit import rtc
        from livekit.agents import AgentSession, stt
        from livekit.agents._exceptions import APIStatusError
        from livekit.agents.voice import room_io
        from livekit.agents.voice.turn import (
            EndpointingOptions,
            InterruptionOptions,
            TurnHandlingOptions,
        )
        from livekit.plugins import anam, silero

        from antitype.brain import (
            AntitypeAgent,
            build_brain_llm,
            load_persona,
            run_proactive_updates,
        )
        from antitype.bus import InMemoryTaskBus
        from antitype.stt import MlxWhisperSTT
        from antitype.voice import QwenLiveKitTTS, wrap_livekit_tts

        room_name = getattr(getattr(ctx, "room", None), "name", "unknown")
        with _ACTIVE_ROOM_LOCK:
            if _ACTIVE_ROOM is not None:
                if _ACTIVE_ROOM == room_name:
                    logger.debug(
                        "Session already active in room %r; ignoring extra dispatch.",
                        room_name,
                    )
                else:
                    logger.warning(
                        "Skipping duplicate room %r — active session already running in %r "
                        "(Anam free tier allows 1 concurrent session; close other Console / /stage tabs).",
                        room_name,
                        _ACTIVE_ROOM,
                    )
                return
            _ACTIVE_ROOM = room_name

        forward_task: asyncio.Task[None] | None = None
        proactive_task: asyncio.Task[None] | None = None
        hands_task: asyncio.Task[None] | None = None
        grace_task: asyncio.Task[None] | None = None
        session: AgentSession | None = None
        killswitch = None
        desktop = None
        anam_api_key = ""
        connected = False

        try:
            anam_api_key = resolve_env(cfg.avatar.api_key_env)
            avatar_id = opts.avatar_id
            if not avatar_id:
                raise RuntimeError("Missing Anam avatar_id in antitype.toml or ANAM_AVATAR_ID.")

            await ctx.connect()
            connected = True
            bus = InMemoryTaskBus(
                task=opts.task,
                status="idle" if opts.no_hands else "running",
                last_step="Voice/avatar only; desktop disabled" if opts.no_hands else "Starting task",
            )

            if not opts.no_hands:
                def _emergency_stop() -> None:
                    if desktop is not None:
                        desktop.halt()
                    bus.halt()

                if sys.platform == "win32":
                    from antitype.hands import WindowsDesktopController, WindowsKillSwitch

                    if not cfg.windows_hands.enabled:
                        raise RuntimeError("Windows desktop control is off in antitype.toml.")
                    killswitch = WindowsKillSwitch(on_trigger=_emergency_stop)
                    desktop = WindowsDesktopController(
                        blocked_apps=cfg.safety.blocked_apps, killswitch=killswitch
                    )
                else:
                    from antitype.hands import MacDesktopController, QuartzKillSwitch

                    desktop = MacDesktopController(blocked_apps=cfg.safety.blocked_apps)
                    killswitch = QuartzKillSwitch(on_trigger=_emergency_stop)
                if not killswitch.start():
                    raise RuntimeError("Could not arm the desktop emergency kill-switch.")

            async def _forward_bus_events() -> None:
                async for ev in bus.events():
                    try:
                        payload = json.dumps(ev).encode("utf-8")
                        await ctx.room.local_participant.publish_data(
                            payload, reliable=True, topic="antitype.events"
                        )
                    except Exception:
                        logger.debug("Data-channel publish skipped", exc_info=True)

            forward_task = asyncio.create_task(_forward_bus_events())
            done_ev = asyncio.Event()

            brain_llm = build_brain_llm(cfg.anthropic)
            brain_llm.prewarm()

            whisper_stt = opts.prewarmed_stt
            if whisper_stt is None:
                whisper_stt = MlxWhisperSTT.from_config(cfg.stt)
                await whisper_stt.warmup()

            if opts.prewarmed_synth is not None:
                qwen_tts = QwenLiveKitTTS(opts.prewarmed_synth)
            else:
                qwen_tts = QwenLiveKitTTS.from_config(cfg.voice, base_dir=cfg.base_dir)
                await qwen_tts.warmup()

            vad_silence_s = cfg.stt.vad_silence_ms / 1000.0
            vad = (
                opts.prewarmed_vad
                if opts.prewarmed_vad is not None
                else silero.VAD.load(
                    min_silence_duration=vad_silence_s,
                    min_speech_duration=0.15,
                )
            )
            session = AgentSession(
                stt=stt.StreamAdapter(stt=whisper_stt, vad=vad),
                vad=vad,
                llm=brain_llm,
                tts=wrap_livekit_tts(qwen_tts),
                turn_handling=TurnHandlingOptions(
                    endpointing=EndpointingOptions(min_delay=vad_silence_s),
                    preemptive_generation={"enabled": False},
                    interruption=InterruptionOptions(
                        enabled=cfg.avatar.allow_interruptions,
                        resume_false_interruption=cfg.avatar.resume_false_interruption,
                        min_duration=0.35,
                    ),
                ),
            )

            @session.on("agent_state_changed")
            def _on_agent_state(ev: object) -> None:
                if getattr(ev, "new_state", None) == "speaking":
                    bus.emit("speaking_start")

            avatar = anam.AvatarSession(
                persona_config=_build_anam_persona_config(cfg, avatar_id=avatar_id),
                api_key=anam_api_key,
            )
            try:
                await avatar.start(session, room=ctx.room)
            except APIStatusError as exc:
                if exc.status_code == 429:
                    logger.error(
                        "Anam 429 Concurrent session limit reached — close any other open LiveKit Console "
                        "or /stage tab and wait ~10s before reconnecting."
                    )
                    return
                raise

            instructions = load_persona(cfg.resolve_path("data/persona.md"))
            if opts.no_hands:
                instructions += (
                    "\nDesktop control and screen capture are disabled in this session. "
                    "Do not claim to execute computer tasks or see the screen. "
                    "Converse with the caller and explain this limitation when relevant."
                )
            await session.start(
                room=ctx.room,
                agent=AntitypeAgent(
                    bus=bus,
                    desktop=desktop,
                    instructions=instructions,
                    desktop_enabled=not opts.no_hands,
                ),
                room_options=room_io.RoomOptions(close_on_disconnect=False),
            )

            linked_caller: str | None = None

            def _link_audio_caller(ident: str) -> None:
                nonlocal linked_caller
                if not _is_viewer_or_caller(ident) or ident == linked_caller:
                    return
                linked_caller = ident
                logger.info("Linking RoomIO audio input to caller %r", ident)
                if session is not None and session.room_io is not None:
                    session.room_io.set_participant(ident)
                bus.emit(
                    "call_connected",
                    {"caller": ident, "status": bus.get_status().status},
                )

            @ctx.room.on("data_received")
            def _on_data_received(packet: object) -> None:
                if getattr(packet, "topic", None) != "antitype.control":
                    return
                sender = getattr(getattr(packet, "participant", None), "identity", "")
                raw = getattr(packet, "data", b"")
                if isinstance(raw, (bytes, bytearray)):
                    handle_remote_control(
                        bytes(raw),
                        sender_identity=sender,
                        bus=bus,
                        desktop=desktop,
                    )

            @ctx.room.on("track_published")
            def _on_track_published(publication: object, participant: object) -> None:
                if getattr(publication, "kind", None) == rtc.TrackKind.KIND_AUDIO:
                    _link_audio_caller(getattr(participant, "identity", ""))

            @ctx.room.on("participant_connected")
            def _on_participant_connected(participant: object) -> None:
                nonlocal grace_task
                ident = getattr(participant, "identity", "")
                if _is_viewer_or_caller(ident):
                    if grace_task is not None and not grace_task.done():
                        grace_task.cancel()
                        grace_task = None
                    cur = bus.get_status()
                    bus.emit(
                        "task_state",
                        {"status": cur.status, "summary": cur.last_step},
                    )

            # Handle any caller that already published audio while local MLX models were warming up.
            for existing in ctx.room.remote_participants.values():
                if any(
                    getattr(pub, "kind", None) == rtc.TrackKind.KIND_AUDIO
                    for pub in existing.track_publications.values()
                ):
                    _link_audio_caller(getattr(existing, "identity", ""))

            @ctx.room.on("participant_disconnected")
            def _on_participant_disconnected(_participant: object) -> None:
                nonlocal grace_task
                remaining = [
                    p.identity
                    for p in ctx.room.remote_participants.values()
                    if _is_viewer_or_caller(p.identity)
                ]
                if not remaining and grace_task is None:
                    async def _grace_shutdown() -> None:
                        await asyncio.sleep(5.0)
                        still_none = not any(
                            _is_viewer_or_caller(p.identity)
                            for p in ctx.room.remote_participants.values()
                        )
                        if still_none:
                            logger.info("All viewers/callers left room %r; closing session cleanly.", room_name)
                            done_ev.set()

                    grace_task = asyncio.create_task(_grace_shutdown())

            @ctx.room.on("disconnected")
            def _on_room_disconnected() -> None:
                done_ev.set()

            bus.emit("spawn", {"task": opts.task})

            # Wait until Anam's VIDEO track is published + brief settle so /stage renders
            # the avatar visibly BEFORE the first spoken word plays.
            deadline = asyncio.get_running_loop().time() + 6.0
            while asyncio.get_running_loop().time() < deadline:
                anam_p = next(
                    (
                        p
                        for p in ctx.room.remote_participants.values()
                        if p.identity == "anam-avatar-agent"
                    ),
                    None,
                )
                if anam_p is not None and any(
                    getattr(pub, "kind", None) == rtc.TrackKind.KIND_VIDEO
                    for pub in anam_p.track_publications.values()
                ):
                    break
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.5)

            # Finish the intro cleanly before keyboard noise starts
            await session.say(
                "Hi, I'm ready to chat. Desktop control is off."
                if opts.no_hands and opts.greeting == "I'm the clone. And I'll start with my task on this computer now."
                else opts.greeting,
                allow_interruptions=False,
            )

            if not opts.no_hands:
                from antitype.hands import ComputerUseWorker

                proactive_task = asyncio.create_task(
                    run_proactive_updates(
                        bus=bus,
                        session=session,
                        allow_interruptions=cfg.avatar.allow_interruptions,
                        stop_event=done_ev,
                    )
                )
                worker = ComputerUseWorker(cfg=cfg.anthropic, desktop=desktop, bus=bus)
                hands_task = asyncio.create_task(
                    worker.run(max_steps=opts.max_steps, stay_alive_for_redirects=True)
                )

                def _log_hands_done(t: asyncio.Task[None]) -> None:
                    if t.cancelled():
                        return
                    exc = t.exception()
                    if exc is not None:
                        logger.error("[Hands] Unhandled worker exception: %s", exc, exc_info=exc)
                        bus.mark_failed(str(exc))

                hands_task.add_done_callback(_log_hands_done)

            await done_ev.wait()
        finally:
            pending_tasks = [
                t
                for t in (grace_task, proactive_task, hands_task, forward_task)
                if t is not None and not t.done()
            ]
            for t in pending_tasks:
                t.cancel()
            if pending_tasks:
                await asyncio.gather(*pending_tasks, return_exceptions=True)
            if session is not None and hasattr(session, "aclose"):
                try:
                    await session.aclose()
                except Exception:
                    logger.debug("session.aclose() skipped", exc_info=True)
            if connected:
                try:
                    from livekit import api as lk_api

                    async with lk_api.LiveKitAPI() as lk:
                        await lk.room.delete_room(lk_api.DeleteRoomRequest(room=room_name))
                except Exception:
                    logger.debug("delete_room cleanup skipped", exc_info=True)
            if opts.ephemeral_avatar_id and anam_api_key:
                ephemeral_id = opts.ephemeral_avatar_id
                opts.ephemeral_avatar_id = ""
                try:
                    from antitype.avatar_snap import delete_anam_avatar

                    await asyncio.sleep(1.0)
                    await asyncio.to_thread(
                        delete_anam_avatar, ephemeral_id, api_key=anam_api_key, hard=True
                    )
                except Exception:
                    logger.debug("ephemeral avatar hard-delete skipped", exc_info=True)
            if killswitch is not None:
                killswitch.stop()
            with _ACTIVE_ROOM_LOCK:
                if _ACTIVE_ROOM == room_name:
                    _ACTIVE_ROOM = None

    return _spawn_entrypoint


def _cmd_snap_avatar(
    *,
    list_only: bool,
    camera: str,
    image: Path | None,
    countdown: int,
    name: str,
    preserve: bool = False,
    wider_percent: int | None = None,
    trim: int = 0,
    save: bool,
    keep_previous: bool,
    preview_only: bool = False,
    config_path: Path | None = None,
) -> int:
    if sys.platform == "win32" and (list_only or image is None):
        print("Windows webcam capture is not yet supported; use snap-avatar --image PATH.")
        return 1
    from antitype.avatar_snap import (
        DEFAULT_PRESERVE_IMAGE_PATH,
        DEFAULT_SNAP_IMAGE_PATH,
        capture_webcam_photo,
        list_cameras,
        prepare_preserve_image,
        snap_and_register_avatar,
    )

    if list_only:
        cams = list_cameras()
        if not cams:
            print("No AVFoundation webcams detected.")
            return 1
        print("Available macOS webcams:")
        for idx, cam_name in cams:
            print(f"  [{idx}] {cam_name}")
        return 0

    cfg = load_config(config_path)
    if preview_only:
        src = (
            image.expanduser()
            if image is not None
            else capture_webcam_photo(
                cfg.resolve_path(DEFAULT_SNAP_IMAGE_PATH), camera=camera, countdown=countdown
            )
        )
        out = (
            prepare_preserve_image(
                src, cfg.resolve_path(DEFAULT_PRESERVE_IMAGE_PATH), trim=trim
            )
            if preserve
            else src
        )
        print(f"\nSaved local preview (not uploaded): {out.resolve()}")
        return 0

    api_key = resolve_env(cfg.avatar.api_key_env)
    avatar_id = snap_and_register_avatar(
        api_key=api_key,
        camera=camera,
        countdown=countdown,
        image_path=image,
        display_name=name,
        preserve=preserve,
        wider_percent=wider_percent,
        trim=trim,
        save_to_config=save,
        keep_previous=keep_previous,
        config_path=cfg.config_path,
        base_dir=cfg.base_dir,
    )
    print(f"\nNew Anam avatar ready: {avatar_id}")
    if save:
        print(f"Updated [avatar].avatar_id in {cfg.config_path}.")
    return 0


def _cmd_spawn(
    task: str,
    *,
    no_hands: bool,
    max_steps: int,
    port: int,
    no_web: bool,
    snap_avatar: bool = False,
    cleanup_avatar: bool = False,
    camera: str = "0",
    countdown: int = 3,
    greeting: str = "I'm the clone. And I'll start with my task on this computer now.",
    no_prewarm: bool = False,
    config_path: Path | None = None,
) -> int:
    cfg = load_config(config_path)

    errors, warnings = run_preflight(cfg, snap_avatar=snap_avatar, no_hands=no_hands)
    for w in warnings:
        logger.warning("Preflight: %s", w)
    if errors:
        print("Preflight failed — cannot start Antitype:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        print("Run `uv run antitype onboard` to inspect your setup.", file=sys.stderr)
        return 1

    avatar_id = _resolve_avatar_id(cfg)
    ephemeral_avatar_id = ""
    anam_api_key = ""
    if snap_avatar:
        from antitype.avatar_snap import snap_and_register_avatar

        anam_api_key = resolve_env(cfg.avatar.api_key_env)
        avatar_id = snap_and_register_avatar(
            api_key=anam_api_key,
            camera=camera,
            countdown=countdown,
            save_to_config=not cleanup_avatar,
            config_path=cfg.config_path,
            base_dir=cfg.base_dir,
        )
        if cleanup_avatar:
            ephemeral_avatar_id = avatar_id

    active_room = f"{cfg.livekit.room_name}-{uuid.uuid4().hex[:6]}"
    opts = _SpawnOptions(
        task=task,
        no_hands=no_hands,
        max_steps=max_steps,
        greeting=greeting,
        avatar_id=avatar_id,
        ephemeral_avatar_id=ephemeral_avatar_id,
    )

    # Register all LiveKit plugins on the main thread before JobExecutorType.THREAD runs.
    from livekit.agents import AgentServer, JobExecutorType
    from livekit.plugins import anam as _anam, anthropic as _anthropic, silero
    import antitype.brain as _brain  # noqa: F401
    from antitype.stt import MlxWhisperSTT
    from antitype.voice import QwenVoiceSynthesizer

    async def _run_spawn() -> int:
        runner = None
        server: AgentServer | None = None
        actual_port: int | None = None
        auth_token = ""
        close_task: asyncio.Task[None] | None = None
        forced = False
        installed_signals: list[signal.Signals] = []
        loop = asyncio.get_running_loop()
        try:
            if not no_web:
                from antitype.web_server import resolve_web_auth_token, start_web_server

                auth_token = resolve_web_auth_token()
                try:
                    runner, actual_port = await start_web_server(
                        cfg,
                        host="127.0.0.1",
                        port=port,
                        default_room=active_room,
                        auth_token=auth_token,
                    )
                except OSError as exc:
                    print(
                        f"Could not bind web server on 127.0.0.1:{port} ({exc}). "
                        "Stop any other antitype process or pass --port.",
                        file=sys.stderr,
                    )
                    return 1

            if not no_prewarm:
                logger.info("Prewarming local voice/STT models and Silero VAD...")
                from antitype.mlx_worker import get_mlx_executor

                synth = QwenVoiceSynthesizer.from_config(cfg.voice, base_dir=cfg.base_dir)
                stt_probe = MlxWhisperSTT.from_config(cfg.stt)
                await stt_probe.warmup()
                await loop.run_in_executor(get_mlx_executor(), synth.warmup)
                opts.prewarmed_synth = synth
                opts.prewarmed_stt = stt_probe
                opts.prewarmed_vad = await asyncio.to_thread(
                    silero.VAD.load,
                    min_silence_duration=cfg.stt.vad_silence_ms / 1000.0,
                    min_speech_duration=0.15,
                )
                logger.info("Local speech models and Silero VAD ready.")

            if not no_web and actual_port is not None:
                print(f"\nLiveKit Room:     {active_room}")
                print(f"OBS /stage URL:   http://127.0.0.1:{actual_port}/stage?k={auth_token}")
                print(f"Interactive PC:   http://127.0.0.1:{actual_port}/stage?k={auth_token}&mic=1")
                print(f"Local /phone URL: http://127.0.0.1:{actual_port}/phone?k={auth_token}")
                print(
                    f"Remote caller HTTPS tip: tailscale serve https / http://127.0.0.1:{actual_port}  (private, recommended)\n"
                    f"                  or: cloudflared tunnel --url http://127.0.0.1:{actual_port}  (public URL; requires ?k= token)\n"
                )

            server = AgentServer(
                job_executor_type=JobExecutorType.THREAD,
                ws_url=resolve_env(cfg.livekit.url_env),
                api_key=resolve_env(cfg.livekit.api_key_env),
                api_secret=resolve_env(cfg.livekit.api_secret_env),
                port=0,
                num_idle_processes=0,
                load_threshold=float("inf"),
            )
            server.rtc_session()(_make_spawn_entrypoint(cfg, opts))

            main_task = asyncio.current_task()
            closing = False

            def _remove_signal_handlers() -> None:
                for s in installed_signals:
                    try:
                        loop.remove_signal_handler(s)
                    except (NotImplementedError, ValueError):
                        pass
                installed_signals.clear()

            def _request_shutdown() -> None:
                nonlocal closing, forced, close_task
                if closing:
                    forced = True
                    logger.warning("Second interrupt received; forcing immediate exit.")
                    _remove_signal_handlers()
                    if close_task is not None and not close_task.done():
                        close_task.cancel()
                    if main_task is not None and not main_task.done():
                        main_task.cancel()
                    return
                closing = True
                logger.info("Shutting down Antitype cleanly (press Ctrl+C again to force)...")
                if server is not None:
                    close_task = loop.create_task(server.aclose())

            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, _request_shutdown)
                    installed_signals.append(sig)
                except NotImplementedError:
                    pass

            try:
                await server.run(devmode=False)
            except asyncio.CancelledError:
                if not forced:
                    raise
            return 0
        finally:
            for s in installed_signals:
                try:
                    loop.remove_signal_handler(s)
                except (NotImplementedError, ValueError):
                    pass
            if server is not None and not forced:
                try:
                    if close_task is not None:
                        await asyncio.wait_for(close_task, timeout=5.0)
                    else:
                        await asyncio.wait_for(server.aclose(), timeout=5.0)
                except Exception:
                    logger.debug("server.aclose() skipped/timed out", exc_info=True)
            if runner is not None:
                try:
                    await asyncio.wait_for(runner.cleanup(), timeout=3.0)
                except Exception:
                    logger.debug("web runner.cleanup() skipped", exc_info=True)
            if opts.ephemeral_avatar_id and anam_api_key:
                from antitype.avatar_snap import delete_anam_avatar

                ephemeral_id = opts.ephemeral_avatar_id
                opts.ephemeral_avatar_id = ""
                await asyncio.to_thread(
                    delete_anam_avatar, ephemeral_id, api_key=anam_api_key, hard=True
                )

    try:
        return asyncio.run(_run_spawn())
    except KeyboardInterrupt:
        return 0


def _build_parser() -> argparse.ArgumentParser:
    config_parent = argparse.ArgumentParser(add_help=False)
    config_parent.add_argument(
        "--config",
        type=Path,
        default=argparse.SUPPRESS,
        help="Path to antitype.toml (default: ./antitype.toml, ANTITYPE_CONFIG, or repo root).",
    )

    parser = argparse.ArgumentParser(
        prog="antitype",
        description="Antitype digital clone runtime.",
        parents=[config_parent],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser(
        "gpu-check",
        parents=[config_parent],
        help="Check CUDA PyTorch and available video memory on Windows.",
    )
    sub.add_parser(
        "onboard",
        parents=[config_parent],
        help="Verify voice files, persona, env vars, models, and macOS permissions.",
    )
    sub.add_parser(
        "prefetch",
        parents=[config_parent],
        help="Download and cache local MLX voice/STT models and Silero VAD.",
    )
    sub.add_parser(
        "test-voice",
        parents=[config_parent],
        help="Run Gate A warm local Qwen3-TTS benchmark.",
    )

    serve_p = sub.add_parser(
        "serve",
        parents=[config_parent],
        help="Serve /stage (OBS), /phone (remote caller), and /api/token.",
    )
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    serve_p.add_argument("--port", type=int, default=8787, help="Bind port (default: 8787).")

    snap_p = sub.add_parser(
        "snap-avatar",
        parents=[config_parent],
        help="Capture a webcam frame and create a live one-shot Anam avatar via API.",
    )
    snap_p.add_argument("--list-cameras", action="store_true", help="List available macOS webcams and exit.")
    snap_p.add_argument("--camera", default="0", help="AVFoundation camera index (default: 0).")
    snap_p.add_argument("--image", type=Path, default=None, help="Upload an existing image instead of snapping webcam.")
    snap_p.add_argument("--countdown", type=int, default=3, help="Countdown seconds before capture (default: 3).")
    snap_p.add_argument("--name", default="Antitype Clone", help="Anam avatar displayName.")
    snap_p.add_argument(
        "--preserve",
        action="store_true",
        help="Format as exact 1152x1152 8-bit RGB PNG and upload with Anam imageProcessing=preserve (no auto-crop/refinement).",
    )
    snap_p.add_argument(
        "--wider-percent",
        type=int,
        default=None,
        help="With imageProcessing=auto, widen Anam's framing (0-40) to keep more room/shoulders in shot without losing face alignment.",
    )
    snap_p.add_argument(
        "--trim",
        type=int,
        default=0,
        help="Pixels to trim from each edge before --preserve formatting (default: 0).",
    )
    snap_p.add_argument("--no-save", action="store_true", help="Do not update [avatar].avatar_id in antitype.toml.")
    snap_p.add_argument("--keep-previous", action="store_true", help="Keep previous snapshot avatar in Anam.")
    snap_p.add_argument("--preview-only", action="store_true", help="Save local webcam photo without uploading to Anam.")

    spawn_p = sub.add_parser(
        "spawn",
        parents=[config_parent],
        help="Boot Voice Brain + Anam Avatar + macOS Computer-Use Worker.",
    )
    spawn_p.add_argument("--task", required=True, help="Natural-language desktop task.")
    spawn_p.add_argument("--no-hands", action="store_true", help="Disable desktop worker (voice/avatar only).")
    spawn_p.add_argument("--max-steps", type=int, default=25, help="Max computer-use steps (default: 25).")
    spawn_p.add_argument("--port", type=int, default=8787, help="Local web server port (default: 8787).")
    spawn_p.add_argument("--no-web", action="store_true", help="Do not start local /stage & /phone server.")
    spawn_p.add_argument("--no-prewarm", action="store_true", help="Skip startup MLX warmup (warm up on first room join instead).")
    spawn_p.add_argument("--snap-avatar", action="store_true", help="Snap a fresh webcam photo & create Anam avatar on the fly.")
    spawn_p.add_argument(
        "--cleanup-avatar",
        action="store_true",
        help="With --snap-avatar, hard-delete the ephemeral avatar from Anam on teardown.",
    )
    spawn_p.add_argument("--camera", default="0", help="AVFoundation camera index for --snap-avatar (default: 0).")
    spawn_p.add_argument("--countdown", type=int, default=3, help="Countdown seconds for --snap-avatar (default: 3).")
    spawn_p.add_argument(
        "--greeting",
        default="I'm the clone. And I'll start with my task on this computer now.",
        help="Opening line spoken by the clone when spawned.",
    )
    return parser


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    parser = _build_parser()
    args = parser.parse_args()
    config_path: Path | None = getattr(args, "config", None)
    if args.command == "gpu-check":
        if sys.platform != "win32":
            print("gpu-check is for the Windows CUDA backend.")
            return 1
        from antitype.cuda_runtime import check_cuda

        cfg = load_config(config_path)
        try:
            torch, summary = check_cuda(cfg.voice.device, cfg.voice.min_free_vram_gib)
            # Prove that a CUDA kernel runs, not merely that the driver is visible.
            value = (torch.ones(16, device=cfg.voice.device) * 2).sum().item()
            if value != 32:
                raise RuntimeError("CUDA arithmetic smoke test failed.")
            print(f"CUDA ready: {summary}; PyTorch {torch.__version__}; kernel test passed.")
            return 0
        except (RuntimeError, ValueError) as exc:
            print(f"CUDA check failed: {exc}", file=sys.stderr)
            return 1
    if args.command == "onboard":
        return _cmd_onboard(config_path=config_path)
    if args.command == "prefetch":
        return _cmd_prefetch(config_path=config_path)
    if args.command == "test-voice":
        return _cmd_test_voice(config_path=config_path)
    if args.command == "serve":
        return _cmd_serve(args.host, args.port, config_path=config_path)
    if args.command == "snap-avatar":
        return _cmd_snap_avatar(
            list_only=args.list_cameras,
            camera=args.camera,
            image=args.image,
            countdown=args.countdown,
            name=args.name,
            preserve=args.preserve,
            wider_percent=args.wider_percent,
            trim=args.trim,
            save=not args.no_save,
            keep_previous=args.keep_previous,
            preview_only=args.preview_only,
            config_path=config_path,
        )
    if args.command == "spawn":
        return _cmd_spawn(
            args.task,
            no_hands=args.no_hands,
            max_steps=args.max_steps,
            port=args.port,
            no_web=args.no_web,
            snap_avatar=args.snap_avatar,
            cleanup_avatar=args.cleanup_avatar,
            camera=args.camera,
            countdown=args.countdown,
            greeting=args.greeting,
            no_prewarm=args.no_prewarm,
            config_path=config_path,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
