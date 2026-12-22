"""Native macOS desktop control, independent Quartz kill-switch, and computer-use worker."""

from .errors import BlockedAppError, DesktopHaltedError


def __getattr__(name):
    # Don't import PyObjC when Windows is running with no desktop access.
    if name == "MacDesktopController":
        from .desktop import MacDesktopController
        return MacDesktopController
    if name == "QuartzKillSwitch":
        from .killswitch import QuartzKillSwitch
        return QuartzKillSwitch
    if name == "ComputerUseWorker":
        from .worker import ComputerUseWorker
        return ComputerUseWorker
    raise AttributeError(name)

__all__ = [
    "BlockedAppError",
    "ComputerUseWorker",
    "DesktopHaltedError",
    "MacDesktopController",
    "QuartzKillSwitch",
]
