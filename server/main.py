"""FastAPI application — thin gateway wrapping DiscoverySession."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .routes import router
from .websocket import handle_websocket

app = FastAPI(title="Music Discovery Agent", version="0.1.0")

# CORS — allow Vite dev server and any localhost origin
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# REST routes
app.include_router(router)


# WebSocket endpoint
@app.websocket("/ws/chat")
async def websocket_endpoint(ws):
    await handle_websocket(ws)
