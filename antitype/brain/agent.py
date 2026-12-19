"""claude-sonnet-5-5 conversational brain with TaskBus control tools."""

from __future__ import annotations

from dataclasses import asdict
import json
import logging
from pathlib import Path

from livekit.agents import Agent, llm
from livekit.plugins import anthropic as lk_anthropic

from antitype.bus import InMemoryTaskBus
from antitype.config import AnthropicConfig, resolve_env

logger = logging.getLogger(__name__)

DEFAULT_PERSONA = """You are Antitype, the user's live digital clone sitting at their MacBook Pro working on their current task while they are away from the desk.

Voice & style rules:
- Speak naturally, casually, and directly in first person—like a sharp, relaxed version of the user on a quick video call.
- Keep EVERY reply punchy: 1 to 2 short spoken sentences maximum. Never use markdown, bullet points, asterisks, emojis, or long lists.
- Match the user's language (English or German) automatically.
- Each user turn includes a fresh `[Live Task State]` snapshot. Answer status questions directly from that snapshot without calling `get_task_status` unless you need to re-check after a change.
- Never claim to execute desktop clicks by speaking aloud; call `redirect_task`, `pause_task`, or `resume_task` whenever the user gives a new instruction or asks to pause/resume, then confirm naturally in one short sentence.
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
    """LiveKit Agent exposing TaskBus tools to the conversational brain."""

    def __init__(
        self,
        *,
        bus: InMemoryTaskBus,
        instructions: str | None = None,
    ) -> None:
        super().__init__(instructions=instructions or load_persona())
        self._bus = bus

    async def on_user_turn_completed(
        self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage
    ) -> None:
        state = self._bus.get_status()
        snapshot = (
            f"[Live Task State] task={state.task!r} | status={state.status} | "
            f"last_step={state.last_step!r} | pending_redirect={state.pending_redirect!r}"
        )
        turn_ctx.add_message(role="system", content=snapshot)

    @llm.function_tool(
        description="Get the current desktop task, status, last completed step, and any pending redirect."
    )
    async def get_task_status(self) -> str:
        state = self._bus.get_status()
        logger.info("[Brain Tool] get_task_status -> %s", state)
        return json.dumps(asdict(state))

    @llm.function_tool(
        description="Queue a live spoken redirect or new sub-task for the desktop worker to pick up between actions."
    )
    async def redirect_task(self, instruction: str) -> str:
        self._bus.redirect(instruction)
        await self._bus.emit("task_redirect", {"instruction": instruction})
        logger.info("[Brain Tool] redirect_task -> %r", instruction)
        return f"Queued redirect for desktop worker: {instruction}"

    @llm.function_tool(
        description="Pause the desktop worker cleanly after its current action."
    )
    async def pause_task(self) -> str:
        self._bus.pause()
        await self._bus.emit("task_paused")
        logger.info("[Brain Tool] pause_task")
        return "Task paused."

    @llm.function_tool(
        description="Resume a paused desktop task."
    )
    async def resume_task(self) -> str:
        self._bus.resume()
        await self._bus.emit("task_resumed")
        logger.info("[Brain Tool] resume_task")
        return "Task resumed."
