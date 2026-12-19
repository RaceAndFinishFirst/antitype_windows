"""Gate D — Continuous Conversation (5 turns + 2 interruptions, hard gate before Gate E).

Run with LiveKit Agent Console:
    uv run python spikes/gate_d_convo.py dev
"""

from __future__ import annotations

import logging
import os
import time

from livekit.agents import AgentServer, AgentSession, JobContext, cli, stt
from livekit.agents.voice.turn import InterruptionOptions, TurnHandlingOptions
from livekit.plugins import anam, silero

from antitype.brain import AntitypeAgent, build_brain_llm, load_persona
from antitype.bus import InMemoryTaskBus
from antitype.config import load_config, load_dotenv_file, resolve_env
from antitype.stt import MlxWhisperSTT
from antitype.voice import QwenLiveKitTTS, wrap_livekit_tts

load_dotenv_file()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("gate_d_convo")

server = AgentServer()


@server.rtc_session()
async def entrypoint(ctx: JobContext) -> None:
    cfg = load_config()
    anam_api_key = resolve_env(cfg.avatar.api_key_env)
    avatar_id = os.environ.get("ANAM_AVATAR_ID", cfg.avatar.avatar_id).strip()
    if not avatar_id:
        raise RuntimeError(
            "Missing Anam avatar_id. Set [avatar].avatar_id in antitype.toml "
            "or ANAM_AVATAR_ID in .env."
        )

    await ctx.connect()

    bus = InMemoryTaskBus(
        task="Organize the desktop notes and draft a quick summary",
        status="running",
        last_step="Reviewing open notes on the desktop",
    )

    user_turns = 0
    interruptions = 0

    def _on_tts_cancel(_ts: float) -> None:
        nonlocal interruptions
        interruptions += 1
        logger.info(
            "[Gate D] Interruption #%d (TTS cancelled cleanly) | Progress: turns=%d/5, interruptions=%d/2",
            interruptions,
            user_turns,
            interruptions,
        )

    whisper_stt = MlxWhisperSTT.from_config(cfg.stt)
    qwen_tts = QwenLiveKitTTS.from_config(cfg.voice, on_cancel=_on_tts_cancel)

    logger.info("Warming up local mlx-whisper + Qwen3-TTS on shared MLX GPU thread...")
    t_warm = time.perf_counter()
    await whisper_stt.warmup()
    await qwen_tts.warmup()
    logger.info("Local MLX stack ready in %.2fs.", time.perf_counter() - t_warm)

    vad = silero.VAD.load(min_silence_duration=cfg.stt.vad_silence_ms / 1000.0)
    stt_stream = stt.StreamAdapter(stt=whisper_stt, vad=vad)

    session = AgentSession(
        stt=stt_stream,
        vad=vad,
        llm=build_brain_llm(cfg.anthropic),
        tts=wrap_livekit_tts(qwen_tts),
        turn_handling=TurnHandlingOptions(
            interruption=InterruptionOptions(
                enabled=cfg.avatar.allow_interruptions,
                resume_false_interruption=cfg.avatar.resume_false_interruption,
                min_duration=0.25,
            )
        ),
    )

    @session.on("conversation_item_added")
    def _on_item(ev: object) -> None:
        nonlocal user_turns
        item = getattr(ev, "item", None)
        role = getattr(item, "role", None)
        if role == "user":
            user_turns += 1
            status_tag = (
                "TARGET REACHED!"
                if user_turns >= 5 and interruptions >= 2
                else f"turns={user_turns}/5, interruptions={interruptions}/2"
            )
            logger.info("[Gate D] User turn #%d | %s", user_turns, status_tag)

    avatar = anam.AvatarSession(
        persona_config=anam.PersonaConfig(
            name="Antitype",
            avatarId=avatar_id,
            avatarModel=cfg.avatar.avatar_model or None,
        ),
        api_key=anam_api_key,
    )
    await avatar.start(session, room=ctx.room)
    await session.start(
        room=ctx.room,
        agent=AntitypeAgent(bus=bus, instructions=load_persona()),
    )

    await session.say(
        "Hey, I'm here at your desk working on the notes — what's up?",
        allow_interruptions=cfg.avatar.allow_interruptions,
    )


if __name__ == "__main__":
    cli.run_app(server)
