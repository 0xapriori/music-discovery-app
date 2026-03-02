"""REST endpoints for profiles, recommendations, and health."""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException

from src.config import PROFILES_DIR, RECOMMENDATIONS_DIR
from src.storage.file_storage import FileStorage

router = APIRouter(prefix="/api")


@router.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@router.get("/profiles")
async def list_profiles() -> dict:
    storage = FileStorage()
    profiles = await storage.list_profiles()
    return {"profiles": profiles}


@router.get("/profiles/{user_id}")
async def get_profile(user_id: str) -> dict:
    storage = FileStorage()
    profile = await storage.load_profile(user_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    return profile.model_dump()


@router.get("/recommendations/{user_id}")
async def get_recommendations(user_id: str) -> dict:
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in user_id)
    json_path = RECOMMENDATIONS_DIR / f"{safe_id}.json"
    if not json_path.exists():
        raise HTTPException(status_code=404, detail="Recommendations not found")
    data = json.loads(json_path.read_text())
    return data
