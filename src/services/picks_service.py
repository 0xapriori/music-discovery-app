"""Daily picks for the HTTP API: engine slate -> card copy -> stored slate.

Artist selection, ranking and the tier mix come from the discovery engine via
src.services.discovery_service.discover_slate. The pick writer (a language
model) only writes headline / reason and chooses start_with from the pick's own
albums; everything it returns is validated here, and any failure falls back to
plain copy built from similar_to.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import unicodedata
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from src.services.discovery_service import discover_slate
from src.services.links import music_search_urls
from src.services.pick_writer import PickWriter
from src.storage.base import StorageBackend
from src.storage.picks import PicksStore

logger = logging.getLogger(__name__)

DAILY_SLATE_MAX_AGE = timedelta(hours=20)
MAX_PICKS = 8
_YEAR_SUFFIX = re.compile(r"\s*\((\d{4})\)\s*$")


class OnboardingRequired(Exception):
    """The user has no artists to seed discovery from."""


class DiscoveryTimeout(Exception):
    """The discovery engine did not answer in time."""


class RefreshRateLimited(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__(f"retry after {retry_after}s")
        self.retry_after = retry_after


# ----------------------------------------------------------------------
# Pick construction
# ----------------------------------------------------------------------


def _slug(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    if not slug:  # e.g. a name in a non-Latin script
        slug = "a-" + hashlib.sha1(name.strip().lower().encode("utf-8")).hexdigest()[:12]
    return slug


def pick_id_for(artist_name: str, mbid: str | None) -> str:
    """Stable id for an artist: the MusicBrainz id when known, else a slug of the name."""
    return mbid if mbid else _slug(artist_name)


def album_title(entry: str | None) -> str | None:
    """'Stratosphere (1998)' -> 'Stratosphere'."""
    if not entry:
        return None
    return _YEAR_SUFFIX.sub("", entry).strip() or entry


def candidate_to_pick(candidate: Any) -> dict:
    """Engine candidate -> internal pick dict (display fields + model context)."""
    card = candidate.to_card_dict() if hasattr(candidate, "to_card_dict") else candidate.to_dict()
    name = card.get("artist_name") or candidate.artist_name
    return {
        "id": pick_id_for(name, getattr(candidate, "mbid", None)),
        "artist_name": name,
        "tier": card.get("tier") or "unknown",
        "listeners": card.get("listeners"),
        "similar_to": list(card.get("similar_to") or []),
        "albums": list(card.get("albums") or []),
        "default_cover_url": card.get("cover_url"),
        "album_covers": dict(card.get("album_covers") or {}),
        "musicbrainz_url": card.get("musicbrainz_url"),
        # context for the writer only
        "tags": card.get("tags") or [],
        "discogs_styles": card.get("discogs_styles") or [],
        "discogs_labels": card.get("discogs_labels") or [],
        # No bio: the engine appends critic ratings to it (owner decision
        # 2026-12-06: no critic scores in user-facing copy).
    }


def _join(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def fallback_copy(pick: dict) -> tuple[str, str]:
    """Plain headline / reason from similar_to, used when the model fails."""
    similar = [s for s in pick.get("similar_to", []) if s][:3]
    if similar:
        headline = f"For fans of {_join(similar)}"
        reason = (
            f"{pick['artist_name']} came up through listeners of {_join(similar)}, "
            "artists you told us you like."
        )
    else:
        headline = "A new pick for you"
        reason = f"{pick['artist_name']} came up from the artists in your profile."
    if pick.get("tier") in ("deep_cut", "unknown"):
        reason += " This one is a deep cut."
    return headline, reason


# Critic names and score-like text. Any sentence of the model's copy that
# matches is dropped; a matching headline is replaced with the fallback one.
_RATING_TEXT = re.compile(
    r"\b(?:fantano|scaruffi|needle\s?drop|theneedledrop|pitchfork|metacritic)\b"
    r"|\b\d{1,2}(?:\.\d)?\s*/\s*(?:10|100|5)\b"
    r"|\b(?:rated|rating|ratings|scored|score|scores)\b",
    re.IGNORECASE,
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def has_rating_text(text: str) -> bool:
    return bool(_RATING_TEXT.search(text or ""))


def strip_rating_sentences(text: str) -> str:
    """Drop every sentence that mentions a critic or a score."""
    kept = [s for s in _SENTENCE_SPLIT.split(text.strip()) if s and not has_rating_text(s)]
    return " ".join(kept).strip()


def match_album(choice: Any, albums: list[str]) -> str | None:
    """Return the albums entry the model chose, or None if it is not in the list.

    Accepts the exact entry ('Title (Year)') or the title without its year,
    case-insensitively.
    """
    if not isinstance(choice, str) or not choice.strip():
        return None
    want = choice.strip().casefold()
    for entry in albums:
        if entry.strip().casefold() == want:
            return entry
    for entry in albums:
        if (album_title(entry) or "").casefold() == want:
            return entry
    return None


def finalize_pick(pick: dict, headline: str, reason: str, start_with: str | None) -> dict:
    """Internal pick + copy -> the public pick dict returned by the API."""
    cover = pick["album_covers"].get(start_with) if start_with else None
    urls = music_search_urls(pick["artist_name"], album_title(start_with))
    return {
        "id": pick["id"],
        "artist_name": pick["artist_name"],
        "tier": pick["tier"],
        "listeners": pick["listeners"],
        "similar_to": pick["similar_to"],
        "albums": pick["albums"],
        "start_with": start_with,
        "cover_url": cover or pick["default_cover_url"],
        "headline": headline,
        "reason": reason,
        "links": {
            "musicbrainz_url": pick["musicbrainz_url"],
            "bandcamp": urls["bandcamp"],
            "apple_music": urls["apple_music"],
            "spotify": urls["spotify"],
        },
    }


def apply_copy(picks: list[dict], items: list[dict] | None) -> tuple[list[dict], int]:
    """Merge model output into picks. Returns (public picks, number that used fallback).

    Per pick: unknown/missing id or empty headline/reason -> fallback copy and
    null start_with; start_with not in the pick's albums -> null.
    """
    by_id: dict[str, dict] = {}
    for item in items or []:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            by_id.setdefault(item["id"], item)
    out: list[dict] = []
    fallbacks = 0
    for pick in picks:
        item = by_id.get(pick["id"])
        headline = (item or {}).get("headline")
        reason = (item or {}).get("reason")
        if (
            item is None
            or not isinstance(headline, str) or not headline.strip()
            or not isinstance(reason, str) or not reason.strip()
        ):
            fallbacks += 1
            h, r = fallback_copy(pick)
            out.append(finalize_pick(pick, h, r, None))
            continue
        start_with = match_album(item.get("start_with"), pick["albums"])
        fb_headline, fb_reason = fallback_copy(pick)
        headline = headline.strip()[:200]
        if has_rating_text(headline):
            headline = fb_headline
        reason = strip_rating_sentences(reason)[:1200] or fb_reason
        out.append(finalize_pick(pick, headline, reason, start_with))
    return out, fallbacks


# ----------------------------------------------------------------------
# Rate limit
# ----------------------------------------------------------------------


class RefreshRateLimiter:
    """In-memory sliding window per user (per process; resets on restart)."""

    def __init__(self, limit: int = 10, window_seconds: float = 3600.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}

    def hit(self, user_id: str) -> None:
        """Record one refresh, or raise RefreshRateLimited."""
        now = self.clock()
        q = self._hits.setdefault(user_id, deque())
        while q and now - q[0] >= self.window:
            q.popleft()
        if len(q) >= self.limit:
            raise RefreshRateLimited(max(1, int(self.window - (now - q[0])) + 1))
        q.append(now)


# ----------------------------------------------------------------------
# Service
# ----------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


class PicksService:
    """Builds, stores and serves each user's daily slate.

    At most one build per user runs at a time: a build is an asyncio task kept
    in `_inflight`, and every caller (POST /v1/picks, the background build
    started after onboarding) awaits that same task. Builds always produce
    MAX_PICKS picks; a smaller `count` is a slice of the slate.
    """

    def __init__(
        self,
        storage: StorageBackend,
        picks_store: PicksStore,
        engine_provider: Callable[[], Any],
        writer: PickWriter,
        *,
        discovery_timeout: float = 120.0,
        limiter: RefreshRateLimiter | None = None,
        now: Callable[[], datetime] = _now,
        media_lookup: Callable[[str, str | None], Any] | None = None,
    ) -> None:
        self.storage = storage
        self.picks_store = picks_store
        self.engine_provider = engine_provider
        self.writer = writer
        self.discovery_timeout = discovery_timeout
        self.limiter = limiter or RefreshRateLimiter()
        self.now = now
        self.media_lookup = media_lookup
        self._inflight: dict[str, asyncio.Task] = {}

    # -- builds ----------------------------------------------------------

    def _building(self, user_id: str) -> asyncio.Task | None:
        task = self._inflight.get(user_id)
        return task if task is not None and not task.done() else None

    def _get_or_start_build(self, user_id: str, mix: str | None) -> asyncio.Task:
        """Return the user's in-flight build, or start one. Synchronous, so the
        check and the start cannot interleave with another request."""
        task = self._building(user_id)
        if task is None:
            task = asyncio.get_running_loop().create_task(self._build_and_store(user_id, mix))
            self._inflight[user_id] = task
            task.add_done_callback(lambda t, u=user_id: self._on_build_done(u, t))
        return task

    def _on_build_done(self, user_id: str, task: asyncio.Task) -> None:
        if self._inflight.get(user_id) is task:
            del self._inflight[user_id]
        if task.cancelled():
            return
        exc = task.exception()  # retrieve so asyncio never warns about it
        if exc is not None and not isinstance(exc, (OnboardingRequired, DiscoveryTimeout)):
            logger.warning("Slate build failed for user %s: %r", user_id, exc)
        elif isinstance(exc, DiscoveryTimeout):
            logger.warning("Slate build timed out for user %s", user_id)

    async def start_background_build(self, user_id: str) -> bool:
        """Start building today's slate unless one is fresh or already building.

        Returns True when a build is running after the call.
        """
        if self._building(user_id) is not None:
            return True
        last = await self.picks_store.load_last_slate(user_id)
        if last and self._is_fresh(last):
            return False
        self._get_or_start_build(user_id, None)
        return True

    async def cancel_build(self, user_id: str) -> None:
        task = self._building(user_id)
        if task is not None:
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - cancelled or failed; either way it is gone
                pass

    # -- reads -----------------------------------------------------------

    async def get_picks(
        self, user_id: str, count: int = MAX_PICKS, mix: str | None = None, refresh: bool = False
    ) -> dict:
        """Return {"created_at", "mix", "reused", "picks"}.

        - A build already running for this user (e.g. started after
          onboarding) is awaited, never duplicated.
        - Without refresh, the stored slate is returned (reused=True) while it
          is under 20 hours old.
        - Otherwise (refresh, rate limited, or no fresh slate) a new slate is
          built, recorded as served and stored.
        """
        count = max(1, min(MAX_PICKS, count))
        if refresh:
            self.limiter.hit(user_id)
        task = self._building(user_id)
        if task is None and not refresh:
            last = await self.picks_store.load_last_slate(user_id)
            if last and self._is_fresh(last):
                return {**last, "picks": last["picks"][:count], "reused": True}
        if task is None:
            task = self._get_or_start_build(user_id, mix)
        # shield: a client that disconnects does not cancel the shared build
        slate = await asyncio.shield(task)
        return {**slate, "picks": slate["picks"][:count], "reused": False}

    async def status(self, user_id: str) -> dict:
        """{"state": "building" | "ready" | "none", "generated_at"?: str}."""
        if self._building(user_id) is not None:
            return {"state": "building"}
        last = await self.picks_store.load_last_slate(user_id)
        if last and self._is_fresh(last):
            return {"state": "ready", "generated_at": last["created_at"]}
        return {"state": "none"}

    def _is_fresh(self, slate: dict) -> bool:
        try:
            created = datetime.fromisoformat(slate["created_at"])
        except (KeyError, TypeError, ValueError):
            return False
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        return timedelta(0) <= self.now() - created < DAILY_SLATE_MAX_AGE

    async def _build_and_store(self, user_id: str, mix: str | None) -> dict:
        slate = await self._build(user_id, MAX_PICKS, mix)
        if slate["picks"]:  # never cache an empty slate for a day
            await self.picks_store.record_served(user_id, slate["picks"])
            await self.picks_store.save_last_slate(user_id, slate)
        return slate

    async def _build(self, user_id: str, count: int, mix: str | None) -> dict:
        profile = await self.storage.load_profile(user_id)
        if profile is None or not (profile.liked_artists or profile.known_artists):
            raise OnboardingRequired()
        past = await self.picks_store.served_artist_names(user_id)
        engine = self.engine_provider()
        t0 = time.monotonic()
        try:
            result = await asyncio.wait_for(
                discover_slate(
                    engine, self.storage, user_id,
                    mix=mix, past_recommendations=past, slate_size=count,
                ),
                timeout=self.discovery_timeout,
            )
        except asyncio.TimeoutError as e:
            logger.info("Slate timing user=%s discovery>%.1fs (timeout)", user_id, time.monotonic() - t0)
            raise DiscoveryTimeout() from e
        t1 = time.monotonic()
        picks = _unique_ids([candidate_to_pick(c) for c in result.candidates])
        items: list[dict] | None = None
        writer_ok = False
        if picks:
            try:
                items = await self.writer.write(result.profile, picks)
                writer_ok = True
            except Exception as e:  # any writer failure -> plain fallback copy
                logger.warning("Pick writer failed for user %s: %s", user_id, e)
        t2 = time.monotonic()
        public, fallbacks = apply_copy(picks, items)
        if public and self.media_lookup is not None:
            async def _enrich_one(p: dict) -> None:
                try:
                    info = await self.media_lookup(p["artist_name"], album_title(p.get("start_with")))
                except Exception:
                    return
                if not info:
                    return
                if info.get("artwork"):
                    p["cover_url"] = info["artwork"]
                if info.get("url") and isinstance(p.get("links"), dict):
                    p["links"]["apple_music"] = info["url"]

            await asyncio.gather(*[_enrich_one(p) for p in public], return_exceptions=True)
        logger.info(
            "Slate timing user=%s picks=%d discovery=%.2fs model=%.2fs model_ok=%s fallback_copy=%d total=%.2fs",
            user_id, len(public), t1 - t0, t2 - t1, writer_ok, fallbacks, t2 - t0,
        )
        return {"created_at": self.now().isoformat(), "mix": result.mix, "picks": public}


def _unique_ids(picks: list[dict]) -> list[dict]:
    seen: set[str] = set()
    for p in picks:
        base, n = p["id"], 2
        while p["id"] in seen:
            p["id"] = f"{base}-{n}"
            n += 1
        seen.add(p["id"])
    return picks
