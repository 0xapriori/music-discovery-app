"""Scaruffi.com — artist rating index and album scores.

Scaruffi has 8000+ artist pages with per-album ratings. We build an index
from his master list, then use it to validate and score discovery candidates.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass

import httpx
from thefuzz import fuzz

from .cache import MISS, POSITIVE_TTL, TTLCache

logger = logging.getLogger(__name__)

_BASE = "https://scaruffi.com"
_GROUPS_URL = f"{_BASE}/music/groups.html"


@dataclass
class ScaruffiRating:
    artist: str
    album: str
    rating: float  # out of 10
    url: str = ""


class ScaruffiClient:
    """Scaruffi artist index + album rating lookups."""

    def __init__(self, requests_per_second: float = 2.0) -> None:
        self._client = httpx.AsyncClient(
            timeout=15, follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        self._min_interval = 1.0 / requests_per_second
        self._lock = asyncio.Lock()
        self._last_request: float = 0.0
        # Artist name (lowercase) -> page URL
        self._index: dict[str, str] = {}
        self._index_loaded = False
        # Many concurrent discoveries share one client: load the index once.
        self._index_lock = asyncio.Lock()
        # Parsed ratings per artist page URL (network failures are not cached).
        self._page_cache = TTLCache(max_entries=2_000)

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> ScaruffiClient:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def _throttle(self) -> None:
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_request
            if elapsed < self._min_interval:
                await asyncio.sleep(self._min_interval - elapsed)
            self._last_request = time.monotonic()

    async def _get(self, url: str) -> httpx.Response:
        await self._throttle()
        resp = await self._client.get(url)
        resp.raise_for_status()
        return resp

    async def load_index(self) -> None:
        """Load the master artist index from groups.html. ~8000 artists, one HTTP call."""
        if self._index_loaded:
            return
        async with self._index_lock:
            if self._index_loaded:  # another task loaded it while we waited
                return
            await self._load_index_unlocked()

    async def _load_index_unlocked(self) -> None:
        try:
            resp = await self._get(_GROUPS_URL)
            entries = re.findall(
                r'<A HREF=["\']?\.\./vol(\d)/([^"\'>]+\.html)["\']?\s*>([^<]+)</A>',
                resp.text,
            )
            for vol, slug, name in entries:
                name = name.strip()
                if name and len(name) > 1:
                    self._index[name.lower()] = f"{_BASE}/vol{vol}/{slug}"
            self._index_loaded = True
            logger.info("Scaruffi index loaded: %d artists", len(self._index))
        except Exception:
            logger.exception("Failed to load Scaruffi index")

    def has_artist(self, artist_name: str) -> bool:
        """Check if an artist is in Scaruffi's index (exact match)."""
        return artist_name.lower() in self._index

    def find_artist(self, artist_name: str, threshold: int = 85) -> str | None:
        """Find an artist in the index with fuzzy matching. Returns the page URL or None."""
        key = artist_name.lower()
        # Exact match first
        if key in self._index:
            return self._index[key]
        # Fuzzy match
        for indexed_name, url in self._index.items():
            if fuzz.ratio(key, indexed_name) >= threshold:
                return url
        return None

    async def get_artist_ratings(self, artist_name: str) -> list[ScaruffiRating]:
        """Look up an artist and get their album ratings."""
        await self.load_index()

        url = self.find_artist(artist_name)
        if not url:
            return []

        try:
            resp = await self._get(url)
        except Exception:
            return []

        return self._parse_ratings(resp.text, artist_name, url)

    @staticmethod
    def _parse_ratings(html: str, artist_name: str, url: str) -> list[ScaruffiRating]:
        """Extract album ratings from an artist page."""
        ratings = []

        # Pattern: <b>Album Name</b> (Year)</A>, X.X/10
        for match in re.finditer(
            r'<b>([^<]+)</b>\s*\([^)]*\d{4}[^)]*\)\s*(?:</A>)?\s*,?\s*(\d+(?:\.\d+)?)/10',
            html,
        ):
            album = match.group(1).strip()
            score = float(match.group(2))
            if album and score > 0:
                ratings.append(ScaruffiRating(
                    artist=artist_name, album=album, rating=score, url=url,
                ))

        # Fallback: split on X.X/10 and find bold text after
        if not ratings:
            blocks = re.split(r'(\d+(?:\.\d+)?)/10', html)
            for i in range(1, len(blocks), 2):
                score = float(blocks[i])
                after = blocks[i + 1] if i + 1 < len(blocks) else ""
                bold = re.search(r'<b>([^<]+)</b>', after[:500])
                if bold and score > 0:
                    album = bold.group(1).strip()
                    if album and len(album) > 1:
                        ratings.append(ScaruffiRating(
                            artist=artist_name, album=album, rating=score, url=url,
                        ))

        return ratings

    async def score_candidates(
        self, artist_names: list[str], max_lookups: int = 10
    ) -> dict[str, list[ScaruffiRating]]:
        """Check a list of candidate artists against Scaruffi's index.

        Returns a dict of artist_name -> ratings for artists found in Scaruffi.
        Only fetches detail pages for up to max_lookups artists to stay fast.
        """
        await self.load_index()

        found: dict[str, list[ScaruffiRating]] = {}
        lookups_done = 0

        for name in artist_names:
            url = self.find_artist(name)
            if not url:
                continue

            if lookups_done >= max_lookups:
                # Still note they're in the index even without fetching ratings
                found[name] = []
                continue

            # Cache hits count against max_lookups too, so repeated searches
            # rank the same way (and a repeat search fetches nothing new).
            cached = self._page_cache.get(url)
            if cached is not MISS:
                found[name] = [
                    ScaruffiRating(artist=name, album=r.album, rating=r.rating, url=url)
                    for r in cached
                ]
                lookups_done += 1
                continue

            try:
                resp = await self._get(url)
                ratings = self._parse_ratings(resp.text, name, url)
                self._page_cache.set(url, ratings, ttl=POSITIVE_TTL)
                found[name] = ratings
                lookups_done += 1
            except Exception:
                found[name] = []

        logger.info(
            "Scaruffi scoring: %d/%d candidates found in index, %d pages fetched",
            len(found), len(artist_names), lookups_done,
        )
        return found
