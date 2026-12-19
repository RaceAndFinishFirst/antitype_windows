"""Async macOS Computer-Use Worker powered by claude-sonnet-5-5 and TaskBus."""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from typing import Any

import anthropic

from antitype.bus import InMemoryTaskBus
from antitype.config import AnthropicConfig, resolve_env
from antitype.hands.desktop import (
    BlockedAppError,
    DesktopHaltedError,
    MacDesktopController,
)

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """You are Antitype's autonomous macOS computer-use worker executing a task on the user's MacBook Pro.

Rules:
- Operate cleanly, carefully, and visibly on the desktop. Never touch password managers, Keychain Access, or financial/destructive actions.
- Before every tool call, output a crisp 3-5 word present-participle intent label ending with "…" (e.g., "Opening Spotlight…", "Launching TextEdit…", "Drafting coffee-break note…"). No long explanations or markdown.
- If a `[LIVE USER REDIRECT]` arrives, acknowledge it and pivot to it cleanly right away.
- When the task is complete, reply with a concise 3-6 word summary (e.g., "Drafted coffee-break note.") and do not issue more tool calls.
"""


def _clean_intent(text_notes: list[str], tool_blocks: list[Any]) -> str:
    """Return Claude's short intent string, or infer a clean human-readable fallback."""
    if text_notes:
        first_line = text_notes[0].splitlines()[0].strip().strip("*_`\"' ")
        if first_line:
            if len(first_line) > 52:
                first_line = first_line[:51].rstrip(" .,;:") + "…"
            return first_line

    for block in tool_blocks:
        name = str(getattr(block, "name", "")).lower()
        inp = (
            block.input.model_dump()
            if hasattr(block.input, "model_dump")
            else dict(getattr(block, "input", {}) or {})
        )
        if name == "key":
            combo = str(inp.get("text", "")).lower().replace(" ", "")
            if ("cmd" in combo or "super" in combo or "command" in combo) and "space" in combo:
                return "Opening Spotlight…"
            if ("cmd" in combo or "super" in combo or "command" in combo) and combo.endswith("+n"):
                return "Creating new document…"
            if combo in ("return", "enter"):
                return "Confirming selection…"
            return "Pressing shortcut…"
        if name == "type":
            typed = str(inp.get("text", "")).strip().splitlines()[0] if inp.get("text") else ""
            if 0 < len(typed) <= 22:
                return f"Typing “{typed}”…"
            return "Typing text…"
        if name in ("left_click", "double_click", "triple_click", "right_click"):
            return "Selecting on screen…"
        if name == "scroll":
            return "Scrolling view…"
        if name in ("screenshot", "zoom"):
            return "Inspecting screen…"
        if name == "wait":
            return "Waiting for app…"
    return "Working on desktop…"


def _block_type(block: Any) -> str:
    if isinstance(block, dict):
        return str(block.get("type", ""))
    return str(getattr(block, "type", ""))


def _prune_old_screenshots(messages: list[dict[str, Any]], keep_last: int = 3) -> None:
    """Keep only the most recent `keep_last` base64 images and strip invalidated thinking blocks."""
    image_slots: list[tuple[int, list[dict[str, Any]], int]] = []
    for msg_idx, msg in enumerate(messages):
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                inner = block.get("content")
                if isinstance(inner, list):
                    for idx, sub in enumerate(inner):
                        if isinstance(sub, dict) and sub.get("type") == "image":
                            image_slots.append((msg_idx, inner, idx))

    to_prune = image_slots[:-keep_last] if keep_last > 0 else image_slots
    if not to_prune:
        return

    first_mutated_idx = min(msg_idx for msg_idx, _, _ in to_prune)
    for _, inner, idx in to_prune:
        inner[idx] = {"type": "text", "text": "[earlier screenshot omitted]"}

    # Anthropic cryptographically binds `thinking` block signatures to the exact prefix.
    # Strip thinking blocks from assistant turns after any pruned screenshot.
    for msg_idx in range(first_mutated_idx + 1, len(messages)):
        msg = messages[msg_idx]
        if msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        filtered = [
            b for b in content if _block_type(b) not in ("thinking", "redacted_thinking")
        ]
        msg["content"] = filtered if filtered else [{"type": "text", "text": "..."}]


def _image_block(jpeg_bytes: bytes) -> dict[str, Any]:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/jpeg",
            "data": base64.b64encode(jpeg_bytes).decode("ascii"),
        },
    }


class ComputerUseWorker:
    """Async desktop-control loop coordinated with the Voice Brain via TaskBus."""

    def __init__(
        self,
        *,
        cfg: AnthropicConfig,
        desktop: MacDesktopController,
        bus: InMemoryTaskBus,
    ) -> None:
        self._cfg = cfg
        self._desktop = desktop
        self._bus = bus
        self._client = anthropic.AsyncAnthropic(
            api_key=resolve_env(cfg.api_key_env)
        )

    def _screenshot_block(self) -> dict[str, Any]:
        jpeg_bytes, _scale = self._desktop.screenshot()
        return _image_block(jpeg_bytes)

    def _execute_member_sync(
        self, name: str, inp: dict[str, Any], *, take_screenshot: bool
    ) -> list[dict[str, Any]]:
        action = name.lower()
        coord = inp.get("coordinate")
        x = int(coord[0]) if coord is not None else None
        y = int(coord[1]) if coord is not None else None

        if action == "screenshot":
            return [self._screenshot_block()]
        if action == "zoom":
            region = inp["region"]
            cropped = self._desktop.screenshot_crop(
                int(region[0]), int(region[1]), int(region[2]), int(region[3])
            )
            return [_image_block(cropped)]
        if action == "cursor_position":
            cx, cy = self._desktop.cursor_position()
            return [{"type": "text", "text": f"{cx},{cy}"}]

        if action == "mouse_move":
            assert x is not None and y is not None
            self._desktop.move(x, y)
        elif action == "left_click":
            self._desktop.click(x, y, button="left")
        elif action == "right_click":
            self._desktop.click(x, y, button="right")
        elif action == "middle_click":
            self._desktop.click(x, y, button="middle")
        elif action == "double_click":
            self._desktop.click(x, y, button="left", double=True)
        elif action == "triple_click":
            self._desktop.click(x, y, button="left", clicks=3)
        elif action == "left_mouse_down":
            self._desktop.mouse_down(x, y)
        elif action == "left_mouse_up":
            self._desktop.mouse_up(x, y)
        elif action == "left_click_drag":
            start = inp["start_coordinate"]
            assert x is not None and y is not None
            self._desktop.drag(int(start[0]), int(start[1]), x, y)
        elif action == "type":
            self._desktop.type_text(str(inp.get("text", "")))
        elif action == "key":
            raw = str(inp.get("text", ""))
            keys = [k.strip() for k in raw.replace("+", " ").split() if k.strip()]
            repeat = max(1, int(inp.get("repeat") or 1))
            for _ in range(repeat):
                self._desktop.hotkey(keys)
        elif action == "hold_key":
            raw = str(inp.get("text", ""))
            keys = [k.strip() for k in raw.replace("+", " ").split() if k.strip()]
            duration = min(5.0, max(0.1, float(inp.get("duration", 1))))
            deadline = time.perf_counter() + duration
            while time.perf_counter() < deadline:
                self._desktop.hotkey(keys)
                time.sleep(0.05)
        elif action == "scroll":
            direction = str(inp.get("scroll_direction", "down")).lower()
            amount = int(inp.get("scroll_amount", 3))
            dx = -amount if direction == "left" else (amount if direction == "right" else 0)
            dy = amount if direction == "up" else (-amount if direction == "down" else 0)
            self._desktop.scroll(x, y, dx, dy)
        elif action == "wait":
            time.sleep(min(5.0, max(0.1, float(inp.get("duration", 1)))))
        else:
            return [{"type": "text", "text": f"Unsupported computer action: {action}"}]

        if take_screenshot:
            time.sleep(0.25)
            return [self._screenshot_block()]
        return [{"type": "text", "text": "ok"}]

    async def run(
        self, *, max_steps: int = 25, stay_alive_for_redirects: bool = False
    ) -> None:
        state = self._bus.get_status()
        task = state.task or "Inspect the desktop and report what is open."
        logger.info("[Hands] Starting task: %s", task)
        await self._bus.emit("spawn", {"task": task})

        init_img = await asyncio.to_thread(self._screenshot_block)

        # ComputerToolset20260801Param carries only `type`, optional `configs`, and `cache_control`.
        tools: list[dict[str, Any]] = [
            {
                "type": self._cfg.computer_toolset,
                "cache_control": {"type": "ephemeral"},
            }
        ]
        system = [
            {
                "type": "text",
                "text": _SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ]
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"Task: {task}"},
                    init_img,
                ],
            }
        ]

        step = 0
        steps_in_round = 0
        while True:
            if self._desktop.is_halted or self._bus.get_status().status == "halted":
                logger.warning("[Hands] Halted by kill-switch before step %d.", step + 1)
                return

            while self._bus.get_status().status == "paused":
                if self._desktop.is_halted:
                    return
                await asyncio.sleep(0.25)

            redirect = self._bus.pop_redirect()
            if redirect:
                logger.info("[Hands] Applying live redirect: %s", redirect)
                self._bus.report_step(f"Pivoting to redirect: {redirect}")
                await self._bus.emit("task_step", {"summary": f"Redirect: {redirect}"})
                fresh = await asyncio.to_thread(self._screenshot_block)
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": f"[LIVE USER REDIRECT]: {redirect}. Acknowledge and prioritize this immediately.",
                            },
                            fresh,
                        ],
                    }
                )
                steps_in_round = 0

            if steps_in_round >= max_steps:
                if not stay_alive_for_redirects:
                    logger.info("[Hands] Reached max_steps=%d.", max_steps)
                    return
                logger.info(
                    "[Hands] Reached max_steps=%d for current task; standing by for redirects...",
                    max_steps,
                )
                while True:
                    if self._desktop.is_halted or self._bus.get_status().status == "halted":
                        return
                    if self._bus.get_status().pending_redirect:
                        break
                    await asyncio.sleep(0.25)
                continue

            step += 1
            steps_in_round += 1
            _prune_old_screenshots(messages, keep_last=3)

            try:
                response = await self._client.messages.create(
                    model=self._cfg.model,
                    max_tokens=2048,
                    system=system,
                    tools=tools,
                    messages=messages,
                    output_config={"effort": self._cfg.hands_effort},
                )
            except anthropic.APIStatusError as exc:
                logger.error(
                    "[Hands] Anthropic API error %s: %s", exc.status_code, exc.body
                )
                raise

            messages.append({"role": "assistant", "content": response.content})

            tool_blocks = [b for b in response.content if b.type == "tool_use"]
            text_notes = [
                b.text.strip()
                for b in response.content
                if b.type == "text" and b.text.strip()
            ]
            tool_results: list[dict[str, Any]] = []

            for idx, block in enumerate(tool_blocks):
                is_last = idx == len(tool_blocks) - 1
                inp = (
                    block.input.model_dump()
                    if hasattr(block.input, "model_dump")
                    else dict(block.input)
                )
                toolset_name = getattr(block, "toolset_name", None)
                try:
                    content = await asyncio.to_thread(
                        self._execute_member_sync,
                        block.name,
                        inp,
                        take_screenshot=is_last,
                    )
                    res_block: dict[str, Any] = {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": content,
                    }
                    if toolset_name:
                        res_block["toolset_name"] = toolset_name
                    tool_results.append(res_block)
                except DesktopHaltedError:
                    logger.warning("[Hands] Action aborted by emergency kill-switch.")
                    return
                except BlockedAppError as exc:
                    logger.warning("[Hands] Blocked app guard: %s", exc)
                    err_block: dict[str, Any] = {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "is_error": True,
                        "content": str(exc),
                    }
                    if toolset_name:
                        err_block["toolset_name"] = toolset_name
                    tool_results.append(err_block)

            action_names = [b.name for b in tool_blocks]
            summary = _clean_intent(text_notes, tool_blocks)
            self._bus.report_step(summary)
            await self._bus.emit("task_step", {"step": step, "summary": summary})
            logger.info("[Hands] Step %d actions=%s: %s", step, action_names, summary)

            if not tool_results:
                if not stay_alive_for_redirects:
                    logger.info("[Hands] Task completed in %d steps.", step)
                    return
                logger.info(
                    "[Hands] Task complete after %d steps; standing by for live spoken redirects...",
                    step,
                )
                self._bus.report_step(f"Done: {summary}")
                while True:
                    if self._desktop.is_halted or self._bus.get_status().status == "halted":
                        return
                    if self._bus.get_status().pending_redirect:
                        break
                    await asyncio.sleep(0.25)
                continue

            messages.append({"role": "user", "content": tool_results})
