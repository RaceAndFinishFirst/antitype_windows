"""Relays what the dashboard's clone is doing to watch-only stage pages (OBS).

OBS shows /stage in its own browser, so it cannot see the dashboard. The page
that plays the voice reports state, mouth movement and any lifelike face
frames here, and each stage follows them. Everything stays in memory, and no
conversation text or audio passes through.
"""
from __future__ import annotations

import base64
from collections import deque
import threading
import time

STATES = ("idle", "listening", "thinking", "speaking")
MAX_VIEWERS = 4
MAX_FRAME_BYTES = 600_000
MAX_MOUTH_VALUES = 4000  # about a minute at 30 poses a second
PING_SECONDS = 5.0


class StageFullError(RuntimeError):
    """Too many stage pages are already open."""


class _Viewer:
    def __init__(self):
        self.events: deque[dict] = deque(maxlen=64)
        self.frame_seen = 0


class StageRelay:
    def __init__(self):
        self._changed = threading.Condition()
        self._viewers: list[_Viewer] = []
        self._state = "idle"
        self._speech: list[tuple[float, dict]] = []  # (due time, event), possibly already playing
        self._face = False
        self._frame = b""
        self._frame_number = 0

    def report(self, payload: dict) -> dict:
        """Accept one report from the page that plays the voice."""
        kind = payload.get("type")
        fields = {"state": {"state"}, "speech": {"in_ms", "fps", "mouth"}, "silence": set(),
                  "interrupted": set(), "face": {"showing"}}
        if not isinstance(kind, str) or kind not in fields or set(payload) != fields[kind] | {"type"}:
            raise ValueError("Unexpected stage report.")
        event, due = dict(payload), 0.0
        if kind == "state" and payload["state"] not in STATES:
            raise ValueError("Unknown stage state.")
        if kind == "face" and type(payload["showing"]) is not bool:
            raise ValueError("showing must be a boolean.")
        if kind == "speech":
            mouth = payload["mouth"]
            if type(payload["in_ms"]) is not int or not -60_000 <= payload["in_ms"] <= 120_000:
                raise ValueError("in_ms is out of range.")
            if type(payload["fps"]) is not int or not 10 <= payload["fps"] <= 60:
                raise ValueError("fps must be an integer from 10 through 60.")
            if (not isinstance(mouth, list) or not 2 <= len(mouth) <= MAX_MOUTH_VALUES or len(mouth) % 2
                    or not all(type(value) is int and 0 <= value <= 100 for value in mouth)):
                raise ValueError("mouth must be pairs of integers from 0 through 100.")
            due = time.monotonic() + payload["in_ms"] / 1000
        with self._changed:
            if kind == "state":
                self._state = payload["state"]
            elif kind == "speech":
                self._speech = [*self._playing(), (due, event)][-32:]
            elif kind in ("silence", "interrupted"):
                self._speech = []
            elif kind == "face":
                self._face = payload["showing"]
                self._frame = b""
            for viewer in self._viewers:
                viewer.events.append({**event, "due": due} if kind == "speech" else event)
            self._changed.notify_all()
            return {"watching": bool(self._viewers)}

    def set_frame(self, jpeg: bytes) -> dict:
        """Accept one picture of the lifelike face. Only the newest is kept."""
        if not jpeg.startswith(b"\xff\xd8") or len(jpeg) > MAX_FRAME_BYTES:
            raise ValueError("Expected a JPEG picture of at most 600 KB.")
        with self._changed:
            if self._face:
                self._frame = jpeg
                self._frame_number += 1
                self._changed.notify_all()
            return {"watching": bool(self._viewers)}

    def _playing(self) -> list[tuple[float, dict]]:
        now = time.monotonic()
        return [(due, event) for due, event in self._speech
                if due + len(event["mouth"]) / 2 / event["fps"] > now]

    def watch(self):
        """Yield events for one stage page: the current situation, then every change."""
        viewer = _Viewer()
        with self._changed:
            if len(self._viewers) >= MAX_VIEWERS:
                raise StageFullError("Too many stage pages are open. Close one first.")
            self._viewers.append(viewer)
            viewer.events.append({"type": "state", "state": self._state})
            viewer.events.append({"type": "face", "showing": self._face})
            viewer.events.extend({**event, "due": due} for due, event in self._playing())
        try:
            while True:
                with self._changed:
                    self._changed.wait_for(lambda: viewer.events or self._fresh_frame(viewer), PING_SECONDS)
                    if viewer.events:
                        event = viewer.events.popleft()
                    elif self._fresh_frame(viewer):
                        viewer.frame_seen = self._frame_number
                        event = {"type": "frame", "jpeg": self._frame}
                    else:
                        event = {"type": "ping"}
                if event["type"] == "speech":
                    # Relative times work whatever clock each browser uses.
                    due = event.pop("due")
                    event["in_ms"] = round((due - time.monotonic()) * 1000)
                elif event["type"] == "frame":
                    event["jpeg"] = base64.b64encode(event["jpeg"]).decode("ascii")
                yield event
        finally:
            with self._changed:
                self._viewers.remove(viewer)

    def _fresh_frame(self, viewer: _Viewer) -> bool:
        return bool(self._frame) and viewer.frame_seen != self._frame_number
