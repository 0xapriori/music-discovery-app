"""Pydantic models for WebSocket message types."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel


# --- Server → Client ---


class SessionStarted(BaseModel):
    type: Literal["session_started"] = "session_started"
    session_id: str
    resumed_user: str | None = None


class TextChunk(BaseModel):
    type: Literal["text_chunk"] = "text_chunk"
    text: str


class ResponseComplete(BaseModel):
    type: Literal["response_complete"] = "response_complete"


class StatusUpdate(BaseModel):
    type: Literal["status"] = "status"
    phase: str
    step: str
    message: str


class RecommendationsFrame(BaseModel):
    type: Literal["recommendations"] = "recommendations"
    data: dict[str, Any]


class ProfileUpdate(BaseModel):
    type: Literal["profile_update"] = "profile_update"
    profile: dict[str, Any]


class ErrorFrame(BaseModel):
    type: Literal["error"] = "error"
    message: str
    recoverable: bool = True


# --- Client → Server ---


class UserMessage(BaseModel):
    type: Literal["user_message"] = "user_message"
    text: str


class CommandMessage(BaseModel):
    type: Literal["command"] = "command"
    command: Literal["new", "save", "profile", "add", "help"]
    args: str = ""


# Union type for server frames
ServerFrame = (
    SessionStarted
    | TextChunk
    | ResponseComplete
    | StatusUpdate
    | RecommendationsFrame
    | ProfileUpdate
    | ErrorFrame
)
