"""WebSocket handler wrapping DiscoverySession (Anthropic SDK / BYOK)."""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path

from fastapi import WebSocket, WebSocketDisconnect

from src.agents.orchestrator import DiscoverySession
from src.config import PROFILES_DIR, RECOMMENDATIONS_DIR
from src.storage.file_storage import FileStorage

from .protocol import (
    ErrorFrame,
    ProfileUpdate,
    RecommendationsFrame,
    ResponseComplete,
    SessionStarted,
    StatusUpdate,
    TextChunk,
)

logger = logging.getLogger(__name__)

# Slash command → system message mappings (mirrors src/app.py)
COMMAND_MESSAGES = {
    "new": (
        "[SYSTEM] The user wants a fresh discovery round. Load their profile "
        "with load_user_profile to preserve known_artists, then start Phase 1 "
        "to explore a new direction."
    ),
    "profile": (
        "[SYSTEM] Load the user's profile with load_user_profile and display "
        "a readable summary of their taste dimensions, known artists, and "
        "anti-preferences."
    ),
    "save": (
        "[SYSTEM] Save the user's current profile using save_user_profile. "
        "Confirm that it has been saved."
    ),
    "help": (
        "Available commands:\n"
        "  /new — Start a fresh discovery round\n"
        "  /profile — View your taste profile\n"
        "  /add <artists> — Add artists to your profile\n"
        "  /save — Save your profile\n"
        "  /help — Show this help"
    ),
}

# Map tool names to discovery phase steps for the frontend progress indicator
_TOOL_TO_STEP = {
    "delegate_to_subagent": {
        "web-discovery-agent": ("discovery", "web-discovery"),
        "artist-analyst-agent": ("discovery", "analyzing"),
        "recommendation-synthesizer": ("discovery", "writing"),
    },
}


def _file_mtime(path: Path) -> float | None:
    """Return mtime of a file, or None if it doesn't exist."""
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return None


async def _send_frame(ws: WebSocket, frame) -> bool:
    """Send a Pydantic model as JSON over the WebSocket. Returns False if client disconnected."""
    try:
        await ws.send_text(frame.model_dump_json())
        return True
    except (RuntimeError, WebSocketDisconnect):
        # Client already disconnected
        return False


async def _check_file_changes(
    ws: WebSocket,
    user_id: str,
    profile_mtime_before: float | None,
    recs_mtime_before: float | None,
) -> None:
    """After a response completes, check if profile or recommendations files changed."""
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in user_id)

    # Check profile
    profile_path = PROFILES_DIR / f"{safe_id}.json"
    profile_mtime_after = _file_mtime(profile_path)
    if profile_mtime_after is not None and profile_mtime_after != profile_mtime_before:
        try:
            storage = FileStorage()
            profile = await storage.load_profile(user_id)
            if profile:
                await _send_frame(ws, ProfileUpdate(profile=profile.model_dump()))
        except Exception:
            logger.exception("Failed to send profile update")

    # Check recommendations
    recs_path = RECOMMENDATIONS_DIR / f"{safe_id}.json"
    recs_mtime_after = _file_mtime(recs_path)
    if recs_mtime_after is not None and recs_mtime_after != recs_mtime_before:
        try:
            data = json.loads(recs_path.read_text())
            await _send_frame(ws, RecommendationsFrame(data=data))
        except Exception:
            logger.exception("Failed to send recommendations update")


async def handle_websocket(ws: WebSocket) -> None:
    """Main WebSocket handler — one connection = one DiscoverySession.

    No user API key needed — server uses its own LLM key.
    Optionally pass ?resume=userid in the query string.
    """
    await ws.accept()

    resume_user = ws.query_params.get("resume")
    user_id = resume_user or "default"

    session = DiscoverySession(user_id=user_id)
    session_id = str(uuid.uuid4())

    try:
        await session.start()
    except Exception as exc:
        logger.exception("Failed to start DiscoverySession")
        await _send_frame(ws, ErrorFrame(message=str(exc), recoverable=False))
        await ws.close(code=1011, reason="Session start failed")
        return

    await _send_frame(
        ws, SessionStarted(session_id=session_id, resumed_user=resume_user)
    )

    # --- Step 3: Send initial agent greeting ---
    if resume_user:
        system_msg = (
            f"[SYSTEM] Resuming session for user '{resume_user}'. "
            "Load their profile with load_user_profile and greet them. "
            "Summarize their taste profile briefly and ask what they'd like to do: "
            "get new recommendations, refine their profile, or explore a new direction."
        )
    else:
        system_msg = (
            "[SYSTEM] Greet the user warmly. You are a music discovery agent. "
            "Tell them you'd love to learn about their taste in music so you can "
            "find new artists for them. Ask what artists they've been really into "
            "lately and what draws them to those artists."
        )
    await _stream_response(ws, session, system_msg, user_id)

    # --- Step 4: Message loop ---
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await _send_frame(
                    ws, ErrorFrame(message="Invalid JSON", recoverable=True)
                )
                continue

            msg_type = msg.get("type")

            if msg_type == "user_message":
                text = msg.get("text", "").strip()
                if not text:
                    continue
                await _stream_response(ws, session, text, user_id)

            elif msg_type == "command":
                command = msg.get("command", "")
                args = msg.get("args", "")

                if command == "new":
                    await session.reset()
                    system_msg = COMMAND_MESSAGES["new"]
                    await _stream_response(ws, session, system_msg, user_id)
                elif command == "add":
                    if not args:
                        await _send_frame(
                            ws,
                            ErrorFrame(
                                message="Please specify artists to add.",
                                recoverable=True,
                            ),
                        )
                        continue
                    system_msg = (
                        f"[SYSTEM] The user wants to add these artists to their profile: {args}. "
                        "Call update_taste_profile with add_artists for each artist name. "
                        "Confirm what was added."
                    )
                    await _stream_response(ws, session, system_msg, user_id)
                elif command == "help":
                    await _send_frame(ws, TextChunk(text=COMMAND_MESSAGES["help"]))
                    await _send_frame(ws, ResponseComplete())
                elif command in COMMAND_MESSAGES:
                    await _stream_response(
                        ws, session, COMMAND_MESSAGES[command], user_id
                    )
                else:
                    await _send_frame(
                        ws,
                        ErrorFrame(
                            message=f"Unknown command: {command}",
                            recoverable=True,
                        ),
                    )
            else:
                await _send_frame(
                    ws,
                    ErrorFrame(
                        message=f"Unknown message type: {msg_type}",
                        recoverable=True,
                    ),
                )

    except WebSocketDisconnect:
        logger.info("Client disconnected (session %s)", session_id)
    except Exception:
        logger.exception("WebSocket error (session %s)", session_id)
    finally:
        await session.close()


async def _stream_response(
    ws: WebSocket,
    session: DiscoverySession,
    message: str,
    user_id: str,
) -> None:
    """Send a message to the session and stream events back over WebSocket."""
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in user_id)
    profile_mtime = _file_mtime(PROFILES_DIR / f"{safe_id}.json")
    recs_mtime = _file_mtime(RECOMMENDATIONS_DIR / f"{safe_id}.json")

    try:
        async for event in session.send_message(message):
            if event.type == "text_delta":
                if not await _send_frame(ws, TextChunk(text=event.text)):
                    return  # client disconnected
            elif event.type == "tool_start":
                # Send status update for discovery
                if event.tool_name == "discover_artists":
                    await _send_frame(
                        ws,
                        StatusUpdate(
                            phase="discovery",
                            step="web-discovery",
                            message="Searching Bandcamp & Discogs...",
                        ),
                    )
            elif event.type == "turn_complete":
                await _send_frame(ws, ResponseComplete())
    except Exception as exc:
        logger.exception("Error streaming response")
        await _send_frame(ws, ErrorFrame(message=str(exc), recoverable=True))
        return

    # Check for file changes (profile saved, recommendations generated)
    await _check_file_changes(ws, user_id, profile_mtime, recs_mtime)
