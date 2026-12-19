"""Antitype CLI: `antitype onboard`, `antitype test-voice`, `antitype serve`, `antitype spawn`."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any
import uuid

from antitype.brain.agent import DEFAULT_PERSONA
from antitype.config import AntitypeConfig, load_config, resolve_env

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


def _cmd_onboard() -> int:
    cfg = load_config()
    print("=== Antitype Onboarding Check ===")

    ref_audio = Path(cfg.voice.ref_audio)
    ref_text = Path(cfg.voice.ref_text_path)
    print(f"Voice WAV ({ref_audio}): {'OK' if ref_audio.is_file() else 'MISSING'}")
    print(f"Voice TXT ({ref_text}): {'OK' if ref_text.is_file() else 'MISSING'}")

    persona_path = Path("data/persona.md")
    if not persona_path.is_file():
        persona_path.parent.mkdir(parents=True, exist_ok=True)
        persona_path.write_text(DEFAULT_PERSONA, encoding="utf-8")
        print(f"Persona ({persona_path}): CREATED default")
    else:
        print(f"Persona ({persona_path}): OK")

    for env_key in (
        cfg.livekit.url_env,
        cfg.livekit.api_key_env,
        cfg.livekit.api_secret_env,
        cfg.anthropic.api_key_env,
        cfg.avatar.api_key_env,
    ):
        val = os.environ.get(env_key, "").strip()
        print(f"Env {env_key}: {'SET' if val else 'MISSING'}")

    avatar_id = os.environ.get("ANAM_AVATAR_ID", cfg.avatar.avatar_id).strip()
    print(f"Anam avatar_id: {avatar_id or 'MISSING'}")

    try:
        from antitype.hands.desktop import MacDesktopController

        perms = MacDesktopController.permission_status()
        print(f"macOS Accessibility:     {'GRANTED' if perms['accessibility'] else 'NOT GRANTED'}")
        print(f"macOS Screen Recording:  {'GRANTED' if perms['screen_recording'] else 'NOT GRANTED'}")
        if not perms["accessibility"] or not perms["screen_recording"]:
            print(
                "\nAction needed for Gate E (desktop control & Cmd+Shift+Esc kill-switch):\n"
                "  System Settings -> Privacy & Security -> enable your Terminal/IDE under:\n"
                "    1. Screen & System Audio Recording\n"
                "    2. Accessibility\n"
                "    3. Input Monitoring (for global Cmd+Shift+Esc kill-switch)"
            )
    except Exception as exc:
        print(f"macOS permissions check skipped ({exc})")

    return 0


def _cmd_test_voice() -> int:
    cfg = load_config()
    ref_text = Path(cfg.voice.ref_text_path).read_text(encoding="utf-8").strip()
    spike_script = _REPO_ROOT / "spikes" / "gate_a_tts.py"
    cmd = [
        sys.executable,
        str(spike_script),
        "--model",
        cfg.voice.model,
        "--ref-audio",
        cfg.voice.ref_audio,
        "--ref-text",
        ref_text,
        "--streaming-interval",
        str(cfg.voice.streaming_interval),
        "--max-tokens",
        str(cfg.voice.max_tokens),
    ]
    return subprocess.call(cmd)


def _cmd_serve(host: str, port: int) -> int:
    from antitype.web_server import resolve_web_auth_token, start_web_server

    cfg = load_config()
    auth_token = resolve_web_auth_token()

    async def _run() -> None:
        runner, actual_port = await start_web_server(
            cfg, host=host, port=port, auth_token=auth_token
        )
        print(f"OBS /stage URL:   http://{host}:{actual_port}/stage?k={auth_token}")
        print(f"Local /phone URL: http://{host}:{actual_port}/phone?k={auth_token}")
        print(
            f"iPhone HTTPS tip: tailscale serve https / http://{host}:{actual_port}  (private, recommended)\n"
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


def _start_web_background(
    cfg: AntitypeConfig,
    host: str,
    port: int,
    *,
    default_room: str | None = None,
    auth_token: str | None = None,
) -> None:
    from antitype.web_server import start_web_server

    def _runner() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(
                start_web_server(
                    cfg,
                    host=host,
                    port=port,
                    default_room=default_room,
                    auth_token=auth_token,
                )
            )
        except OSError as exc:
            logger.error(
                "Could not bind web server on %s:%d (%s). Stop any other antitype process or pass --port.",
                host,
                port,
                exc,
            )
            return
        loop.run_forever()

    t = threading.Thread(target=_runner, name="antitype-web", daemon=True)
    t.start()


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
        if status not in ("halted", "paused", "done"):
            bus.pause()
            bus.emit("task_paused", {"source": sender_identity})
            logger.info("[Remote Control] Paused by %r", sender_identity)
            return "paused"
        return None
    if action == "resume":
        if status == "paused":
            bus.resume()
            bus.emit("task_resumed", {"source": sender_identity})
            logger.info("[Remote Control] Resumed by %r", sender_identity)
            return "resumed"
        return None
    if action == "halt":
        desktop.halt()
        if status == "halted":
            return None
        bus.halt()
        logger.warning("[Remote Control] Emergency HALT triggered by %r", sender_identity)
        return "halted"
    return None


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
        from antitype.hands import ComputerUseWorker, MacDesktopController, QuartzKillSwitch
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
        killswitch: QuartzKillSwitch | None = None
        anam_api_key = ""
        connected = False

        try:
            anam_api_key = resolve_env(cfg.avatar.api_key_env)
            avatar_id = opts.avatar_id
            if not avatar_id:
                raise RuntimeError("Missing Anam avatar_id in antitype.toml or ANAM_AVATAR_ID.")

            await ctx.connect()
            connected = True
            bus = InMemoryTaskBus(task=opts.task, status="running", last_step="Starting task")

            desktop = MacDesktopController(blocked_apps=cfg.safety.blocked_apps)
            killswitch = QuartzKillSwitch(on_trigger=lambda: (desktop.halt(), bus.halt()))
            killswitch.start()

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

            whisper_stt = MlxWhisperSTT.from_config(cfg.stt)
            qwen_tts = QwenLiveKitTTS.from_config(cfg.voice)
            await whisper_stt.warmup()
            await qwen_tts.warmup()

            vad_silence_s = cfg.stt.vad_silence_ms / 1000.0
            vad = silero.VAD.load(
                min_silence_duration=vad_silence_s,
                min_speech_duration=0.15,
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
                persona_config=anam.PersonaConfig(
                    name="Antitype",
                    avatarId=avatar_id,
                    avatarModel=cfg.avatar.avatar_model or None,
                ),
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

            await session.start(
                room=ctx.room,
                agent=AntitypeAgent(bus=bus, desktop=desktop, instructions=load_persona()),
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
                opts.greeting,
                allow_interruptions=False,
            )

            if not opts.no_hands:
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
    save: bool,
    keep_previous: bool,
    preview_only: bool = False,
) -> int:
    from antitype.avatar_snap import (
        DEFAULT_SNAP_IMAGE_PATH,
        capture_webcam_photo,
        list_cameras,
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

    if preview_only:
        out = capture_webcam_photo(
            DEFAULT_SNAP_IMAGE_PATH, camera=camera, countdown=countdown
        )
        print(f"\nSaved local preview (not uploaded): {out.resolve()}")
        return 0

    cfg = load_config()
    api_key = resolve_env(cfg.avatar.api_key_env)
    avatar_id = snap_and_register_avatar(
        api_key=api_key,
        camera=camera,
        countdown=countdown,
        image_path=image,
        display_name=name,
        save_to_config=save,
        keep_previous=keep_previous,
    )
    print(f"\nNew Anam avatar ready: {avatar_id}")
    if save:
        print("Updated [avatar].avatar_id in antitype.toml.")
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
) -> int:
    cfg = load_config()

    avatar_id = os.environ.get("ANAM_AVATAR_ID", cfg.avatar.avatar_id).strip()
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

    if not no_web:
        from antitype.web_server import resolve_web_auth_token

        auth_token = resolve_web_auth_token()
        _start_web_background(
            cfg, "127.0.0.1", port, default_room=active_room, auth_token=auth_token
        )
        print(f"\nLiveKit Room:     {active_room}")
        print(f"OBS /stage URL:   http://127.0.0.1:{port}/stage?k={auth_token}")
        print(f"Interactive Mac:  http://127.0.0.1:{port}/stage?k={auth_token}&mic=1")
        print(f"Local /phone URL: http://127.0.0.1:{port}/phone?k={auth_token}")
        print(
            f"iPhone HTTPS tip: tailscale serve https / http://127.0.0.1:{port}  (private, recommended)\n"
            f"                  or: cloudflared tunnel --url http://127.0.0.1:{port}  (public URL; requires ?k= token)\n"
        )

    # Register all LiveKit plugins on the main thread before JobExecutorType.THREAD runs.
    from livekit.agents import AgentServer, JobExecutorType, cli
    from livekit.plugins import anam as _anam, anthropic as _anthropic, silero as _silero  # noqa: F401
    import antitype.brain as _brain  # noqa: F401

    server = AgentServer(job_executor_type=JobExecutorType.THREAD)
    server.rtc_session()(_make_spawn_entrypoint(cfg, opts))

    sys.argv = [sys.argv[0], "dev"]
    try:
        cli.run_app(server)
    finally:
        if opts.ephemeral_avatar_id and anam_api_key:
            from antitype.avatar_snap import delete_anam_avatar

            delete_anam_avatar(opts.ephemeral_avatar_id, api_key=anam_api_key, hard=True)
            opts.ephemeral_avatar_id = ""
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(prog="antitype", description="Antitype digital clone runtime.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("onboard", help="Verify voice files, persona, env vars, and macOS permissions.")
    sub.add_parser("test-voice", help="Run Gate A warm local Qwen3-TTS benchmark.")

    serve_p = sub.add_parser("serve", help="Serve /stage (OBS), /phone (iPhone), and /api/token.")
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    serve_p.add_argument("--port", type=int, default=8787, help="Bind port (default: 8787).")

    snap_p = sub.add_parser(
        "snap-avatar",
        help="Capture a webcam frame and create a live one-shot Anam avatar via API.",
    )
    snap_p.add_argument("--list-cameras", action="store_true", help="List available macOS webcams and exit.")
    snap_p.add_argument("--camera", default="0", help="AVFoundation camera index (default: 0).")
    snap_p.add_argument("--image", type=Path, default=None, help="Upload an existing image instead of snapping webcam.")
    snap_p.add_argument("--countdown", type=int, default=3, help="Countdown seconds before capture (default: 3).")
    snap_p.add_argument("--name", default="Antitype Clone", help="Anam avatar displayName.")
    snap_p.add_argument("--no-save", action="store_true", help="Do not update [avatar].avatar_id in antitype.toml.")
    snap_p.add_argument("--keep-previous", action="store_true", help="Keep previous snapshot avatar in Anam.")
    snap_p.add_argument("--preview-only", action="store_true", help="Save local webcam photo without uploading to Anam.")

    spawn_p = sub.add_parser("spawn", help="Boot Voice Brain + Anam Avatar + macOS Computer-Use Worker.")
    spawn_p.add_argument("--task", required=True, help="Natural-language desktop task.")
    spawn_p.add_argument("--no-hands", action="store_true", help="Disable desktop worker (voice/avatar only).")
    spawn_p.add_argument("--max-steps", type=int, default=25, help="Max computer-use steps (default: 25).")
    spawn_p.add_argument("--port", type=int, default=8787, help="Local web server port (default: 8787).")
    spawn_p.add_argument("--no-web", action="store_true", help="Do not start local /stage & /phone server.")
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

    args = parser.parse_args()
    if args.command == "onboard":
        return _cmd_onboard()
    if args.command == "test-voice":
        return _cmd_test_voice()
    if args.command == "serve":
        return _cmd_serve(args.host, args.port)
    if args.command == "snap-avatar":
        return _cmd_snap_avatar(
            list_only=args.list_cameras,
            camera=args.camera,
            image=args.image,
            countdown=args.countdown,
            name=args.name,
            save=not args.no_save,
            keep_previous=args.keep_previous,
            preview_only=args.preview_only,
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
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
