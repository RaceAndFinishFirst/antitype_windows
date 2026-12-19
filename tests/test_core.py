"""Fast, GPU-free unit tests for Antitype core runtime modules."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from aiohttp.test_utils import make_mocked_request
from livekit.agents import llm

from antitype.brain.agent import (
    AntitypeAgent,
    _prune_old_screen_tool_images,
    run_proactive_updates,
)
from antitype.bus import InMemoryTaskBus
from antitype.cli import handle_remote_control
from antitype.config import load_config, load_dotenv_file
from antitype.hands.worker import (
    _is_search_launcher_hotkey,
    _mark_rolling_cache_breakpoint,
    _prune_old_screenshots,
)
from antitype.web_server import create_web_app


class ConfigTests(unittest.TestCase):
    def test_load_dotenv_preserves_inner_quotes_and_existing_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "# comment",
                        'ANTITYPE_TEST_A="hello"',
                        "ANTITYPE_TEST_B='world'",
                        'ANTITYPE_TEST_C=has"quote',
                        "ANTITYPE_TEST_EXISTING=from_file",
                    ]
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(
                os.environ, {"ANTITYPE_TEST_EXISTING": "from_env"}, clear=False
            ):
                os.environ.pop("ANTITYPE_TEST_A", None)
                os.environ.pop("ANTITYPE_TEST_B", None)
                os.environ.pop("ANTITYPE_TEST_C", None)
                load_dotenv_file(env_path)
                self.assertEqual(os.environ["ANTITYPE_TEST_A"], "hello")
                self.assertEqual(os.environ["ANTITYPE_TEST_B"], "world")
                self.assertEqual(os.environ["ANTITYPE_TEST_C"], 'has"quote')
                self.assertEqual(os.environ["ANTITYPE_TEST_EXISTING"], "from_env")

    def test_load_config_ignores_unknown_legacy_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "antitype.toml"
            cfg_path.write_text(
                '[avatar]\nprovider = "anam"\navatar_id = "abc"\n'
                '[safety]\nkill_switch = "cmd+shift+escape"\nallow_shell_tool = false\n'
                'blocked_apps = ["1Password"]\n',
                encoding="utf-8",
            )
            cfg = load_config(cfg_path, dotenv_path=Path(tmp) / ".missing_env")
            self.assertEqual(cfg.avatar.avatar_id, "abc")
            self.assertEqual(cfg.safety.blocked_apps, ["1Password"])


class TaskBusTests(unittest.IsolatedAsyncioTestCase):
    async def test_state_transitions_and_cross_thread_wakeup(self) -> None:
        bus = InMemoryTaskBus(task="Draft note", status="running")
        received: list[dict] = []

        async def _collect() -> None:
            async for ev in bus.events():
                received.append(ev)
                if ev["kind"] == "task_halted":
                    break

        task = asyncio.create_task(_collect())
        await asyncio.sleep(0.01)

        bus.emit("spawn", {"task": "Draft note"})
        bus.pause()
        self.assertEqual(bus.get_status().status, "paused")
        bus.resume()
        self.assertEqual(bus.get_status().status, "running")
        bus.mark_done("Done: Drafted note")
        self.assertEqual(bus.get_status().status, "done")

        ver = bus.state_version

        def _send_redirect() -> None:
            time.sleep(0.02)
            bus.redirect("Open Safari")

        threading.Thread(target=_send_redirect).start()
        t0 = time.perf_counter()
        new_ver = await bus.wait_for_change(ver, timeout=1.0)
        self.assertGreater(new_ver, ver)
        self.assertLess(time.perf_counter() - t0, 0.25)
        self.assertEqual(bus.pop_redirect(), "Open Safari")
        self.assertEqual(bus.get_status().status, "running")

        threading.Thread(target=bus.halt).start()
        await asyncio.wait_for(task, timeout=1.0)
        self.assertEqual(bus.get_status().status, "halted")
        self.assertEqual([e["kind"] for e in received], ["spawn", "task_done", "task_halted"])

        # Halted state cannot be resumed or emit duplicate task_halted events
        bus.resume()
        self.assertEqual(bus.get_status().status, "halted")


class ProactiveUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_proactive_updates_done_blocked_halted_and_stale_skip(self) -> None:
        class _FakeSession:
            def __init__(self) -> None:
                self.agent_state = "listening"
                self.user_state = "listening"
                self.calls: list[dict] = []

            def generate_reply(self, **kwargs) -> None:
                self.calls.append(kwargs)

        bus = InMemoryTaskBus(task="Draft note", status="running")
        session = _FakeSession()
        stop_ev = asyncio.Event()
        listener = asyncio.create_task(
            run_proactive_updates(
                bus=bus,
                session=session,
                allow_interruptions=True,
                stop_event=stop_ev,
                idle_wait_timeout_sec=1.0,
                idle_poll_sec=0.01,
                blocked_cooldown_sec=5.0,
            )
        )
        await asyncio.sleep(0.02)

        try:
            # 1. Blocked app triggers once; immediate repeat is suppressed by cooldown
            bus.emit("task_blocked", {"app": "1Password", "detail": "blocked"})
            bus.emit("task_blocked", {"app": "1Password", "detail": "blocked"})
            await asyncio.sleep(0.06)
            self.assertEqual(len(session.calls), 1)
            self.assertIn("1Password", session.calls[0]["instructions"])
            self.assertEqual(session.calls[0]["tool_choice"], "none")

            # 2. task_done while user is speaking waits, and is skipped if user redirects
            session.user_state = "speaking"
            bus.mark_done("Done: Drafted note.")
            await asyncio.sleep(0.04)
            self.assertEqual(len(session.calls), 1)
            bus.redirect("Also open Safari")
            session.user_state = "listening"
            await asyncio.sleep(0.06)
            self.assertEqual(len(session.calls), 1)  # stale task_done skipped

            # 3. Clean task_done when idle announces naturally
            bus.pop_redirect()
            bus.mark_done("Done: Opened Safari.")
            await asyncio.sleep(0.06)
            self.assertEqual(len(session.calls), 2)
            self.assertIn("Opened Safari.", session.calls[1]["instructions"])

            # 4. Duplicate halt() only emits/announces once
            bus.halt()
            bus.halt()
            await asyncio.sleep(0.06)
            self.assertEqual(len(session.calls), 3)
            self.assertIn("kill-switch", session.calls[2]["instructions"])
        finally:
            stop_ev.set()
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)


class BrainAndWorkerTests(unittest.TestCase):
    def test_prune_old_screen_tool_images(self) -> None:
        ctx = llm.ChatContext()
        payload = json.dumps(
            [
                {"type": "text", "text": "Active app: Safari"},
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAA"},
                },
            ]
        )
        ctx.items.append(
            llm.FunctionCallOutput(
                call_id="c1", name="look_at_screen", output=payload, is_error=False
            )
        )
        _prune_old_screen_tool_images(ctx)
        out = json.loads(ctx.items[0].output)
        self.assertEqual(out[0]["text"], "Active app: Safari")
        self.assertEqual(out[1]["type"], "text")
        self.assertIn("omitted", out[1]["text"])

    def test_brain_agent_omits_redundant_get_task_status_tool(self) -> None:
        agent = AntitypeAgent(bus=InMemoryTaskBus(task="t"))
        self.assertFalse(hasattr(agent, "get_task_status"))

    def test_worker_batched_screenshot_pruning_and_cache_breakpoint(self) -> None:
        msgs: list[dict] = [{"role": "user", "content": [{"type": "text", "text": "Task"}]}]
        for i in range(6):
            msgs.append(
                {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": f"t{i}"},
                        {"type": "text", "text": f"step {i}"},
                    ],
                }
            )
            msgs.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": f"id{i}",
                            "content": [{"type": "image", "source": {"data": f"img{i}"}}],
                        }
                    ],
                }
            )

        def _count_images() -> int:
            return sum(
                1
                for m in msgs
                if m["role"] == "user"
                for b in m["content"]
                if isinstance(b, dict) and b.get("type") == "tool_result"
                for s in b["content"]
                if isinstance(s, dict) and s.get("type") == "image"
            )

        _prune_old_screenshots(msgs, keep_last=3, prune_above=6)
        self.assertEqual(_count_images(), 6)

        msgs.append({"role": "assistant", "content": [{"type": "thinking", "thinking": "t6"}]})
        msgs.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "id6",
                        "content": [{"type": "image", "source": {"data": "img6"}}],
                    }
                ],
            }
        )
        _prune_old_screenshots(msgs, keep_last=3, prune_above=6)
        self.assertEqual(_count_images(), 3)

        # Assistant thinking blocks after mutated prefix must be stripped
        self.assertFalse(
            any(
                b.get("type") == "thinking"
                for b in msgs[-2]["content"]
                if isinstance(b, dict)
            )
        )

        _mark_rolling_cache_breakpoint(msgs)
        _mark_rolling_cache_breakpoint(msgs)
        cc_blocks = [
            b
            for m in msgs
            if m["role"] == "user"
            for b in m["content"]
            if isinstance(b, dict) and "cache_control" in b
        ]
        self.assertEqual(len(cc_blocks), 1)
        self.assertIn("cache_control", msgs[-1]["content"][-1])

    def test_search_launcher_hotkey_only_matches_spotlight(self) -> None:
        self.assertTrue(_is_search_launcher_hotkey("key", {"text": "cmd+space"}))
        self.assertTrue(_is_search_launcher_hotkey("key", {"text": "option+space"}))
        self.assertFalse(_is_search_launcher_hotkey("key", {"text": "cmd+l"}))
        self.assertFalse(_is_search_launcher_hotkey("key", {"text": "cmd+k"}))


class WebServerAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_token_requires_auth_and_locks_room(self) -> None:
        cfg = load_config(Path("antitype.toml"), dotenv_path=Path(".nonexistent_env"))
        app = create_web_app(cfg, default_room="locked-room-123", auth_token="secret-tok")

        token_route = next(
            r for r in app.router.routes() if r.resource and r.resource.canonical == "/api/token"
        )
        handler = token_route.handler

        env = {
            "LIVEKIT_URL": "wss://example.livekit.cloud",
            "LIVEKIT_API_KEY": "devkey",
            "LIVEKIT_API_SECRET": "secret_key_that_is_long_enough_for_hs256_signing",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            r_unauth = await handler(make_mocked_request("GET", "/api/token?role=stage"))
            self.assertEqual(r_unauth.status, 401)

            r_bad = await handler(make_mocked_request("GET", "/api/token?role=stage&k=wrong"))
            self.assertEqual(r_bad.status, 401)

            r_ok = await handler(
                make_mocked_request(
                    "GET",
                    "/api/token?role=phone&room=attacker-room",
                    headers={"Authorization": "Bearer secret-tok"},
                )
            )
            self.assertEqual(r_ok.status, 200)
            body = json.loads(r_ok.body)
            self.assertEqual(body["room"], "locked-room-123")
            self.assertTrue(body["identity"].startswith("phone-"))
            self.assertIn("token", body)

            r_query_ok = await handler(
                make_mocked_request("GET", "/api/token?role=stage&k=secret-tok")
            )
            self.assertEqual(r_query_ok.status, 200)
            stage_body = json.loads(r_query_ok.body)
            self.assertTrue(stage_body["identity"].startswith("stage-"))

            import base64

            def _jwt_claims(tok: str) -> dict:
                payload = tok.split(".")[1]
                payload += "=" * (-len(payload) % 4)
                return json.loads(base64.urlsafe_b64decode(payload))

            # Plain /stage stays strictly watch-only for OBS
            self.assertFalse(_jwt_claims(stage_body["token"])["video"]["canPublish"])

            # /stage?mic=1 opts into publishing mic audio
            r_stage_mic = await handler(
                make_mocked_request("GET", "/api/token?role=stage&mic=1&k=secret-tok")
            )
            self.assertEqual(r_stage_mic.status, 200)
            stage_mic_body = json.loads(r_stage_mic.body)
            self.assertTrue(_jwt_claims(stage_mic_body["token"])["video"]["canPublish"])


class RemoteControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_remote_pause_resume_halt_and_sender_auth(self) -> None:
        class _FakeDesktop:
            def __init__(self) -> None:
                self.halt_calls = 0

            def halt(self) -> None:
                self.halt_calls += 1

        bus = InMemoryTaskBus(task="Draft note", status="running")
        desktop = _FakeDesktop()
        events: list[dict] = []

        async def _collect() -> None:
            async for ev in bus.events():
                events.append(ev)

        collector = asyncio.create_task(_collect())
        await asyncio.sleep(0.01)

        try:
            # Unauthorized senders & malformed payloads are ignored
            self.assertIsNone(
                handle_remote_control(
                    b'{"action":"halt"}',
                    sender_identity="anam-avatar-agent",
                    bus=bus,
                    desktop=desktop,
                )
            )
            self.assertIsNone(
                handle_remote_control(
                    b'{"action":"halt"}',
                    sender_identity="agent-123",
                    bus=bus,
                    desktop=desktop,
                )
            )
            self.assertIsNone(
                handle_remote_control(
                    b"not-json",
                    sender_identity="phone-abc",
                    bus=bus,
                    desktop=desktop,
                )
            )
            self.assertEqual(desktop.halt_calls, 0)
            self.assertEqual(bus.get_status().status, "running")

            # Pause -> Resume from authenticated phone participant
            self.assertEqual(
                handle_remote_control(
                    b'{"action":"pause"}',
                    sender_identity="phone-abc",
                    bus=bus,
                    desktop=desktop,
                ),
                "paused",
            )
            self.assertEqual(bus.get_status().status, "paused")
            self.assertEqual(
                handle_remote_control(
                    b'{"action":"resume"}',
                    sender_identity="phone-abc",
                    bus=bus,
                    desktop=desktop,
                ),
                "resumed",
            )
            self.assertEqual(bus.get_status().status, "running")

            # Pause is ignored while worker is standing by in "done"
            bus.mark_done("Done: Drafted note.")
            self.assertIsNone(
                handle_remote_control(
                    b'{"action":"pause"}',
                    sender_identity="phone-abc",
                    bus=bus,
                    desktop=desktop,
                )
            )
            self.assertEqual(bus.get_status().status, "done")

            # Halt transitions once; duplicate halt still calls desktop.halt() but emits no 2nd event
            self.assertEqual(
                handle_remote_control(
                    b'{"action":"halt"}',
                    sender_identity="phone-abc",
                    bus=bus,
                    desktop=desktop,
                ),
                "halted",
            )
            self.assertEqual(
                handle_remote_control(
                    b'{"action":"halt"}',
                    sender_identity="phone-abc",
                    bus=bus,
                    desktop=desktop,
                ),
                None,
            )
            self.assertEqual(desktop.halt_calls, 2)
            self.assertEqual(bus.get_status().status, "halted")

            # Cannot resume after halt
            self.assertIsNone(
                handle_remote_control(
                    b'{"action":"resume"}',
                    sender_identity="phone-abc",
                    bus=bus,
                    desktop=desktop,
                )
            )
            await asyncio.sleep(0.03)
            self.assertEqual(
                [e["kind"] for e in events],
                ["task_paused", "task_resumed", "task_done", "task_halted"],
            )
        finally:
            collector.cancel()
            await asyncio.gather(collector, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
