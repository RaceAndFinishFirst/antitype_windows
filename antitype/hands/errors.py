"""Platform-independent desktop safety errors."""


class DesktopHaltedError(RuntimeError):
    """Raised when the emergency kill-switch has halted desktop input."""


class BlockedAppError(RuntimeError):
    """Raised when the foreground app is in safety.blocked_apps."""
