"""Gate E — Safe macOS Computer-Use + Live Redirect + Cmd+Shift+Esc Kill-Switch Spike.

Usage:
    uv run python spikes/gate_e_hands.py --mission "Open TextEdit and write a 2-line hello note"
    # Type a redirect in the terminal mid-run and press Enter to test live redirects.
    # Press Cmd+Shift+Esc anywhere on macOS to test the independent emergency kill-switch.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from antitype.bus import InMemoryMissionBus
from antitype.config import load_config
from antitype.hands import ComputerUseWorker, MacDesktopController, QuartzKillSwitch

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("gate_e_hands")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gate E: test macOS computer-use worker, live redirects, and Cmd+Shift+Esc kill-switch."
    )
    parser.add_argument(
        "--mission",
        type=str,
        default="Inspect the desktop and describe what is currently open without clicking anything destructive.",
        help="Safe desktop mission for claude-sonnet-5-5.",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=8,
        help="Maximum computer-use steps (default: 8).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify permissions, screenshot, Retina scaling, and kill-switch without calling Claude or moving mouse.",
    )
    return parser.parse_args()


async def _stdin_redirect_loop(bus: InMemoryMissionBus, stop_ev: asyncio.Event) -> None:
    if not sys.stdin.isatty():
        return
    loop = asyncio.get_running_loop()
    logger.info("Tip: type a live redirect here + Enter mid-run, or press Cmd+Shift+Esc to halt.")
    while not stop_ev.is_set():
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            return
        text = line.strip()
        if text:
            bus.redirect(text)
            logger.info("[Gate E] Queued live redirect: %r", text)


async def _run_async(args: argparse.Namespace) -> int:
    cfg = load_config()
    desktop = MacDesktopController(blocked_apps=cfg.safety.blocked_apps)
    perms = desktop.permission_status()
    logger.info(
        "macOS permissions: Accessibility=%s, ScreenRecording=%s | active_app=%r | backing_scale=%.1f",
        perms["accessibility"],
        perms["screen_recording"],
        desktop.active_app(),
        desktop.backing_scale,
    )

    bus = InMemoryMissionBus(mission=args.mission, status="running")

    def _on_kill() -> None:
        desktop.halt()
        bus.halt()

    killswitch = QuartzKillSwitch(on_trigger=_on_kill)
    armed = killswitch.start()
    logger.info("Cmd+Shift+Esc Quartz kill-switch armed=%s", armed)

    try:
        if args.dry_run:
            if perms["screen_recording"]:
                jpg, scale = desktop.screenshot()
                logger.info(
                    "Dry-run screenshot OK: %d bytes, display_size=%s, backing_scale=%.1f",
                    len(jpg),
                    desktop.display_size,
                    scale,
                )
            else:
                logger.warning(
                    "Screen Recording permission not granted yet; grant in System Settings -> Privacy & Security."
                )
            return 0

        stop_ev = asyncio.Event()
        stdin_task = asyncio.create_task(_stdin_redirect_loop(bus, stop_ev))
        try:
            worker = ComputerUseWorker(cfg=cfg.anthropic, desktop=desktop, bus=bus)
            await worker.run(max_steps=args.max_steps)
        finally:
            stop_ev.set()
            stdin_task.cancel()
        logger.info("Gate E finished. Final MissionState: %s", bus.get_status())
        return 0
    finally:
        killswitch.stop()


def main() -> int:
    return asyncio.run(_run_async(parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
