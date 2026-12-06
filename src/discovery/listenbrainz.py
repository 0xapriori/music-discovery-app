"""ListenBrainz similar-artists client — a second opinion on similarity.

ListenBrainz derives similarity from real listening sessions. It is used here
as a cross-check: a candidate that both Deezer and ListenBrainz return for the
same seed artist is a stronger pick.

Two calls per seed artist:
1. MusicBrainz search, to turn the artist name into an MBID (max 1 request/sec)
2. ListenBrainz Labs similar-artists, keyed by that MBID

The Labs endpoint is experimental and may change or disappear; every failure
here degrades to "no results" so discovery carries on without it.
"""

from __future__ import annotations

import asyncio
import logging
import time

import httpx
from thefuzz import fuzz

logger = logging.getLogger(__name__)

_MB_SEARCH = "https://musicbrainz.org/ws/2/artist"
_LB_SIMILAR = "https://labs.api.listenbrainz.org/similar-artists/json"
_ALGORITHM = (
    "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"
)


class ListenBrainzClient:
    def __init__(self) -> None:
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0),
            headers={"User-Agent": "MusicDiscoveryBot/0.2 (telegram music discovery bot)"},
            follow_redirects=True,
        )
        self._mb_lock = asyncio.Lock()
        self._mb_last = 0.0

    async def close(self) -> None:
        await self._client.aclose()

    async def _find_mbid(self, name: str) -> str | None:
        async with self._mb_lock:  # MusicBrainz allows one request per second
            for attempt in range(2):
                wait = 1.1 - (time.monotonic() - self._mb_last)
                if wait > 0:
                    await asyncio.sleep(wait)
                self._mb_last = time.monotonic()
                resp = await self._client.get(
                    _MB_SEARCH, params={"query": f'artist:"{name}"', "fmt": "json", "limit": 3}
                )
                if resp.status_code != 503 or attempt == 1:  # 503 = rate limited
                    break
                await asyncio.sleep(1.5)
        resp.raise_for_status()
        target = name.lower().strip()
        for artist in resp.json().get("artists", []):
            if fuzz.ratio(target, artist.get("name", "").lower().strip()) >= 90:
                return artist.get("id")
        return None

    async def similar_artists(self, name: str, limit: int = 25) -> list[tuple[str, int]]:
        """Return up to `limit` (artist_name, score) pairs similar to `name`."""
        try:
            mbid = await self._find_mbid(name)
            if not mbid:
                logger.info("ListenBrainz: no MusicBrainz match for %r", name)
                return []
            resp = await self._client.get(
                _LB_SIMILAR, params={"artist_mbids": mbid, "algorithm": _ALGORITHM}
            )
            resp.raise_for_status()
            rows = resp.json()
        except Exception as e:
            logger.warning("ListenBrainz similar-artists failed for %r: %s", name, e)
            return []

        out: list[tuple[str, int]] = []
        for row in rows if isinstance(rows, list) else []:
            artist = row.get("name")
            if artist:
                out.append((artist, int(row.get("score") or 0)))
        out.sort(key=lambda r: r[1], reverse=True)
        return out[:limit]
