"""Listening / buying links and album artwork lookup for an artist or album.

One place builds these URLs so the Telegram bot and the HTTP API agree.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

import httpx

from src.discovery.cache import MISS, NEGATIVE_TTL, POSITIVE_TTL, TTLCache

logger = logging.getLogger(__name__)

_ITUNES_CACHE = TTLCache(max_entries=5_000)


def music_search_urls(
    artist_name: str,
    album_name: str | None = None,
    bandcamp_url: str | None = None,
    apple_music_url: str | None = None,
) -> dict[str, str]:
    """Return {"bandcamp", "apple_music", "spotify"} URLs.

    Album-specific search when an album name is given, artist search otherwise.
    A known direct Bandcamp / Apple Music URL replaces the search URL.
    """
    search_term = f"{artist_name} {album_name}" if album_name else artist_name
    q = quote(search_term)
    return {
        "bandcamp": bandcamp_url or f"https://bandcamp.com/search?q={q}&item_type=a",
        "apple_music": apple_music_url or f"https://music.apple.com/search?term={q}",
        "spotify": f"https://open.spotify.com/search/{q}",
    }


async def itunes_album_lookup(
    artist_name: str, album_name: str | None = None
) -> dict[str, str | None] | None:
    """Look up an album (or top album for an artist) via the public iTunes Search API.

    Returns {"url": str | None, "artwork": str | None} with 600x600 artwork, or None.
    Matches the Telegram bot's artwork/Apple Music lookup with an in-memory TTL cache.
    """
    artist_clean = (artist_name or "").strip()
    album_clean = (album_name or "").strip()
    if not artist_clean:
        return None

    cache_key = f"{artist_clean.lower()}||{album_clean.lower()}"
    cached = _ITUNES_CACHE.get(cache_key)
    if cached is not MISS:
        return cached

    artist_lower = artist_clean.lower()
    album_lower = album_clean.lower()

    async def _query(term: str, *, require_album: bool) -> dict[str, str | None] | None:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(
                "https://itunes.apple.com/search",
                params={"term": term, "entity": "album", "limit": 5},
            )
            resp.raise_for_status()
            data = resp.json()
        for r in data.get("results", []):
            result_artist = (r.get("artistName") or "").lower()
            result_album = (r.get("collectionName") or "").lower()
            if not (artist_lower in result_artist or result_artist in artist_lower):
                continue
            if require_album and album_lower:
                if not (album_lower in result_album or result_album in album_lower):
                    continue
            artwork = (r.get("artworkUrl100") or "").replace("100x100", "600x600") or None
            url = r.get("collectionViewUrl") or None
            if artwork or url:
                return {"url": url, "artwork": artwork}
        return None

    result: dict[str, str | None] | None = None
    try:
        if album_clean:
            result = await _query(f"{artist_clean} {album_clean}", require_album=True)
        if result is None:
            result = await _query(artist_clean, require_album=False)
    except Exception as e:
        logger.debug("iTunes lookup failed for %s / %s: %r", artist_clean, album_clean, e)
        return None

    _ITUNES_CACHE.set(cache_key, result, ttl=POSITIVE_TTL if result else NEGATIVE_TTL)
    return result
