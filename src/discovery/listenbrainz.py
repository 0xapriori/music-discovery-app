"""ListenBrainz + MusicBrainz client — similarity, popularity and albums.

All open data, no auth needed (one optional token, below):
- MusicBrainz artist search: name -> MBID (max ~1 request/second per IP; it
  sometimes answers 503 "busy", which is retried)
- ListenBrainz Labs similar-artists: artists similar to an MBID, from real
  listening sessions; each row carries the similar artist's MBID
- ListenBrainz popularity/artist (POST, batched): listener counts per MBID
- Albums: MusicBrainz release-group browse (throttled, oldest first), or, when
  LISTENBRAINZ_TOKEN is set, ListenBrainz top-release-groups-for-artist
  (popularity ranked, no MusicBrainz throttle; it answers 401 to datacenter
  IPs without a token)

One instance is meant to be shared process-wide (see shared.py), so the
MusicBrainz throttle holds globally. Results are cached in memory (24 h;
"not found" for 1 h). Network errors and rate limiting are never cached.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass

import httpx
from thefuzz import fuzz

from .albums import Album, albums_from_release_groups, albums_from_top_release_groups
from .cache import MISS, NEGATIVE_TTL, POSITIVE_TTL, TTLCache

logger = logging.getLogger(__name__)

_MB_BASE = "https://musicbrainz.org/ws/2"
_LB_SIMILAR = "https://labs.api.listenbrainz.org/similar-artists/json"
_LB_POPULARITY = "https://api.listenbrainz.org/1/popularity/artist"
_LB_TOP_RELEASE_GROUPS = "https://api.listenbrainz.org/1/popularity/top-release-groups-for-artist/{mbid}"
_ALGORITHM = (
    "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"
)

# The popularity endpoint rejects more than 1000 MBIDs per call (checked
# 2026-12-06); stay well under it.
POPULARITY_BATCH_SIZE = 500

_MB_MIN_INTERVAL = 1.1  # seconds between MusicBrainz requests, process-wide
_MB_ATTEMPTS = 3


@dataclass
class SimilarArtist:
    name: str
    mbid: str | None
    score: int


class ListenBrainzClient:
    def __init__(
        self,
        cache: TTLCache | None = None,
        token: str | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0),
            headers={"User-Agent": "MusicDiscoveryBot/0.3 (telegram music discovery bot)"},
            follow_redirects=True,
        )
        self._mb_lock = asyncio.Lock()
        self._mb_last = 0.0
        self.cache = cache if cache is not None else TTLCache()
        self.token = token if token is not None else (os.environ.get("LISTENBRAINZ_TOKEN") or None)

    async def close(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------
    # MusicBrainz (throttled, process-wide)
    # ------------------------------------------------------------------

    async def _mb_get(self, path: str, params: dict) -> dict:
        """GET a MusicBrainz endpoint, one request per ~1.1 s for the whole
        process, retrying 503 "busy". Raises on failure."""
        resp: httpx.Response | None = None
        async with self._mb_lock:
            for attempt in range(_MB_ATTEMPTS):
                wait = _MB_MIN_INTERVAL - (time.monotonic() - self._mb_last)
                if wait > 0:
                    await asyncio.sleep(wait)
                self._mb_last = time.monotonic()
                resp = await self._client.get(f"{_MB_BASE}{path}", params=params)
                if resp.status_code != 503:
                    break
                if attempt < _MB_ATTEMPTS - 1:
                    await asyncio.sleep(1.5 * (attempt + 1))
        assert resp is not None
        resp.raise_for_status()
        return resp.json()

    async def find_mbid(self, name: str) -> str | None:
        """MusicBrainz id for an artist name, or None. Raises on network errors."""
        key = ("mbid", name.lower().strip())
        hit = self.cache.get(key)
        if hit is not MISS:
            return hit
        data = await self._mb_get(
            "/artist", {"query": f'artist:"{name}"', "fmt": "json", "limit": 3}
        )
        target = name.lower().strip()
        mbid: str | None = None
        for artist in data.get("artists", []):
            if fuzz.ratio(target, artist.get("name", "").lower().strip()) >= 90:
                mbid = artist.get("id")
                break
        self.cache.set(key, mbid, ttl=POSITIVE_TTL if mbid else NEGATIVE_TTL)
        return mbid

    _find_mbid = find_mbid  # old name

    async def find_mbid_safe(self, name: str) -> str | None:
        """find_mbid that logs and returns None on failure (not cached)."""
        try:
            return await self.find_mbid(name)
        except Exception as e:
            logger.warning("MusicBrainz lookup failed for %r: %s", name, e)
            return None

    # ------------------------------------------------------------------
    # Similar artists (ListenBrainz Labs)
    # ------------------------------------------------------------------

    async def similar_artists(self, name: str, limit: int = 60) -> list[SimilarArtist]:
        """Up to `limit` artists similar to `name`, strongest first."""
        key = ("similar", name.lower().strip())
        hit = self.cache.get(key)
        if hit is not MISS:
            return list(hit[:limit])
        try:
            mbid = await self.find_mbid(name)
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

        if not isinstance(rows, list):  # error payload from the Labs API: don't cache
            logger.warning("ListenBrainz similar-artists: unexpected payload for %r", name)
            return []
        out = [
            SimilarArtist(
                name=row["name"],
                mbid=row.get("artist_mbid") or None,
                score=int(row.get("score") or 0),
            )
            for row in rows
            if isinstance(row, dict) and row.get("name")
        ]
        out.sort(key=lambda r: r.score, reverse=True)
        # Cache the full list so a later call with a bigger limit still works.
        self.cache.set(key, out, ttl=POSITIVE_TTL if out else NEGATIVE_TTL)
        return out[:limit]

    # ------------------------------------------------------------------
    # Popularity (listener counts), batched
    # ------------------------------------------------------------------

    async def _post_popularity(self, mbids: list[str]) -> list[dict]:
        resp = await self._client.post(_LB_POPULARITY, json={"artist_mbids": mbids})
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            raise RuntimeError(f"unexpected popularity payload: {str(data)[:200]}")
        return data

    async def popularity(self, mbids: list[str]) -> dict[str, int | None]:
        """Listener counts (ListenBrainz total_user_count) per MBID.

        Cached per MBID. Uncached MBIDs go out in batches of
        POPULARITY_BATCH_SIZE. An MBID ListenBrainz has no data for maps to
        None (cached 1 h); a failed batch is left out of the result (not cached).
        """
        result: dict[str, int | None] = {}
        todo: list[str] = []
        for mbid in dict.fromkeys(m for m in mbids if m):  # dedupe, keep order
            hit = self.cache.get(("pop", mbid))
            if hit is MISS:
                todo.append(mbid)
            else:
                result[mbid] = hit

        chunks = [todo[i : i + POPULARITY_BATCH_SIZE] for i in range(0, len(todo), POPULARITY_BATCH_SIZE)]
        replies = await asyncio.gather(
            *[self._post_popularity(c) for c in chunks], return_exceptions=True
        )
        for chunk, reply in zip(chunks, replies):
            if isinstance(reply, BaseException):
                logger.warning("ListenBrainz popularity failed for %d MBIDs: %r", len(chunk), reply)
                continue
            answered = set()
            for row in reply:
                mbid = row.get("artist_mbid") if isinstance(row, dict) else None
                if not mbid:
                    continue
                users = row.get("total_user_count")
                users = int(users) if users is not None else None
                result[mbid] = users
                answered.add(mbid)
                self.cache.set(("pop", mbid), users, ttl=POSITIVE_TTL if users is not None else NEGATIVE_TTL)
            for mbid in chunk:  # left out of the reply: treat as "no data"
                if mbid not in answered:
                    result[mbid] = None
                    self.cache.set(("pop", mbid), None, ttl=NEGATIVE_TTL)
        return result

    # ------------------------------------------------------------------
    # Albums
    # ------------------------------------------------------------------

    async def top_albums(self, mbid: str, limit: int = 10) -> list[Album]:
        """Up to `limit` clean studio albums for an artist MBID.

        With LISTENBRAINZ_TOKEN: popularity ranked (ListenBrainz). Without:
        oldest first (MusicBrainz release-group browse, throttled). Returns []
        on failure (not cached).
        """
        key = ("albums", mbid, bool(self.token))
        hit = self.cache.get(key)
        if hit is MISS:
            hit = None
            if self.token:
                # This endpoint sometimes answers with a browser-check page
                # instead of data (seen 2026-12-06, even with a valid token).
                # That is not worked around: fall back to MusicBrainz.
                try:
                    hit = await self._albums_from_listenbrainz(mbid)
                except Exception as e:
                    logger.info("ListenBrainz albums unavailable for %s (%s); using MusicBrainz", mbid, type(e).__name__)
            if hit is None:
                try:
                    hit = await self._albums_from_musicbrainz(mbid)
                except Exception as e:
                    logger.warning("Album lookup failed for %s: %s", mbid, e)
                    return []
            self.cache.set(key, hit, ttl=POSITIVE_TTL if hit else NEGATIVE_TTL)
        return list(hit[:limit])

    async def _albums_from_musicbrainz(self, mbid: str) -> list[Album]:
        data = await self._mb_get(
            "/release-group",
            {"artist": mbid, "type": "album", "fmt": "json", "limit": 100},
        )
        return albums_from_release_groups(data, limit=20)

    async def _albums_from_listenbrainz(self, mbid: str) -> list[Album]:
        resp = await self._client.get(
            _LB_TOP_RELEASE_GROUPS.format(mbid=mbid),
            headers={"Authorization": f"Token {self.token}"},
        )
        resp.raise_for_status()
        if "json" not in resp.headers.get("content-type", ""):
            raise RuntimeError("non-JSON reply (browser check)")
        rows = resp.json()
        if not isinstance(rows, list):
            raise RuntimeError(f"unexpected top-release-groups payload: {str(rows)[:200]}")
        return albums_from_top_release_groups(rows, limit=20, artist_mbid=mbid)
