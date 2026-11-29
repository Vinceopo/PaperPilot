"""Outer Vercel entry — loads PaperPilot FastAPI from PaperPilot-main/api."""
from __future__ import annotations

import sys
from pathlib import Path

_INNER_API = Path(__file__).resolve().parent.parent / "PaperPilot-main" / "api"
if str(_INNER_API) not in sys.path:
    sys.path.insert(0, str(_INNER_API))

from app.main import app as _core_app  # noqa: E402
from starlette.responses import FileResponse, PlainTextResponse
from starlette.staticfiles import StaticFiles

_STATIC_DIR = Path(__file__).resolve().parent.parent / "public"


class _StripApiPrefix:
    """Map Vercel rewrite destinations back to FastAPI routes.

    Current Vercel FastAPI builds pass the rewritten destination path, so
    /api/health is rewritten to /api/index/health and stripped here to /health.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            path = scope.get("path") or ""
            if path == "/api/index" or path.startswith("/api/index/"):
                new_path = path[len("/api/index") :] or "/"
            elif path == "/api" or path.startswith("/api/"):
                new_path = path[4:] or "/"
            else:
                new_path = path
            if new_path != path:
                scope = dict(scope)
                scope["path"] = new_path
                scope["raw_path"] = new_path.encode("utf-8")
        await self.app(scope, receive, send)


class _SpaGateway:
    """Serve the Vite SPA from /public and forward /api to FastAPI."""

    def __init__(self, api_app, static_dir: Path):
        self.api_app = api_app
        self.static_dir = static_dir
        assets = static_dir / "assets"
        self.assets = StaticFiles(directory=str(assets)) if assets.is_dir() else None

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.api_app(scope, receive, send)
            return

        path = scope.get("path") or "/"
        if path == "/api" or path.startswith("/api/"):
            await self.api_app(scope, receive, send)
            return

        if path.startswith("/assets/") and self.assets is not None:
            asset_scope = dict(scope)
            asset_scope["path"] = path[len("/assets") :] or "/"
            asset_scope["root_path"] = ""
            await self.assets(asset_scope, receive, send)
            return

        index = self.static_dir / "index.html"
        if index.is_file():
            # Exact static file when present (favicon, etc.), else SPA shell.
            candidate = self.static_dir / path.lstrip("/")
            if path not in {"", "/"} and candidate.is_file() and candidate.resolve().is_relative_to(self.static_dir.resolve()):
                await FileResponse(str(candidate))(scope, receive, send)
                return
            await FileResponse(str(index))(scope, receive, send)
            return

        await PlainTextResponse("Web UI bundle missing from deployment.", status_code=503)(
            scope, receive, send
        )


app = _SpaGateway(_StripApiPrefix(_core_app), _STATIC_DIR)
