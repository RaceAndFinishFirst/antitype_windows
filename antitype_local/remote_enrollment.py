"""One-device, short-lived permission for Global Connect clone enrollment.

A paired caller is not automatically an enrollment administrator. A separate
one-time code is issued on the host page, redeemed by a paired device, and
consumed. Nothing about the grant is written to disk or logs.
"""
from __future__ import annotations

import hashlib
import math
import secrets
import threading
import time

TTL_SECONDS = 600
MAX_ATTEMPTS = 5
STATUS = "/api/clone/remote/status"
HOST_ROUTES = {"/api/clone/remote/grant", "/api/clone/remote/revoke"}
DEVICE_ROUTES = {"/api/clone/remote/unlock", "/api/clone/remote/end"}
SETTINGS_STATUS = "/api/settings/remote/status"
SETTINGS_HOST_ROUTES = {"/api/settings/remote/grant", "/api/settings/remote/revoke"}
SETTINGS_DEVICE_ROUTES = {"/api/settings/remote/unlock", "/api/settings/remote/end"}


class EnrollmentDenied(PermissionError):
    """A deliberately rejected permission request, safe to describe to the user."""


class EnrollmentGate:
    def __init__(self, label="training"):
        self._lock = threading.Lock()
        self.label = label
        self.connected = False
        self._clear()

    def _clear(self):
        self._code = None
        self._device = None
        self._deadline = 0.0
        self._attempts = 0

    def _remaining(self):
        remaining = max(0, math.ceil(self._deadline - time.monotonic()))
        if not remaining:
            self._clear()
        return remaining

    @staticmethod
    def _digest(device):
        if not isinstance(device, str) or not device:
            raise EnrollmentDenied("Pair this device first.")
        return hashlib.sha256(device.encode("utf-8")).digest()

    def _matches(self, device):
        return self._device is not None and secrets.compare_digest(self._device, self._digest(device))

    def _host_status(self):
        remain = self._remaining()
        return {"connected": self.connected, "remaining_seconds": remain,
                "claimed": self._device is not None, "code": self._code}

    def host_status(self):
        with self._lock:
            return self._host_status()

    def grant(self):
        with self._lock:
            if not self.connected:
                raise EnrollmentDenied("Enable Global Connect on this PC first.")
            self._clear()
            self._code = f"{secrets.randbelow(10**6):06d}"
            self._deadline = time.monotonic() + TTL_SECONDS
            return self._host_status()

    def revoke(self):
        with self._lock:
            self._clear()
            return self._host_status()

    def _device_status(self, device):
        remain = self._remaining()
        return {"remaining_seconds": remain, "available": self._code is not None,
                "unlocked": bool(remain and self._matches(device))}

    def device_status(self, device):
        with self._lock:
            return self._device_status(device)

    def unlock(self, device, code):
        digest = self._digest(device)
        with self._lock:
            if not self._remaining() or self._code is None:
                raise EnrollmentDenied(f"Generate a new {self.label} code on the host PC.")
            if not isinstance(code, str) or not code.isascii() or len(code) != 6 or not code.isdigit():
                raise ValueError(f"Enter the six-digit {self.label} code shown on your PC.")
            if not secrets.compare_digest(code, self._code):
                self._attempts += 1
                if self._attempts >= MAX_ATTEMPTS:
                    self._clear()
                    raise EnrollmentDenied(f"{self.label.capitalize()} code locked. Generate a new one on the host PC.")
                raise EnrollmentDenied(f"That {self.label} code is not correct.")
            self._code = None
            self._device = digest
            return self._device_status(device)

    def end(self, device):
        with self._lock:
            if not self._remaining() or not self._matches(device):
                raise EnrollmentDenied(f"{self.label.capitalize()} access is not enabled for this device.")
            self._clear()
            return self._device_status(device)

    def authorized(self, device, action):
        """Re-check after the HTTP body was read. Serialize writes with revoke."""
        with self._lock:
            if not self._remaining() or not self._matches(device):
                raise EnrollmentDenied(f"{self.label.capitalize()} is locked. Unlock it with a current code from the host PC.")
            return action()
