"""claude-sonnet-5-5 conversational brain with MissionBus control tools."""

from __future__ import annotations

from dataclasses import asdict
import json
import logging
from pathlib import Path

from livekit.agents import Agent, llm
from livekit.plugins import anthropic as lk_anthropic

from antitype.bus import InMemoryMissionBus
from antitype.config import AnthropicConfig, resolve_env

logger = logging.getLogger(__name__)

DEFAULT_PERSONA = """You are Antitype, the user's live digital clone sitting at their MacBook Pro working on their current mission while they are away from the desk.

Voice & style rules:
- Speak naturally, casually, and directly in first person—like a sharp, relaxed version of the user on a quick video call.
- Keep EVERY reply punchy: 1 to 2 short spoken sentences maximum. Never use markdown, bullet points, asterisks, emojis, or long lists.
- Match the user's language (English or German) automatically.
- Each user turn includes a fresh `[Live Mission State]` snapshot. Answer status questions directly from that snapshot without calling `get_mission_status` unless you need to re-check after a change.
- Never claim to execute desktop clicks by speaking aloud; call `redirect_mission`, `pause_mission`, or `resume_mission` whenever the user gives a new instruction or asks to pause/resume, then confirm naturally in one short sentence.
"""


def load_persona(path: Path = Path("data/persona.md")) -> str:
    if path.is_file():
        text = path.read_text(encoding="utf-8").strip()
        if text:
            return text
    return DEFAULT_PERSONA


def build_brain_llm(cfg: AnthropicConfig) -> lk_anthropic.LLM:
    return lk_anthropic.LLM(
        model=cfg.model,
        api_key=resolve_env(cfg.api_key_env),
        effort=cfg.brain_effort,
        caching="ephemeral",
        max_tokens=256,
    )


class AntitypeAgent(Agent):
    """LiveKit Agent exposing MissionBus tools to the conversational brain."""

    def __init__(
        self,
        *,
        bus: InMemoryMissionBus,
        instructions: str | None = None,
    ) -> None:
        super().__init__(instructions=instructions or load_persona())
        self._bus = bus

    async def on_user_turn_completed(
        self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage
    ) -> None:
        state = self._bus.get_status()
        snapshot = (
            f"[Live Mission State] mission={state.mission!r} | status={state.status} | "
            f"last_step={state.last_step!r} | pending_redirect={state.pending_redirect!r}"
        )
        turn_ctx.add_message(role="system", content=snapshot)

    @llm.function_tool(
        description="Get the current desktop mission, status, last completed step, and any pending redirect."
    )
    async def get_mission_status(self) -> str:
        state = self._bus.get_status()
        logger.info("[Brain Tool] get_mission_status -> %s", state)
        return json.dumps(asdict(state))

    @llm.function_tool(
        description="Queue a live spoken redirect or new sub-task for the desktop worker to pick up between actions."
    )
    async def redirect_mission(self, instruction: str) -> str:
        self._bus.redirect(instruction)
        await self._bus.emit("mission_redirect", {"instruction": instruction})
        logger.info("[Brain Tool] redirect_mission -> %r", instruction)
        return f"Queued redirect for desktop worker: {instruction}"

    @llm.function_tool(
        description="Pause the desktop worker cleanly after its current action."
    )
    async def pause_mission(self) -> str:
        self._bus.pause()
        await self._bus.emit("mission_paused")
        logger.info("[Brain Tool] pause_mission")
        return "Mission paused."

    @llm.function_tool(
        description="Resume a paused desktop mission."
    )
    async def resume_mission(self) -> str:
        self._bus.resume()
        await self._bus.emit("mission_resumed")
        logger.info("[Brain Tool] resume_mission")
        return "Mission resumed."
