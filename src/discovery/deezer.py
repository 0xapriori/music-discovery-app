"""Deezer public API client — similar artists and popularity (fan counts).

Uses only the documented public endpoints at api.deezer.com, which need no key:
- /search/artist        find an artist by name
- /artist/{id}/related  artists similar to a given artist, each with nb_fan
- /artist/{id}/albums   an artist's releases, each with a fan count

The fan count is what lets the engine sort candidates into popularity tiers.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

import httpx
from thefuzz import fuzz

logger = logging.getLogger(__name__)

_BASE = "https://api.deezer.com"
_QUOTA_ERROR_CODE = 4  # Deezer returns HTTP 200 with this code when rate limited


@dataclass
class DeezerArtist:
    deezer_id: int
    name: str
    fans: int


class DeezerClient:
    """Async Deezer client with gentle throttling."""

    def __init__(self, requests_per_second: float = 8.0) -> None:
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0),
            headers={"User-Agent": "MusicDiscoveryBot/0.2"},
        )
        self._min_interval = 1.0 / requests_per_second
        self._lock = asyncio.Lock()
        self._last_request = 0.0

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None) -> dict:
        for attempt in range(2):
            async with self._lock:
                wait = self._min_interval - (time.monotonic() - self._last_request)
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last_request = time.monotonic()
            resp = await self._client.get(f"{_BASE}{path}", params=params)
            resp.raise_for_status()
            data = resp.json()
            err = data.get("error") if isinstance(data, dict) else None
            if err:
                if err.get("code") == _QUOTA_ERROR_CODE and attempt == 0:
                    await asyncio.sleep(1.5)
                    continue
                raise RuntimeError(f"Deezer error: {err}")
            return data
        return {}

    async def find_artist(self, name: str) -> DeezerArtist | None:
        """Find an artist by name. Returns None unless the name really matches.

        Deezer search always returns *something*, so an obscure artist can come
        back as an unrelated one. Require a close name match.
        """
        try:
            data = await self._get("/search/artist", {"q": name, "limit": 5})
        except Exception as e:
            logger.warning("Deezer search failed for %r: %s", name, e)
            return None

        target = name.lower().strip()
        best: DeezerArtist | None = None
        for item in data.get("data", []):
            if fuzz.ratio(target, item.get("name", "").lower().strip()) < 90:
                continue
            cand = DeezerArtist(item["id"], item["name"], int(item.get("nb_fan") or 0))
            if best is None or cand.fans > best.fans:
                best = cand
        return best

    async def related(self, deezer_id: int) -> list[DeezerArtist]:
        """Artists Deezer lists as related to the given artist."""
        try:
            data = await self._get(f"/artist/{deezer_id}/related", {"limit": 40})
        except Exception as e:
            logger.warning("Deezer related failed for id=%s: %s", deezer_id, e)
            return []
        return [
            DeezerArtist(a["id"], a["name"], int(a.get("nb_fan") or 0))
            for a in data.get("data", [])
            if a.get("name")
        ]

    async def top_albums(self, deezer_id: int, limit: int = 2) -> list[str]:
        """The artist's most-followed albums, as 'Title (Year)' strings."""
        try:
            data = await self._get(f"/artist/{deezer_id}/albums", {"limit": 50})
        except Exception as e:
            logger.warning("Deezer albums failed for id=%s: %s", deezer_id, e)
            return []
        albums = [a for a in data.get("data", []) if a.get("record_type") == "album"]
        albums.sort(key=lambda a: a.get("fans") or 0, reverse=True)
        out: list[str] = []
        seen: set[str] = set()
        for a in albums:
            title = a.get("title", "").strip()
            if not title or title.lower() in seen:
                continue
            seen.add(title.lower())
            year = (a.get("release_date") or "")[:4]
            out.append(f"{title} ({year})" if year else title)
            if len(out) >= limit:
                break
        return out
