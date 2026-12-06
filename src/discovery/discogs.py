"""Async Discogs API client for music discovery.

Wraps the synchronous python3-discogs-client SDK with asyncio.to_thread() (via
_discogs_call, under one process-wide rate limiter) to provide non-blocking
access to Discogs search, artist, and label data.
"""

from __future__ import annotations

import asyncio
import re
import json
import logging
import os
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from discogs_client import Client as DiscogsSDK

from .models import DiscogsArtist

logger = logging.getLogger(__name__)

# Major labels — low curation signal, huge catalogs.
# Not banned, but deprioritized and style-filtered during label traversal.
_MAJOR_LABELS = {
    "rca", "jive", "atlantic", "columbia", "def jam", "interscope",
    "capitol", "warner", "universal", "sony", "emi", "island",
    "republic", "epic", "geffen", "virgin", "polydor", "mercury",
    "motown", "arista", "elektra", "asylum", "a&m", "mca",
    "parlophone", "decca", "sub pop", "xl recordings", "rhino",
    "warner bros.", "warner bros. records",
}


class SlidingWindowLimiter:
    """Allow at most `max_calls` acquisitions in any `period`-second window.

    Waiters queue on one lock, so they are released in arrival order.
    """

    def __init__(
        self,
        max_calls: int,
        period: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_calls = max_calls
        self.period = period
        self._clock = clock
        self._calls: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = self._clock()
                while self._calls and now - self._calls[0] >= self.period:
                    self._calls.popleft()
                if len(self._calls) < self.max_calls:
                    self._calls.append(now)
                    return
                await asyncio.sleep(self.period - (now - self._calls[0]) + 0.01)


# One limiter for the whole process: Discogs allows 60 authenticated requests
# per minute per token, and every user shares the token. Stay under 55.
DISCOGS_LIMITER = SlidingWindowLimiter(max_calls=55, period=60.0)


async def _discogs_call(fn: Callable[[], Any]) -> Any:
    """Run one blocking SDK call in a worker thread, under the global limiter.

    Every SDK touch goes through here. Some (lazy attribute reads) may not hit
    the network; counting them anyway keeps the limiter conservative.
    """
    await DISCOGS_LIMITER.acquire()
    return await asyncio.to_thread(fn)


class DiscogsClient:
    """Async wrapper around the Discogs API for music discovery."""

    USER_AGENT = "MusicDiscoveryAgent/0.1"

    def __init__(self, user_token: str | None = None):
        token = user_token or os.environ.get("DISCOGS_TOKEN")
        if token:
            self._sdk = DiscogsSDK(self.USER_AGENT, user_token=token)
            logger.info("DiscogsClient initialized with auth token (60 req/min)")
        else:
            self._sdk = DiscogsSDK(self.USER_AGENT)
            logger.info("DiscogsClient initialized without auth (25 req/min)")

    # ------------------------------------------------------------------
    # Public async methods
    # ------------------------------------------------------------------

    async def search_by_style(
        self,
        styles: list[str],
        genre: str | None = None,
        per_page: int = 20,
    ) -> list[DiscogsArtist]:
        """Search Discogs for releases matching the given styles, extract unique artists.

        Args:
            styles: One or more Discogs style strings (e.g. ["Boom Bap", "Jazzy Hip-Hop"]).
            genre: Optional genre filter (e.g. "Hip Hop").
            per_page: Max releases to fetch per style query.

        Returns:
            De-duplicated list of DiscogsArtist extracted from matching releases.
        """
        seen_names: set[str] = set()
        artists: list[DiscogsArtist] = []

        for style in styles:
            try:
                kwargs: dict = {"type": "release", "style": style, "per_page": per_page}
                if genre:
                    kwargs["genre"] = genre

                results = await _discogs_call(lambda kw=kwargs: self._sdk.search("", **kw))
                page = await _discogs_call(lambda r=results: list(r.page(1)))

                for release in page:
                    release_genres = release.data.get("genre", [])
                    release_styles = release.data.get("style", [])
                    release_labels = release.data.get("label", [])
                    if isinstance(release_labels, str):
                        release_labels = [release_labels]

                    # Search results carry the title as "Artist - Title". Read the
                    # artist from there instead of fetching every release (one
                    # extra API call each), which blew the discovery time budget.
                    title = release.data.get("title", "")
                    if " - " not in title:
                        continue
                    raw_artist = title.split(" - ", 1)[0]
                    # Drop Discogs disambiguation suffixes: "Nothing (12)", "Ride*"
                    name = re.sub(r"\s*\(\d+\)$", "", raw_artist).rstrip("*").strip()
                    key = name.lower()
                    if not name or key in ("various", "various artists", "unknown artist"):
                        continue
                    if key in seen_names:
                        continue
                    seen_names.add(key)
                    artists.append(
                        DiscogsArtist(
                            name=name,
                            discogs_id=0,  # not available from search results
                            genres=release_genres,
                            styles=list(set(release_styles)),
                            labels=release_labels,
                        )
                    )
            except Exception:
                logger.exception("Error searching Discogs for style=%s genre=%s", style, genre)

        logger.info(
            "search_by_style styles=%s genre=%s -> %d unique artists",
            styles,
            genre,
            len(artists),
        )
        return artists

    async def get_artist(self, artist_id: int) -> DiscogsArtist | None:
        """Get detailed artist info by Discogs ID.

        Returns None if the artist cannot be found or the request fails.
        """
        try:
            art = await _discogs_call(lambda: self._sdk.artist(artist_id))
            name = await _discogs_call(lambda: art.name)
            profile = await _discogs_call(lambda: art.profile or "")

            # Grab genres/styles/labels from the artist's first page of releases
            genres: set[str] = set()
            styles: set[str] = set()
            labels: set[str] = set()

            try:
                releases = await _discogs_call(lambda: list(art.releases.page(1))[:10])
                for rel in releases:
                    data = rel.data
                    # Artist releases list items have 'label' as a string
                    label = data.get("label")
                    if label:
                        labels.add(label)
                    # Full release objects have genre/style but artist release
                    # list items may not; fetch the release if needed
                    if data.get("type") == "release":
                        try:
                            full = await _discogs_call(
                                lambda rid=data["id"]: self._sdk.release(rid)
                            )
                            full_genres = await _discogs_call(lambda f=full: f.genres or [])
                            full_styles = await _discogs_call(lambda f=full: f.styles or [])
                            genres.update(full_genres)
                            styles.update(full_styles)
                        except Exception:
                            pass
            except Exception:
                logger.debug("Could not fetch releases for artist %d", artist_id)

            return DiscogsArtist(
                name=name,
                discogs_id=artist_id,
                genres=sorted(genres),
                styles=sorted(styles),
                labels=sorted(labels),
                profile=profile,
            )
        except Exception:
            logger.exception("Error fetching artist %d", artist_id)
            return None

    async def get_discography(self, artist_name: str) -> dict | None:
        """Get an artist's master releases from Discogs.

        Returns deduplicated master entries (one per album/single/EP) with
        title, year, and label. No per-release detail fetches — fast.
        Classification is done externally via iTunes trackCount.

        Returns None if the artist cannot be found.
        """
        try:
            results = await _discogs_call(
                lambda: self._sdk.search(artist_name, type="artist", per_page=5)
            )
            page = await _discogs_call(lambda: list(results.page(1)))
            if not page:
                return None

            artist = page[0]
            art_obj = await _discogs_call(lambda: self._sdk.artist(artist.id))
            name = await _discogs_call(lambda: art_obj.name)
            profile = await _discogs_call(lambda: art_obj.profile or "")

            masters: list[dict] = []
            seen_titles: set[str] = set()

            # Also collect release-level format hints for fallback classification
            release_formats: dict[str, str] = {}  # title_lower -> format string

            total_pages = await _discogs_call(lambda: art_obj.releases.pages)

            for page_num in range(1, min(total_pages + 1, 4)):
                try:
                    rel_page = await _discogs_call(
                        lambda p=page_num: list(art_obj.releases.page(p))
                    )
                except Exception:
                    break

                for r in rel_page:
                    data = r.data
                    if data.get("role") != "Main":
                        continue

                    title = data.get("title", "").strip()
                    title_key = title.lower()

                    # Collect format hints from release entries
                    if data.get("type") == "release":
                        fmt = data.get("format") or ""
                        if fmt and title_key not in release_formats:
                            release_formats[title_key] = fmt.lower()

                    # Only keep master entries (deduplicated canonical releases)
                    if data.get("type") != "master":
                        continue

                    if title_key in seen_titles:
                        continue
                    seen_titles.add(title_key)

                    masters.append({
                        "title": title,
                        "year": data.get("year", 0),
                        "label": data.get("label", ""),
                    })

            # Attach format hints from release entries
            for m in masters:
                fmt = release_formats.get(m["title"].lower(), "")
                if fmt:
                    m["format_hint"] = fmt

            masters.sort(key=lambda r: r["year"] or 9999)

            logger.info("get_discography %r -> %d masters", artist_name, len(masters))

            return {
                "artist_name": name,
                "discogs_id": artist.id,
                "bio": profile[:500] if profile else "",
                "releases": masters,
            }
        except Exception:
            logger.exception("Error fetching discography for %r", artist_name)
            return None

    async def get_artist_labels(self, artist_name: str) -> list[dict]:
        """Find which labels an artist has released on.

        Searches for the artist by name, then scans their releases to collect
        label names and IDs.

        Returns:
            List of dicts with keys ``name`` and ``id`` for each label found.
        """
        try:
            results = await _discogs_call(
                lambda: self._sdk.search(artist_name, type="artist", per_page=5)
            )
            page = await _discogs_call(lambda: list(results.page(1)))
            if not page:
                logger.info("get_artist_labels: no artist found for %r", artist_name)
                return []

            artist = page[0]
            artist_obj = await _discogs_call(lambda: self._sdk.artist(artist.id))
            releases = await _discogs_call(lambda: list(artist_obj.releases.page(1)))

            label_names: dict[str, int | None] = {}
            for rel in releases:
                label = rel.data.get("label")
                if label and label not in label_names:
                    # Try to resolve the label ID via search
                    label_names[label] = None

            # Resolve label IDs
            label_list: list[dict] = []
            for lname in label_names:
                try:
                    lresults = await _discogs_call(
                        lambda ln=lname: self._sdk.search(ln, type="label", per_page=1)
                    )
                    lpage = await _discogs_call(lambda lr=lresults: list(lr.page(1)))
                    if lpage:
                        label_list.append({"name": lpage[0].name, "id": lpage[0].id})
                    else:
                        label_list.append({"name": lname, "id": None})
                except Exception:
                    label_list.append({"name": lname, "id": None})

            logger.info(
                "get_artist_labels %r -> %d labels", artist_name, len(label_list)
            )
            return label_list
        except Exception:
            logger.exception("Error in get_artist_labels for %r", artist_name)
            return []

    async def get_label_roster(
        self, label_id: int, limit: int = 20
    ) -> list[DiscogsArtist]:
        """Get artists who have released on a given label.

        Args:
            label_id: Discogs label ID.
            limit: Max number of unique artists to return.

        Returns:
            De-duplicated list of DiscogsArtist from the label's catalog.
        """
        try:
            label = await _discogs_call(lambda: self._sdk.label(label_id))
            label_name = await _discogs_call(lambda: label.name)
            releases = await _discogs_call(lambda: label.releases)

            seen_artists: dict[str, DiscogsArtist] = {}
            page_num = 1

            while len(seen_artists) < limit:
                try:
                    page = await _discogs_call(
                        lambda p=page_num: list(releases.page(p))
                    )
                except Exception:
                    break  # no more pages

                if not page:
                    break

                for rel in page:
                    artist_name = rel.data.get("artist", "")
                    if not artist_name or artist_name in seen_artists:
                        continue
                    # Attempt to get artist ID from a search
                    seen_artists[artist_name] = DiscogsArtist(
                        name=artist_name,
                        discogs_id=0,  # not available from label release list
                        labels=[label_name],
                    )
                    if len(seen_artists) >= limit:
                        break

                page_num += 1
                # Safety: don't paginate forever
                if page_num > 5:
                    break

            roster = list(seen_artists.values())
            logger.info(
                "get_label_roster label_id=%d (%s) -> %d artists",
                label_id,
                label_name,
                len(roster),
            )
            return roster
        except Exception:
            logger.exception("Error fetching label roster for label_id=%d", label_id)
            return []

    async def find_related_via_labels(
        self, artist_name: str, max_labels: int = 3, seed_styles: list[str] | None = None,
    ) -> list[DiscogsArtist]:
        """Find artists on the same labels as the given artist.

        This is the key discovery mechanism: label curation is strong signal
        for underground music. A small label that released one artist you like
        is likely to have a roster full of related artists.

        Major labels are not banned — they're deprioritized. Indie/small labels
        get traversed first. Major label rosters are style-filtered to avoid
        noise from their huge catalogs.

        Args:
            artist_name: Name of the seed artist.
            max_labels: Cap on how many labels to traverse (to manage API calls).
            seed_styles: Styles from the seed artist's releases — used to filter
                major label results. If None, all roster artists are kept.

        Returns:
            De-duplicated list of related DiscogsArtist from shared labels.
        """
        logger.info("find_related_via_labels: starting from %r", artist_name)

        labels = await self.get_artist_labels(artist_name)
        if not labels:
            logger.info("find_related_via_labels: no labels found for %r", artist_name)
            return []

        # Split into indie vs major — traverse indie first
        labels_with_id = [lb for lb in labels if lb.get("id") is not None]
        indie_labels = [lb for lb in labels_with_id if lb["name"].lower() not in _MAJOR_LABELS]
        major_labels = [lb for lb in labels_with_id if lb["name"].lower() in _MAJOR_LABELS]

        # Prioritize indie labels, fill remaining slots with majors
        ordered = indie_labels[:max_labels]
        remaining_slots = max_labels - len(ordered)
        if remaining_slots > 0:
            ordered.extend(major_labels[:remaining_slots])

        logger.info(
            "find_related_via_labels: traversing %d labels for %r: %s (indie: %d, major: %d)",
            len(ordered),
            artist_name,
            [lb["name"] for lb in ordered],
            len([lb for lb in ordered if lb["name"].lower() not in _MAJOR_LABELS]),
            len([lb for lb in ordered if lb["name"].lower() in _MAJOR_LABELS]),
        )

        # Normalize seed styles for filtering major label results
        seed_styles_lower = {s.lower() for s in (seed_styles or [])}

        seen_names: set[str] = set()
        seen_names.add(artist_name.lower())
        related: list[DiscogsArtist] = []

        for label_info in ordered:
            is_major = label_info["name"].lower() in _MAJOR_LABELS

            # Check cache first
            cached = self._load_roster_cache(label_info["id"])
            if cached is not None:
                roster = cached
                logger.info("Label roster cache hit: %s (%d artists)", label_info["name"], len(roster))
            else:
                roster = await self.get_label_roster(label_info["id"])
                self._save_roster_cache(label_info["id"], label_info["name"], roster)

            for art in roster:
                if art.name.lower() in seen_names:
                    continue

                # For major labels, only keep artists with overlapping styles
                if is_major and seed_styles_lower and art.styles:
                    art_styles = {s.lower() for s in art.styles}
                    if not art_styles & seed_styles_lower:
                        continue

                seen_names.add(art.name.lower())
                related.append(art)

        logger.info(
            "find_related_via_labels %r -> %d related artists",
            artist_name,
            len(related),
        )
        return related

    # ------------------------------------------------------------------
    # Roster cache — label rosters don't change often, cache for 7 days
    # ------------------------------------------------------------------

    @staticmethod
    def _cache_path(label_id: int) -> Path:
        from src.config import CACHE_DIR
        return CACHE_DIR / f"discogs_label_{label_id}.json"

    @staticmethod
    def _load_roster_cache(label_id: int) -> list[DiscogsArtist] | None:
        """Load a cached label roster if it exists and isn't expired (7 day TTL)."""
        path = DiscogsClient._cache_path(label_id)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text())
            cached_at = data.get("cached_at", 0)
            if time.time() - cached_at > 7 * 86400:
                return None  # expired
            return [
                DiscogsArtist(
                    name=a["name"],
                    discogs_id=a.get("discogs_id", 0),
                    genres=a.get("genres", []),
                    styles=a.get("styles", []),
                    labels=a.get("labels", []),
                    profile=a.get("profile", ""),
                )
                for a in data.get("artists", [])
            ]
        except Exception:
            return None

    @staticmethod
    def _save_roster_cache(label_id: int, label_name: str, roster: list[DiscogsArtist]) -> None:
        """Cache a label roster to disk."""
        path = DiscogsClient._cache_path(label_id)
        try:
            data = {
                "label_id": label_id,
                "label_name": label_name,
                "cached_at": time.time(),
                "artists": [
                    {
                        "name": a.name,
                        "discogs_id": a.discogs_id,
                        "genres": a.genres,
                        "styles": a.styles,
                        "labels": a.labels,
                        "profile": a.profile,
                    }
                    for a in roster
                ],
            }
            path.write_text(json.dumps(data))
        except Exception:
            logger.debug("Failed to cache roster for label %d", label_id)
