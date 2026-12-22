"""Native desktop control, independent emergency stop, and computer-use worker."""

from .errors import BlockedAppError, BlockedShortcutError, DesktopHaltedError


def __getattr__(name):
    # Don't import PyObjC when Windows is running with no desktop access.
    if name == "MacDesktopController":
        from .desktop import MacDesktopController
        return MacDesktopController
    if name == "QuartzKillSwitch":
        from .killswitch import QuartzKillSwitch
        return QuartzKillSwitch
    if name == "WindowsDesktopController":
        from .windows import WindowsDesktopController
        return WindowsDesktopController
    if name == "WindowsKillSwitch":
        from .windows_killswitch import WindowsKillSwitch
        return WindowsKillSwitch
    if name == "ComputerUseWorker":
        from .worker import ComputerUseWorker
        return ComputerUseWorker
    raise AttributeError(name)

__all__ = [
    "BlockedAppError",
    "BlockedShortcutError",
    "ComputerUseWorker",
    "DesktopHaltedError",
    "MacDesktopController",
    "QuartzKillSwitch",
    "WindowsDesktopController",
    "WindowsKillSwitch",
]
