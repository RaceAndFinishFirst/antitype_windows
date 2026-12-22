"""Lightweight aiohttp server for /stage (OBS), /phone (remote caller over HTTPS), and /api/token."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import secrets
import uuid

from aiohttp import web
from livekit import api as lk_api

from antitype.config import AntitypeConfig, resolve_env

logger = logging.getLogger(__name__)

AUTH_TOKEN_KEY = web.AppKey("auth_token", str)


def _default_web_root() -> Path:
    pkg_dir = Path(__file__).resolve().parent
    for candidate in (pkg_dir / "_web", pkg_dir.parent / "web", Path.cwd() / "web"):
        if (candidate / "stage" / "index.html").is_file():
            return candidate
    return pkg_dir.parent / "web"


def resolve_web_auth_token(token: str | None = None) -> str:
    val = (token if token is not None else os.environ.get("ANTITYPE_WEB_TOKEN", "")).strip()
    return val or secrets.token_urlsafe(24)


def _extract_request_token(request: web.Request) -> str:
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.query.get("k", "").strip()


def create_web_app(
    cfg: AntitypeConfig,
    *,
    web_root: Path | None = None,
    default_room: str | None = None,
    auth_token: str | None = None,
) -> web.Application:
    root = web_root or _default_web_root()
    stage_html = root / "stage" / "index.html"
    phone_html = root / "phone" / "index.html"
    resolved_default_room = (
        default_room or os.environ.get("ANTITYPE_ROOM") or cfg.livekit.room_name
    )
    resolved_token = resolve_web_auth_token(auth_token)

    app = web.Application()
    app[AUTH_TOKEN_KEY] = resolved_token

    async def handle_index(request: web.Request) -> web.StreamResponse:
        target = f"/stage?{request.query_string}" if request.query_string else "/stage"
        raise web.HTTPFound(target)

    async def handle_stage(_request: web.Request) -> web.StreamResponse:
        if not stage_html.is_file():
            raise web.HTTPNotFound(text="web/stage/index.html not found")
        return web.FileResponse(stage_html)

    async def handle_phone(_request: web.Request) -> web.StreamResponse:
        if not phone_html.is_file():
            raise web.HTTPNotFound(text="web/phone/index.html not found")
        return web.FileResponse(phone_html)

    async def handle_token(request: web.Request) -> web.Response:
        provided = _extract_request_token(request)
        if not (provided and secrets.compare_digest(provided, resolved_token)):
            return web.json_response(
                {"error": "unauthorized"},
                status=401,
                headers={"Cache-Control": "no-store"},
            )

        role = request.query.get("role", "stage").strip().lower()
        stage_mic = request.query.get("mic", "").strip() == "1"
        room = resolved_default_room

        url = resolve_env(cfg.livekit.url_env)
        api_key = resolve_env(cfg.livekit.api_key_env)
        api_secret = resolve_env(cfg.livekit.api_secret_env)

        suffix = uuid.uuid4().hex[:6]
        if role == "phone":
            identity = f"phone-{suffix}"
            name = "Remote Caller"
            grants = lk_api.VideoGrants(
                room_join=True,
                room=room,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        else:
            identity = f"stage-{suffix}"
            name = "Stage (Mic)" if stage_mic else "OBS Stage"
            grants = lk_api.VideoGrants(
                room_join=True,
                room=room,
                can_publish=stage_mic,
                can_subscribe=True,
                can_publish_data=stage_mic,
            )

        jwt_token = (
            lk_api.AccessToken(api_key, api_secret)
            .with_identity(identity)
            .with_name(name)
            .with_grants(grants)
            .with_room_config(
                lk_api.RoomConfiguration(agents=[lk_api.RoomAgentDispatch()])
            )
            .to_jwt()
        )

        return web.json_response(
            {
                "url": url,
                "token": jwt_token,
                "room": room,
                "identity": identity,
                "ui": {
                    "hologram_ambient_interval_sec": cfg.ui.hologram_ambient_interval_sec,
                    "body_masked_scan": cfg.ui.body_masked_scan,
                    "show_hud": cfg.ui.show_hud,
                    "allow_interruptions": cfg.avatar.allow_interruptions,
                },
            },
            headers={"Cache-Control": "no-store"},
        )

    app.router.add_get("/", handle_index)
    app.router.add_get("/stage", handle_stage)
    app.router.add_get("/stage/", handle_stage)
    app.router.add_get("/phone", handle_phone)
    app.router.add_get("/phone/", handle_phone)
    app.router.add_get("/api/token", handle_token)
    return app


async def start_web_server(
    cfg: AntitypeConfig,
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    web_root: Path | None = None,
    default_room: str | None = None,
    auth_token: str | None = None,
) -> tuple[web.AppRunner, int]:
    app = create_web_app(
        cfg,
        web_root=web_root,
        default_room=default_room,
        auth_token=auth_token,
    )
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    sockets = site._server.sockets if site._server else []
    actual_port = sockets[0].getsockname()[1] if sockets else port
    logger.info("Antitype web server listening on http://%s:%d", host, actual_port)
    return runner, actual_port
