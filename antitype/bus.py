"""In-memory thread-safe TaskBus coordinating Brain, Worker, and UI events."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
import threading
import time
from typing import Any, Literal

_MAX_SUBSCRIBER_QUEUE = 128


@dataclass
class TaskState:
    task: str
    status: Literal["idle", "running", "paused", "halted", "done", "error"]
    last_step: str
    pending_redirect: str | None = None


def _enqueue_drop_oldest(queue: asyncio.Queue[dict[str, Any]], event: dict[str, Any]) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(event)
    except asyncio.QueueFull:
        pass


class InMemoryTaskBus:
    """Thread-safe task state + async event fanout bus."""

    def __init__(
        self,
        task: str = "",
        status: Literal["idle", "running", "paused", "halted", "done", "error"] = "idle",
        last_step: str = "",
    ) -> None:
        self._lock = threading.Lock()
        self._state = TaskState(
            task=task,
            status=status,
            last_step=last_step,
            pending_redirect=None,
        )
        self._state_version = 0
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()
        self._waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()

    @property
    def state_version(self) -> int:
        with self._lock:
            return self._state_version

    def _notify_waiters_locked(self) -> None:
        self._state_version += 1
        for loop, ev in list(self._waiters):
            if not loop.is_closed():
                loop.call_soon_threadsafe(ev.set)

    def get_status(self) -> TaskState:
        with self._lock:
            return replace(self._state)

    def redirect(self, instruction: str) -> None:
        with self._lock:
            if self._state.status in ("halted", "error"):
                return
            self._state.pending_redirect = instruction.strip()
            self._notify_waiters_locked()

    def pause(self) -> None:
        with self._lock:
            if self._state.status not in ("halted", "error"):
                self._state.status = "paused"
                self._notify_waiters_locked()

    def resume(self) -> None:
        with self._lock:
            if self._state.status not in ("halted", "error"):
                self._state.status = "running"
                self._notify_waiters_locked()

    def mark_done(self, summary: str | None = None, *, reason: str = "completed") -> None:
        emit_payload: dict[str, Any] | None = None
        with self._lock:
            if summary is not None and self._state.status not in ("halted", "error"):
                self._state.last_step = summary.strip()
            if self._state.status not in ("halted", "paused", "done", "error"):
                self._state.status = "done"
                self._notify_waiters_locked()
                emit_payload = {
                    "task": self._state.task,
                    "summary": self._state.last_step,
                    "reason": reason,
                }
        if emit_payload is not None:
            self.emit("task_done", emit_payload)

    def mark_failed(self, detail: str) -> None:
        emit_payload: dict[str, Any] | None = None
        clean = detail.strip() or "Desktop worker encountered an error."
        with self._lock:
            if self._state.status not in ("halted", "error"):
                self._state.last_step = f"Error: {clean}"
                self._state.status = "error"
                self._state.pending_redirect = None
                self._notify_waiters_locked()
                emit_payload = {
                    "task": self._state.task,
                    "detail": clean,
                }
        if emit_payload is not None:
            self.emit("task_error", emit_payload)

    def halt(self) -> None:
        should_emit = False
        with self._lock:
            if self._state.status != "halted":
                self._state.status = "halted"
                self._notify_waiters_locked()
                should_emit = True
        if should_emit:
            self.emit("task_halted")

    def report_step(self, summary: str) -> None:
        with self._lock:
            self._state.last_step = summary.strip()

    def pop_redirect(self) -> str | None:
        with self._lock:
            if self._state.status in ("halted", "error"):
                self._state.pending_redirect = None
                return None
            redirect = self._state.pending_redirect
            self._state.pending_redirect = None
            if redirect and self._state.status == "done":
                self._state.status = "running"
                self._notify_waiters_locked()
            return redirect

    async def wait_for_change(
        self, seen_version: int, *, timeout: float | None = None
    ) -> int:
        """Sleep until task status or pending_redirect changes beyond `seen_version`."""
        loop = asyncio.get_running_loop()
        ev = asyncio.Event()
        entry = (loop, ev)
        with self._lock:
            if self._state_version != seen_version:
                return self._state_version
            self._waiters.add(entry)
        try:
            if timeout is None:
                await ev.wait()
            else:
                try:
                    await asyncio.wait_for(ev.wait(), timeout=timeout)
                except asyncio.TimeoutError:
                    pass
            with self._lock:
                return self._state_version
        finally:
            with self._lock:
                self._waiters.discard(entry)

    def emit(self, kind: str, payload: dict[str, Any] | None = None) -> None:
        """Thread-safe, non-blocking event publish (callable from asyncio or OS threads)."""
        event: dict[str, Any] = {
            "kind": kind,
            "ts": time.time(),
            "payload": payload or {},
        }
        with self._lock:
            subs = list(self._subscribers)
        for loop, queue in subs:
            if not loop.is_closed():
                loop.call_soon_threadsafe(_enqueue_drop_oldest, queue, event)

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_MAX_SUBSCRIBER_QUEUE)
        entry = (loop, queue)
        with self._lock:
            self._subscribers.add(entry)
        try:
            while True:
                yield await queue.get()
        finally:
            with self._lock:
                self._subscribers.discard(entry)
