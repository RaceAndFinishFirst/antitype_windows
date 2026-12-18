"""In-memory thread-safe MissionBus coordinating Brain, Worker, and UI events."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
import threading
import time
from typing import Any, Literal

from antitype.protocols import MissionState


class InMemoryMissionBus:
    """Thread-safe mission state + async event fanout bus."""

    def __init__(
        self,
        mission: str = "",
        status: Literal["idle", "running", "paused", "halted", "done"] = "idle",
        last_step: str = "",
    ) -> None:
        self._lock = threading.Lock()
        self._state = MissionState(
            mission=mission,
            status=status,
            last_step=last_step,
            pending_redirect=None,
        )
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def get_status(self) -> MissionState:
        with self._lock:
            return replace(self._state)

    def redirect(self, instruction: str) -> None:
        with self._lock:
            self._state.pending_redirect = instruction.strip()

    def pause(self) -> None:
        with self._lock:
            if self._state.status != "halted":
                self._state.status = "paused"

    def resume(self) -> None:
        with self._lock:
            if self._state.status != "halted":
                self._state.status = "running"

    def halt(self) -> None:
        with self._lock:
            self._state.status = "halted"

    def report_step(self, summary: str) -> None:
        with self._lock:
            self._state.last_step = summary.strip()

    def pop_redirect(self) -> str | None:
        with self._lock:
            redirect = self._state.pending_redirect
            self._state.pending_redirect = None
            return redirect

    async def emit(
        self, kind: str, payload: dict[str, Any] | None = None
    ) -> None:
        event: dict[str, Any] = {
            "kind": kind,
            "ts": time.time(),
            "payload": payload or {},
        }
        for queue in list(self._subscribers):
            queue.put_nowait(event)

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._subscribers.add(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self._subscribers.discard(queue)
