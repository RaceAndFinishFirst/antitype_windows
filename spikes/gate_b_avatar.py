"""Gate B — Local Qwen3-TTS -> livekit-plugins-anam -> LiveKit Cloud EU.

Run with LiveKit Agent Playground / Console:
    uv run python spikes/gate_b_avatar.py dev
"""

from __future__ import annotations

import logging
import os
import time

from livekit.agents import Agent, AgentServer, AgentSession, JobContext, cli
from livekit.agents.voice.turn import InterruptionOptions, TurnHandlingOptions
from livekit.plugins import anam, silero

from antitype.config import load_config, load_dotenv_file, resolve_env
from antitype.voice import QwenLiveKitTTS

load_dotenv_file()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("gate_b_avatar")

server = AgentServer()


class GateBAgent(Agent):
    def __init__(self) -> None:
        super().__init__(
            instructions="You are Antitype running Gate B avatar lip-sync verification."
        )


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

    qwen_tts = QwenLiveKitTTS.from_config(cfg.voice)
    logger.info("Warming up local Qwen3-TTS before starting Anam session...")
    await qwen_tts.warmup()

    session = AgentSession(
        tts=qwen_tts,
        vad=silero.VAD.load(),
        turn_handling=TurnHandlingOptions(
            interruption=InterruptionOptions(
                enabled=cfg.avatar.allow_interruptions,
                resume_false_interruption=cfg.avatar.resume_false_interruption,
            )
        ),
    )

    avatar = anam.AvatarSession(
        persona_config=anam.PersonaConfig(
            name="Antitype",
            avatarId=avatar_id,
            avatarModel=cfg.avatar.avatar_model or None,
        ),
        api_key=anam_api_key,
    )

    t_start = time.perf_counter()
    await avatar.start(session, room=ctx.room)
    logger.info(
        "Anam AvatarSession started (note: free tier has a 3-minute per-session cap)."
    )

    await session.start(room=ctx.room, agent=GateBAgent())

    await session.say(
        "Hey, Gate B is live. My local cloned voice is streaming directly into Anam "
        "over LiveKit Cloud so you can check lip-sync and latency.",
        allow_interruptions=cfg.avatar.allow_interruptions,
    )
    logger.info("Gate B greeting queued at +%.2fs.", time.perf_counter() - t_start)


if __name__ == "__main__":
    cli.run_app(server)
