"""Native macOS desktop control, independent Quartz kill-switch, and computer-use worker."""

from .desktop import BlockedAppError, DesktopHaltedError, MacDesktopController
from .killswitch import QuartzKillSwitch
from .worker import ComputerUseWorker

__all__ = [
    "BlockedAppError",
    "ComputerUseWorker",
    "DesktopHaltedError",
    "MacDesktopController",
    "QuartzKillSwitch",
]
