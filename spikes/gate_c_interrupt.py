"""Gate C — 10-second utterance interruption benchmark (target: <= 1.2 s stop).

Run with LiveKit Agent Playground / Console:
    uv run python spikes/gate_c_interrupt.py dev

Speak mid-sentence while the clone is talking to measure stop latency.
If stop latency > 1200 ms, set allow_interruptions = false in antitype.toml (PTT fallback).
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
logger = logging.getLogger("gate_c_interrupt")

server = AgentServer()

TEN_SECOND_UTTERANCE = (
    "I'm going to keep talking for about ten seconds so you can test interrupting me "
    "right in the middle of a sentence. Go ahead and speak whenever you're ready, "
    "and we'll measure how quickly my cloned voice and lip-sync stop on your screen. "
    "If it clears cleanly within one point two seconds, Gate C passes."
)


class GateCAgent(Agent):
    def __init__(self) -> None:
        super().__init__(
            instructions="You are Antitype running Gate C interruption latency verification."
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

    t_barge_in: float | None = None

    def _on_tts_cancel(ts: float) -> None:
        if t_barge_in is not None:
            logger.info(
                "[Gate C] TTS stream cancelled %.0f ms after user speech detected",
                (ts - t_barge_in) * 1000.0,
            )
        else:
            logger.info("[Gate C] TTS stream cancelled at t=%.3f", ts)

    qwen_tts = QwenLiveKitTTS.from_config(cfg.voice, on_cancel=_on_tts_cancel)
    await qwen_tts.warmup()

    session = AgentSession(
        tts=qwen_tts,
        vad=silero.VAD.load(),
        turn_handling=TurnHandlingOptions(
            interruption=InterruptionOptions(
                enabled=True,
                resume_false_interruption=False,
                min_duration=0.35,
            )
        ),
    )

    @session.on("user_state_changed")
    def _on_user_state(ev: object) -> None:
        nonlocal t_barge_in
        new_state = getattr(ev, "new_state", None)
        if new_state == "speaking":
            t_barge_in = time.perf_counter()
            logger.info("[Gate C] User speech detected (barge-in start)")

    @session.on("agent_state_changed")
    def _on_agent_state(ev: object) -> None:
        old_state = getattr(ev, "old_state", None)
        new_state = getattr(ev, "new_state", None)
        if old_state == "speaking" and new_state != "speaking" and t_barge_in is not None:
            elapsed_ms = (time.perf_counter() - t_barge_in) * 1000.0
            verdict = "PASS (<= 1200 ms)" if elapsed_ms <= 1200.0 else (
                "FAIL (> 1200 ms) -> set allow_interruptions = false in antitype.toml for PTT fallback"
            )
            logger.info(
                "[Gate C] Agent speaking -> %s in %.0f ms — %s",
                new_state,
                elapsed_ms,
                verdict,
            )

    avatar = anam.AvatarSession(
        persona_config=anam.PersonaConfig(
            name="Antitype",
            avatarId=avatar_id,
            avatarModel=cfg.avatar.avatar_model or None,
        ),
        api_key=anam_api_key,
    )
    await avatar.start(session, room=ctx.room)
    await session.start(room=ctx.room, agent=GateCAgent())

    logger.info("[Gate C] Starting 10-second utterance — speak now to interrupt!")
    await session.say(TEN_SECOND_UTTERANCE, allow_interruptions=True)


if __name__ == "__main__":
    cli.run_app(server)
