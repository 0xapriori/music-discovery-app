"""FastAPI application: the /v1 API and the built web client (web/dist).

Run: uvicorn server.main:app
"""

from __future__ import annotations

import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api_v1 import router as api_v1_router

DEFAULT_STATIC_DIR = Path(__file__).resolve().parent.parent / "web" / "dist"
# Paths the SPA fallback must never answer (unknown ones 404 instead).
_RESERVED_PREFIXES = ("v1", "api", "openapi.json", "docs", "redoc", "assets")


class _StderrHandler(logging.StreamHandler):
    """Writes to whatever sys.stderr is at emit time."""

    @property  # type: ignore[override]
    def stream(self):
        return sys.stderr

    @stream.setter
    def stream(self, _value) -> None:
        pass


def configure_api_logging() -> None:
    """Print INFO logs from src.* and server.* under uvicorn.

    uvicorn configures only its own loggers, so app INFO lines (slate timings)
    were dropped. This touches only the API process: the Telegram bot never
    imports server.main and keeps its own logging.basicConfig setup.
    Request bodies and tokens are never logged.
    """
    handler = _StderrHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
    for name in ("src", "server"):
        lg = logging.getLogger(name)
        if not any(getattr(h, "_api_handler", False) for h in lg.handlers):
            handler._api_handler = True  # type: ignore[attr-defined]
            lg.addHandler(handler)
        lg.setLevel(logging.INFO)
        lg.propagate = False


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    # Close the shared discovery engine's HTTP clients (no-op if never built).
    from src.discovery.shared import close_shared_engine

    await close_shared_engine()


def _cors_origins() -> list[str]:
    raw = os.environ.get("API_CORS_ORIGINS", "")
    return [o.strip() for o in raw.split(",") if o.strip()]


def create_app(static_dir: Path | None = DEFAULT_STATIC_DIR) -> FastAPI:
    configure_api_logging()
    app = FastAPI(title="Music Discovery API", version="1.0.0", lifespan=lifespan)

    # Same origin by default (no CORS headers at all); API_CORS_ORIGINS
    # (comma-separated) allows other origins, e.g. a dev server.
    origins = _cors_origins()
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Authorization", "Content-Type"],
        )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    app.include_router(api_v1_router)

    if static_dir is not None and Path(static_dir).is_dir():
        _mount_spa(app, Path(static_dir).resolve())
    return app


def _mount_spa(app: FastAPI, root: Path) -> None:
    assets = root / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="static-assets")
    index = root / "index.html"

    # SPA catch-all, registered after every API route.
    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def spa_fallback(path: str):
        first = path.split("/", 1)[0]
        if first in _RESERVED_PREFIXES:
            raise HTTPException(status_code=404, detail="Not Found")
        if path:
            candidate = (root / path).resolve()
            # Never serve anything outside web/dist (.., symlinks, absolute paths)
            if candidate.is_relative_to(root) and candidate.is_file():
                return FileResponse(str(candidate))
            if "." in path.rsplit("/", 1)[-1]:
                raise HTTPException(status_code=404, detail="Not Found")  # missing file, not a route
        if not index.is_file():
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(
            str(index),
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )


app = create_app()
