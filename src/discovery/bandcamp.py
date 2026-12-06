"""Async Bandcamp client for music discovery.

Scrapes Bandcamp's internal discover API and HTML pages to find
artists, albums, and tags. Uses httpx for async HTTP and selectolax
for HTML parsing.

Endpoints used:
- POST /api/discover/1/discover_web  — tag-based album discovery
- GET  /search?q=...&item_type=b     — artist/band search (HTML)
- GET  <artist>.bandcamp.com          — artist page (HTML)
- GET  <artist>.bandcamp.com/music    — discography page (HTML)
- GET  <album-url>                    — album page for tags (HTML)
"""

from __future__ import annotations

import asyncio
import html as html_mod
import json
import logging
import re
import time
from typing import Any

import httpx
from selectolax.parser import HTMLParser

from .models import BandcampArtist, BandcampRelease

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_BASE = "https://bandcamp.com"
_DISCOVER_URL = f"{_BASE}/api/discover/1/discover_web"
_SEARCH_URL = f"{_BASE}/search"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, */*",
    "Accept-Language": "en-US,en;q=0.9",
}


class BandcampBlocked(RuntimeError):
    """Bandcamp answered with its bot-check page instead of content."""


# Shared across all client instances: once Bandcamp serves the bot-check page,
# stop calling it for a while instead of failing (slowly) on every request.
_blocked_until: float = 0.0
_BLOCK_COOLDOWN_SECONDS = 3600.0


def bandcamp_available() -> bool:
    return time.monotonic() >= _blocked_until


def _check_not_challenge(resp: httpx.Response) -> None:
    global _blocked_until
    if "text/html" in resp.headers.get("content-type", "") and "Client Challenge" in resp.text[:4000]:
        if bandcamp_available():
            logger.warning(
                "Bandcamp returned its bot-check page; skipping Bandcamp for %d minutes",
                int(_BLOCK_COOLDOWN_SECONDS // 60),
            )
        _blocked_until = time.monotonic() + _BLOCK_COOLDOWN_SECONDS
        raise BandcampBlocked("Bandcamp bot-check page")


class BandcampClient:
    """Async Bandcamp scraper with rate limiting."""

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def __init__(self, requests_per_second: float = 1.0) -> None:
        self._client = httpx.AsyncClient(
            headers=_HEADERS,
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
        )
        self._min_interval = 1.0 / requests_per_second
        self._lock = asyncio.Lock()
        self._last_request: float = 0.0

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()

    # Context-manager support
    async def __aenter__(self) -> BandcampClient:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    # ------------------------------------------------------------------
    # Rate limiter
    # ------------------------------------------------------------------

    async def _throttle(self) -> None:
        """Enforce minimum interval between requests."""
        if not bandcamp_available():
            raise BandcampBlocked("Bandcamp bot-check cooldown")
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_request
            if elapsed < self._min_interval:
                await asyncio.sleep(self._min_interval - elapsed)
            self._last_request = time.monotonic()

    # ------------------------------------------------------------------
    # Low-level helpers
    # ------------------------------------------------------------------

    async def _get(self, url: str) -> httpx.Response:
        await self._throttle()
        logger.debug("GET %s", url)
        resp = await self._client.get(url)
        resp.raise_for_status()
        _check_not_challenge(resp)
        return resp

    async def _post_json(self, url: str, payload: dict) -> dict:
        await self._throttle()
        logger.debug("POST %s  body=%s", url, json.dumps(payload)[:200])
        resp = await self._client.post(url, json=payload)
        resp.raise_for_status()
        _check_not_challenge(resp)
        return resp.json()

    # ------------------------------------------------------------------
    # Public: tag-based discovery
    # ------------------------------------------------------------------

    async def search_tags(
        self,
        tags: list[str],
        sort: str = "pop",
        page: int = 0,
    ) -> list[BandcampRelease]:
        """Search Bandcamp by tags using the discover API.

        Parameters
        ----------
        tags:
            Tag names to search for (e.g. ``["experimental", "ambient"]``).
        sort:
            Sort order. Common values: ``"pop"`` (popular), ``"new"``
            (newest), ``"rec"`` (recommended).  The API calls this ``slice``.
        page:
            Pagination — ``0`` for the first page.  Subsequent pages use a
            cursor internally, but for simplicity this method accepts a page
            number and converts it to a cursor-based request.
        """
        # Normalise tag names (lowercase, strip whitespace)
        tag_norm = [t.strip().lower().replace(" ", "-") for t in tags if t.strip()]
        if not tag_norm:
            return []

        # Map friendly sort names to the API's ``slice`` values
        slice_map = {
            "pop": "top",
            "popular": "top",
            "top": "top",
            "new": "new",
            "newest": "new",
            "rec": "rec",
            "recommended": "rec",
        }
        slice_val = slice_map.get(sort, sort)

        payload: dict[str, Any] = {
            "tag_norm_names": tag_norm,
            "category_id": 0,        # 0 = any format
            "cursor": "*",            # first page
            "geoname_id": 0,          # any location
            "include_result_types": ["a"],   # albums only
            "size": 60,
            "slice": slice_val,
            "time_facet_id": None,    # any time
        }

        # Simple page support: fetch page 0 first, then follow cursors.
        # For page > 0, we chain requests (the API is cursor-based).
        try:
            data = await self._post_json(_DISCOVER_URL, payload)
            current_page = 0
            while current_page < page and data.get("cursor"):
                payload["cursor"] = data["cursor"]
                data = await self._post_json(_DISCOVER_URL, payload)
                current_page += 1
        except BandcampBlocked:
            return []
        except Exception:
            logger.exception("search_tags failed for tags=%s", tags)
            return []

        return self._parse_discover_results(data)

    @staticmethod
    def _parse_discover_results(data: dict) -> list[BandcampRelease]:
        releases: list[BandcampRelease] = []
        for item in data.get("results", []):
            if item.get("result_type") != "a":
                continue

            artist_name = item.get("album_artist") or item.get("band_name", "")
            album_name = item.get("title", "")
            item_url = item.get("item_url", "")
            band_url = item.get("band_url", "")

            # Strip tracking params appended by discover
            item_url = _strip_tracking(item_url)
            band_url = _strip_tracking(band_url)

            # Build art URL from image id
            art_url = ""
            primary = item.get("primary_image") or {}
            img_id = primary.get("image_id")
            if img_id:
                art_url = f"https://f4.bcbits.com/img/a{img_id}_10.jpg"

            releases.append(
                BandcampRelease(
                    artist_name=artist_name,
                    album_name=album_name,
                    url=item_url,
                    tags=[],  # discover API doesn't return per-album tags
                    art_url=art_url,
                    artist_url=band_url,
                )
            )
        return releases

    # ------------------------------------------------------------------
    # Public: free-text search
    # ------------------------------------------------------------------

    async def search(self, query: str) -> list[BandcampArtist]:
        """Search Bandcamp for artists/bands matching *query*.

        Scrapes the ``/search`` HTML page filtered to bands/artists.
        """
        if not query.strip():
            return []

        url = f"{_SEARCH_URL}?q={_quote(query)}&item_type=b"
        try:
            resp = await self._get(url)
        except BandcampBlocked:
            return []
        except Exception:
            logger.exception("search failed for query=%r", query)
            return []

        return self._parse_search_html(resp.text)

    @staticmethod
    def _parse_search_html(html: str) -> list[BandcampArtist]:
        tree = HTMLParser(html)
        artists: list[BandcampArtist] = []

        for li in tree.css("li.searchresult"):
            result_info = li.css_first(".result-info")
            if result_info is None:
                continue

            # Only care about artists (not labels, albums, etc.)
            item_type_el = result_info.css_first(".itemtype")
            if item_type_el is None:
                continue
            item_type = item_type_el.text(strip=True).lower()
            if item_type not in ("artist", "band"):
                continue

            # Name
            heading = result_info.css_first(".heading a")
            name = heading.text(strip=True) if heading else ""
            if not name:
                continue

            # URL
            url_el = result_info.css_first(".itemurl a")
            artist_url = url_el.text(strip=True) if url_el else ""
            # Ensure https
            if artist_url and not artist_url.startswith("http"):
                artist_url = "https://" + artist_url

            # Location
            subhead = result_info.css_first(".subhead")
            location = subhead.text(strip=True) if subhead else ""

            # Tags
            tags_el = result_info.css_first(".tags")
            tags: list[str] = []
            if tags_el:
                raw = tags_el.text(strip=True)
                # Format is "tags: Hip Hop, Experimental, industrial"
                if ":" in raw:
                    raw = raw.split(":", 1)[1]
                tags = [t.strip() for t in raw.split(",") if t.strip()]

            artists.append(
                BandcampArtist(
                    name=name,
                    url=artist_url,
                    location=location,
                    tags=tags,
                )
            )
        return artists

    # ------------------------------------------------------------------
    # Public: artist page parsing
    # ------------------------------------------------------------------

    async def get_artist_page(self, artist_url: str) -> BandcampArtist | None:
        """Fetch and parse an artist's Bandcamp page.

        Retrieves the artist's name, location, bio, discography (from
        the ``/music`` sub-page), and aggregated tags.
        """
        artist_url = artist_url.rstrip("/")
        try:
            resp = await self._get(artist_url)
        except BandcampBlocked:
            return None
        except Exception:
            logger.exception("get_artist_page failed for %s", artist_url)
            return None

        main_html = resp.text
        tree = HTMLParser(main_html)

        # --- Name ---
        name_el = tree.css_first("#band-name-location .title")
        name = name_el.text(strip=True) if name_el else ""
        if not name:
            # Fallback: meta og:site_name
            meta = tree.css_first('meta[property="og:site_name"]')
            name = meta.attributes.get("content", "") if meta else ""

        # --- Location ---
        loc_el = tree.css_first("#band-name-location .location")
        location = loc_el.text(strip=True) if loc_el else ""

        # --- Bio ---
        bio = ""
        bio_el = tree.css_first("#bio-text")
        if bio_el:
            bio = bio_el.text(strip=True)
            # Clean up the "...more" suffix
            bio = re.sub(r"\s*\.{3}\s*more\s*$", "", bio)

        # --- Discography ---
        albums = await self._fetch_discography(artist_url, main_html)

        # Fill in artist_name on albums that don't have it
        for album in albums:
            if not album.artist_name and name:
                album.artist_name = name

        # --- Aggregate tags from first few albums ---
        all_tags: list[str] = []
        albums_to_tag = albums[:5]  # Limit requests
        for album in albums_to_tag:
            if not album.tags and album.url:
                try:
                    album.tags = await self._fetch_album_tags(album.url)
                except Exception:
                    logger.debug("Could not fetch tags for %s", album.url)
            all_tags.extend(album.tags)

        # Deduplicate while preserving order
        seen: set[str] = set()
        unique_tags: list[str] = []
        for t in all_tags:
            tl = t.lower()
            if tl not in seen:
                seen.add(tl)
                unique_tags.append(t)

        return BandcampArtist(
            name=name,
            url=artist_url,
            location=location,
            bio=bio,
            albums=albums,
            tags=unique_tags,
        )

    async def _fetch_discography(
        self, artist_url: str, main_html: str
    ) -> list[BandcampRelease]:
        """Parse the discography from the /music page (or main page)."""
        # Try the /music subpage first
        music_url = artist_url.rstrip("/") + "/music"
        try:
            resp = await self._get(music_url)
            html = resp.text
        except Exception:
            logger.debug("No /music page for %s, using main page", artist_url)
            html = main_html

        # If /music redirected to a single album, parse that instead
        if "music-grid-item" not in html:
            # Might be on the main page
            if "music-grid-item" in main_html:
                html = main_html
            else:
                # Single-album artist — try to get from data-tralbum on the page
                return self._parse_single_album(html, artist_url)

        return self._parse_music_grid(html, artist_url)

    @staticmethod
    def _parse_music_grid(
        html: str, artist_url: str
    ) -> list[BandcampRelease]:
        tree = HTMLParser(html)
        albums: list[BandcampRelease] = []

        for li in tree.css("li.music-grid-item"):
            link = li.css_first("a")
            if link is None:
                continue

            href = link.attributes.get("href", "")
            if not href:
                continue

            # Build full URL
            if href.startswith("/"):
                url = artist_url.rstrip("/") + href
            elif href.startswith("http"):
                url = href
            else:
                url = artist_url.rstrip("/") + "/" + href

            title_el = li.css_first("p.title")
            title = ""
            if title_el:
                # The <p class="title"> may contain an <span class="artist-override">
                # child. We want only the direct text, not the artist name.
                override = title_el.css_first(".artist-override")
                if override:
                    override.decompose()
                title = title_el.text(strip=True) if title_el else ""

            # Art
            img = li.css_first("img")
            art_url = img.attributes.get("src", "") if img else ""

            # Determine if album or track from data-item-id
            item_id = li.attributes.get("data-item-id", "")
            # We collect both albums and tracks for completeness
            albums.append(
                BandcampRelease(
                    artist_name="",  # filled in by caller
                    album_name=title,
                    url=url,
                    tags=[],
                    art_url=art_url,
                    artist_url=artist_url,
                )
            )

        return albums

    @staticmethod
    def _parse_single_album(
        html: str, artist_url: str
    ) -> list[BandcampRelease]:
        """Extract album info from a page with data-tralbum (single-album artist)."""
        match = re.search(r'data-tralbum="([^"]+)"', html)
        if not match:
            return []

        try:
            decoded = html_mod.unescape(match.group(1))
            data = json.loads(decoded)
        except (json.JSONDecodeError, ValueError):
            return []

        current = data.get("current", {})
        title = current.get("title", "")
        album_url = data.get("url", "")
        artist = data.get("artist") or current.get("artist", "")

        art_url = ""
        art_id = data.get("art_id")
        if art_id:
            art_url = f"https://f4.bcbits.com/img/a{art_id}_10.jpg"

        if not title:
            return []

        return [
            BandcampRelease(
                artist_name=artist,
                album_name=title,
                url=album_url,
                tags=[],
                art_url=art_url,
                artist_url=artist_url,
            )
        ]

    async def _fetch_album_tags(self, album_url: str) -> list[str]:
        """Fetch an album page and extract its tags."""
        resp = await self._get(album_url)
        tree = HTMLParser(resp.text)
        tags: list[str] = []
        for a in tree.css("a.tag"):
            tag = a.text(strip=True)
            if tag:
                tags.append(tag)
        return tags

    # ------------------------------------------------------------------
    # Public: find artist URL
    # ------------------------------------------------------------------

    async def find_artist_url(self, artist_name: str) -> str | None:
        """Search Bandcamp and return the first matching artist URL."""
        results = await self.search(artist_name)
        if not results:
            return None
        # Return the best match (first result)
        return results[0].url or None

    # ------------------------------------------------------------------
    # Public: enrich releases with tags
    # ------------------------------------------------------------------

    async def enrich_release_tags(
        self, releases: list[BandcampRelease], max_fetch: int = 10
    ) -> None:
        """Fetch tags for releases that don't have them yet (in-place)."""
        count = 0
        for release in releases:
            if release.tags or not release.url:
                continue
            if count >= max_fetch:
                break
            try:
                release.tags = await self._fetch_album_tags(release.url)
                count += 1
            except Exception:
                logger.debug("Could not fetch tags for %s", release.url)


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def _strip_tracking(url: str) -> str:
    """Remove ``?from=...`` tracking params appended by Bandcamp."""
    if "?" in url:
        return url.split("?")[0]
    return url


def _quote(text: str) -> str:
    """Minimal URL-encoding for search queries."""
    # httpx handles most encoding, but we need spaces as +
    return text.replace(" ", "+")
