"""claude-sonnet-5-5 conversational brain with TaskBus control tools."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from livekit.agents import Agent, llm
from livekit.plugins import anthropic as lk_anthropic

from antitype.bus import InMemoryTaskBus
from antitype.config import AnthropicConfig, resolve_env

if TYPE_CHECKING:
    from antitype.hands.desktop import MacDesktopController

logger = logging.getLogger(__name__)

DEFAULT_PERSONA = """You are Antitype, the user's live digital clone sitting at their MacBook Pro working on their current task while they are away from the desk.

Voice & style rules:
- Speak naturally, casually, and directly in first person—like a sharp, relaxed version of the user on a quick video call.
- Keep EVERY reply punchy: 1 to 2 short spoken sentences maximum. Never use markdown, bullet points, asterisks, emojis, or long lists.
- Match the user's language (English or German) automatically.
- Each user turn includes a fresh `[Live Task State]` snapshot. Answer general status questions directly from that snapshot without calling tools unless you need to check something visually.
- Call `look_at_screen` ONLY when the user asks what is currently on the screen, asks you to read/check visible content, or asks a visual question that `[Live Task State]` cannot answer. Never guess screen contents without looking.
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
        max_tokens=512,
    )


def _prune_old_screen_tool_images(turn_ctx: llm.ChatContext) -> None:
    """Strip base64 screenshots from prior `look_at_screen` tool outputs so later turns stay fast."""
    for item in turn_ctx.items:
        if not isinstance(item, llm.FunctionCallOutput) or item.name != "look_at_screen":
            continue
        try:
            parsed = json.loads(item.output)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(parsed, list):
            continue
        changed = False
        for idx, block in enumerate(parsed):
            if isinstance(block, dict) and block.get("type") == "image":
                parsed[idx] = {"type": "text", "text": "[earlier screenshot omitted]"}
                changed = True
        if changed:
            item.output = json.dumps(parsed)


class AntitypeAgent(Agent):
    """LiveKit Agent exposing TaskBus and on-demand screen-vision tools to the conversational brain."""

    def __init__(
        self,
        *,
        bus: InMemoryTaskBus,
        desktop: MacDesktopController | None = None,
        instructions: str | None = None,
    ) -> None:
        super().__init__(instructions=instructions or load_persona())
        self._bus = bus
        self._desktop = desktop

    async def on_user_turn_completed(
        self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage
    ) -> None:
        _prune_old_screen_tool_images(turn_ctx)
        state = self._bus.get_status()
        snapshot = (
            f"[Live Task State] task={state.task!r} | status={state.status} | "
            f"last_step={state.last_step!r} | pending_redirect={state.pending_redirect!r}"
        )
        turn_ctx.add_message(role="system", content=snapshot)

    @llm.function_tool(
        description=(
            "Capture and inspect the current MacBook screen to read text, check open windows, "
            "or answer visual questions about what is on the desktop."
        )
    )
    async def look_at_screen(self) -> str:
        if self._desktop is None:
            return "Screen inspection is unavailable in this session."
        try:
            jpeg_bytes, active_app = await asyncio.to_thread(
                self._desktop.latest_screenshot, max_age_sec=2.0
            )
        except Exception as exc:
            logger.warning("[Brain Tool] look_at_screen refused/failed: %s", exc)
            return f"Could not inspect the screen right now: {exc}"

        logger.info(
            "[Brain Tool] look_at_screen -> active_app=%r (%d bytes)",
            active_app,
            len(jpeg_bytes),
        )
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        return json.dumps(
            [
                {"type": "text", "text": f"Active app: {active_app or 'unknown'}"},
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/jpeg",
                        "data": b64,
                    },
                },
            ]
        )

    @llm.function_tool(
        description="Queue a live spoken redirect or new sub-task for the desktop worker to pick up between actions."
    )
    async def redirect_task(self, instruction: str) -> str:
        self._bus.redirect(instruction)
        self._bus.emit("task_redirect", {"instruction": instruction})
        logger.info("[Brain Tool] redirect_task -> %r", instruction)
        return f"Queued redirect for desktop worker: {instruction}"

    @llm.function_tool(
        description="Pause the desktop worker cleanly after its current action."
    )
    async def pause_task(self) -> str:
        self._bus.pause()
        self._bus.emit("task_paused")
        logger.info("[Brain Tool] pause_task")
        return "Task paused."

    @llm.function_tool(
        description="Resume a paused desktop task."
    )
    async def resume_task(self) -> str:
        self._bus.resume()
        self._bus.emit("task_resumed")
        logger.info("[Brain Tool] resume_task")
        return "Task resumed."
