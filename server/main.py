"""FastAPI application — thin gateway wrapping DiscoverySession."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .routes import router
from .websocket import handle_websocket

app = FastAPI(title="Music Discovery Agent", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# REST routes
app.include_router(router)


# WebSocket endpoint
@app.websocket("/ws/chat")
async def websocket_endpoint(ws: WebSocket):
    await handle_websocket(ws)


# --- Static file serving for production (built React frontend) ---
_STATIC_DIR = Path(__file__).resolve().parent.parent / "web" / "dist"

if _STATIC_DIR.exists():
    # Serve /assets/* directly
    _assets_dir = _STATIC_DIR / "assets"
    if _assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="static-assets")

    # SPA catch-all — must be registered last
    @app.get("/{path:path}")
    async def spa_fallback(path: str):
        # Try to serve the exact file first (e.g. favicon.ico)
        file_path = _STATIC_DIR / path
        if file_path.is_file() and ".." not in path:
            return FileResponse(str(file_path))
        # Otherwise serve index.html for SPA routing
        return FileResponse(str(_STATIC_DIR / "index.html"))
