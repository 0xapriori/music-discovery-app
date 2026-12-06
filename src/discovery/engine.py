"""Discovery engine — combines Bandcamp and Discogs data for artist discovery."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time

from thefuzz import fuzz

from .bandcamp import BandcampClient, bandcamp_available
from .cache import MISS, POSITIVE_TTL, TTLCache
from .discogs import DiscogsClient
from .fantano import FantanoClient
from .listenbrainz import ListenBrainzClient
from .models import BandcampRelease, DiscoveryCandidate
from .scaruffi import ScaruffiClient

logger = logging.getLogger(__name__)

# Delimiters used in collab artist names
_COLLAB_SPLITTERS = re.compile(r"\s*(?:\bx\b|&|feat\.?|ft\.?|/|,|\+)\s*", re.IGNORECASE)


def _matches_known_artist(candidate: str, known_names: set[str]) -> bool:
    """Check if a candidate artist matches any known artist.

    Handles:
    - Exact/fuzzy match: "jpegmafia" vs "JPEGMAFIA"
    - Collab names: "jpegmafia x danny brown" matches if "jpegmafia" is known
    - token_set_ratio for reordered/extra words
    """
    # Direct fuzzy match
    if any(fuzz.ratio(candidate, k) >= 85 for k in known_names):
        return True

    # token_set_ratio catches partial overlaps in longer names
    if any(fuzz.token_set_ratio(candidate, k) >= 90 for k in known_names):
        return True

    # Split collab names and check each component
    parts = _COLLAB_SPLITTERS.split(candidate)
    if len(parts) > 1:
        for part in parts:
            part = part.strip()
            if not part:
                continue
            if any(fuzz.ratio(part, k) >= 85 for k in known_names):
                return True

    return False


# Popularity tiers, by ListenBrainz listener count (total_user_count).
# Calibrated on 2026-12-06 against ListenBrainz listener counts for a 26-artist
# reference set labelled with the old Deezer-fan tiers (50k / 5k fans): these
# cut-offs reproduce 23 of the 26 old labels (misses: Danny Brown 54.8k ->
# mid; Mach-Hommy 3.7k and clipping. 5.7k -> deep_cut).
ESTABLISHED_MIN_LISTENERS = 100_000
MID_MIN_LISTENERS = 20_000

# Discogs/Bandcamp-only candidates have no MBID; resolve this many of the
# strongest ones through MusicBrainz search (1 req/s) to get listener counts.
_MAX_MBID_LOOKUPS = 10
_MBID_LOOKUP_WINDOW = 30  # ...but only among the top-ranked this many
_SIMILAR_PER_SEED = 60
_ALBUMS_PER_ARTIST = 10

# How many picks of each tier go into one recommendation round, per mix.
_MIX_QUOTAS: dict[str, dict[str, int]] = {
    "balanced": {"established": 2, "mid": 3, "deep_cut": 3},
    "deep": {"established": 0, "mid": 2, "deep_cut": 6},
    "safe": {"established": 4, "mid": 3, "deep_cut": 1},
}
_SLATE_QUOTA = _MIX_QUOTAS["balanced"]  # default; kept for older imports
_SLATE_SIZE = sum(_SLATE_QUOTA.values())

# Order used to fill a tier that runs short. Established artists come last,
# so in "deep" mode they are only ever a last resort.
_FILL_ORDER = ("deep_cut", "mid", "unknown", "established")

# The Discogs label graph is slow (~15 s uncached) and eats the shared Discogs
# quota; only run it when the similar-artist source came back thin.
_LABEL_SEARCH_MIN_SIMILAR = 25

_SOURCE_TIMEOUT = 30  # seconds per discovery source


def quota_for_mix(mix: str | None) -> dict[str, int]:
    """Tier quota for a mix name; unknown values fall back to "balanced"."""
    return dict(_MIX_QUOTAS.get((mix or "").strip().lower(), _MIX_QUOTAS["balanced"]))


def _tier_for(listeners: int | None) -> str:
    if listeners is None:
        return "unknown"
    if listeners >= ESTABLISHED_MIN_LISTENERS:
        return "established"
    if listeners >= MID_MIN_LISTENERS:
        return "mid"
    return "deep_cut"


class DiscoveryEngine:
    """Unified discovery pipeline combining Bandcamp and Discogs."""

    def __init__(
        self,
        bandcamp: BandcampClient,
        discogs: DiscogsClient,
        scaruffi: ScaruffiClient | None = None,
        fantano: FantanoClient | None = None,
        listenbrainz: ListenBrainzClient | None = None,
    ) -> None:
        self.bandcamp = bandcamp
        self.discogs = discogs
        self.scaruffi = scaruffi
        self.fantano = fantano or FantanoClient()
        self.listenbrainz = listenbrainz or ListenBrainzClient()
        # Bandcamp artist URL lookups (shared by every call; found URLs only,
        # since the client cannot tell "not found" from a failed request).
        self._bandcamp_url_cache = TTLCache(max_entries=5_000)

    async def discover(
        self,
        tags: list[str],
        styles: list[str] | None = None,
        known_artist_names: list[str] | None = None,
        seed_bandcamp_urls: list[str] | None = None,
        seed_artists: list[str] | None = None,
        mix: str = "balanced",
    ) -> list[DiscoveryCandidate]:
        """Run the full discovery pipeline.

        Args:
            tags: Bandcamp tags to search (e.g. ["experimental-hip-hop", "noise"]).
            styles: Discogs styles to search (e.g. ["Boom Bap", "Abstract"]).
            known_artist_names: Artists the user already knows (filtered out).
            seed_bandcamp_urls: Bandcamp artist URLs to use for fan graph discovery.
            seed_artists: Artists to branch out from — the ones the request is
                about plus a rotating sample of the user's taste profile. These
                drive the similar-artist and label searches.
            mix: "balanced" (2 established / 3 mid / 3 deep cuts), "deep"
                (0 / 2 / 6) or "safe" (4 / 3 / 1). Unknown values -> balanced.

        Safe to call from many asyncio tasks at once on one shared engine: no
        per-call state is kept on `self`.

        Returns:
            Deduplicated list of DiscoveryCandidates sorted by signal strength.
        """
        known = {n.lower() for n in (known_artist_names or [])}
        styles = styles or []
        quota = quota_for_mix(mix)

        # Seeds: explicit ones first; otherwise fall back to the first known artist
        seeds = [n for n in (seed_artists or []) if n and n.strip()]
        if not seeds and known_artist_names:
            seeds = list(known_artist_names)[:1]

        def timed(coro):
            return asyncio.wait_for(coro, timeout=_SOURCE_TIMEOUT)

        # Background sources start immediately and run while the similar-artist
        # search (the main source) is awaited below.
        background: list[asyncio.Task] = []
        scaruffi_task: asyncio.Task | None = None
        all_candidates: list[DiscoveryCandidate] = []
        try:
            # Scaruffi index (for scoring candidates later)
            if self.scaruffi:
                scaruffi_task = asyncio.create_task(self.scaruffi.load_index())

            # 1. Bandcamp tag search (skipped while Bandcamp is serving its bot-check)
            if tags and bandcamp_available():
                background.append(asyncio.create_task(timed(self._bandcamp_tag_search(tags))))

            # 2. Discogs style search
            if styles:
                background.append(asyncio.create_task(timed(self._discogs_style_search(styles))))

            # 3. Similar artists for every seed (ListenBrainz)
            if seeds:
                try:
                    similar = await timed(self._similar_artist_discovery(seeds[:4]))
                except Exception as e:  # includes the timeout
                    logger.warning("Similar-artist discovery failed: %r", e)
                    similar = []
                all_candidates.extend(similar)

                # 4. Discogs label traversal (one seed, slowest source) — only
                #    when the similar-artist results are thin.
                distinct = len({c.artist_name.lower().strip() for c in similar})
                if distinct < _LABEL_SEARCH_MIN_SIMILAR:
                    logger.info(
                        "Similar-artist source gave %d artists (< %d): running label search",
                        distinct, _LABEL_SEARCH_MIN_SIMILAR,
                    )
                    background.append(
                        asyncio.create_task(
                            timed(self._label_graph_discovery(seeds[:1], seed_styles=styles))
                        )
                    )
                else:
                    logger.info(
                        "Similar-artist source gave %d artists: skipping label search", distinct
                    )

            # Return whatever each source produced within its timeout.
            results = await asyncio.gather(*background, return_exceptions=True)
            if scaruffi_task is not None:
                await scaruffi_task
        finally:
            for t in background + ([scaruffi_task] if scaruffi_task else []):
                if not t.done():
                    t.cancel()

        for result in results:
            if isinstance(result, BaseException):
                logger.warning("Discovery task failed: %r", result)
                continue
            all_candidates.extend(result)

        # Merge duplicates and filter known artists, then interleave by primary
        # seed so neither Scaruffi's lookup cap nor stable sort ties favour seeds[0].
        merged = self._interleave_by_seed(self._merge_and_filter(all_candidates, known))

        # Enrich with Scaruffi ratings (boost candidates that are critically acclaimed)
        if self.scaruffi:
            await self._enrich_with_scaruffi(merged)

        # Enrich with Fantano ratings (boost candidates reviewed by Fantano)
        self._enrich_with_fantano(merged)

        # Sort by signal strength (most signals first)
        # When the search has seeds, artists actually similar to them outrank
        # ones that only matched a style or label (those skew famous and loose).
        merged.sort(
            key=lambda c: (bool(c.similar_to), c.signal_strength, len(c.similar_to)),
            reverse=True,
        )

        # Popularity: ListenBrainz listener counts, then sort into tiers
        await self._enrich_popularity(merged)
        for c in merged:
            c.tier = _tier_for(c.popularity)

        # Balanced slate first (a fixed mix of established / mid / deep cuts),
        # then everything else in signal order.
        slate = self._build_slate(merged, quota)
        slate_ids = {id(c) for c in slate}
        ordered = slate + [c for c in merged if id(c) not in slate_ids]

        # Real album titles, cover art and Bandcamp URLs for the slate only.
        # Albums use the MusicBrainz throttle, Bandcamp its own: run together.
        jobs = [self._enrich_albums(slate)]
        if bandcamp_available():
            jobs.append(self._enrich_bandcamp_urls(slate, max_lookups=5))
        t_enrich = time.monotonic()
        await asyncio.gather(*jobs, return_exceptions=True)
        logger.info("Slate enrichment (albums, covers, Bandcamp): %.1fs", time.monotonic() - t_enrich)

        logger.info(
            "Discovery complete (mix=%s): %d candidates from %d raw results; slate tiers: %s",
            mix,
            len(merged),
            len(all_candidates),
            ", ".join(f"{c.artist_name} [{c.tier}]" for c in slate),
        )
        return ordered

    # ------------------------------------------------------------------
    # Discovery sources
    # ------------------------------------------------------------------

    async def _bandcamp_tag_search(
        self, tags: list[str]
    ) -> list[DiscoveryCandidate]:
        """Search Bandcamp by tags, return candidates."""
        candidates: list[DiscoveryCandidate] = []

        # Search each tag INDIVIDUALLY (Bandcamp ANDs multiple tags, returning 0 if too specific)
        # Limit to 3 tags to stay fast
        all_releases: list[BandcampRelease] = []
        for tag in tags[:3]:
            rels = await self.bandcamp.search_tags([tag], sort="pop")
            all_releases.extend(rels)
        releases = all_releases

        # Group releases by artist
        artist_releases: dict[str, list[BandcampRelease]] = {}
        for rel in releases:
            key = rel.artist_name.lower()
            artist_releases.setdefault(key, []).append(rel)

        for artist_key, rels in artist_releases.items():
            first = rels[0]
            candidates.append(
                DiscoveryCandidate(
                    artist_name=first.artist_name,
                    bandcamp_url=first.artist_url or None,
                    bandcamp_albums=rels[:5],
                    tags=list({t for r in rels for t in r.tags}),
                    discovery_source="bandcamp_tag",
                    signal_strength=1,
                )
            )

        logger.info("Bandcamp tag search: %d candidates from %d releases", len(candidates), len(releases))
        return candidates

    async def _discogs_style_search(
        self, styles: list[str]
    ) -> list[DiscoveryCandidate]:
        """Search Discogs by style, return candidates."""
        artists = await self.discogs.search_by_style(styles)
        candidates = []
        for art in artists:
            candidates.append(
                DiscoveryCandidate(
                    artist_name=art.name,
                    discogs_styles=art.styles,
                    discogs_labels=art.labels,
                    discovery_source="discogs_style",
                    signal_strength=1,
                    bio=art.profile,
                )
            )
        logger.info("Discogs style search: %d candidates", len(candidates))
        return candidates

    async def _label_graph_discovery(
        self, artist_names: list[str], seed_styles: list[str] | None = None,
    ) -> list[DiscoveryCandidate]:
        """Find related artists via shared labels on Discogs."""
        candidates: list[DiscoveryCandidate] = []

        for name in artist_names:
            try:
                related = await self.discogs.find_related_via_labels(name, seed_styles=seed_styles)
                for art in related:
                    candidates.append(
                        DiscoveryCandidate(
                            artist_name=art.name,
                            discogs_styles=art.styles,
                            discogs_labels=art.labels,
                            discovery_source=f"discogs_label_from_{name}",
                            signal_strength=1,
                            bio=art.profile,
                        )
                    )
            except Exception:
                logger.exception("Label graph discovery failed for %s", name)

        logger.info("Label graph discovery: %d candidates", len(candidates))
        return candidates

    async def _similar_artist_discovery(
        self, seeds: list[str]
    ) -> list[DiscoveryCandidate]:
        """Artists similar to each seed, from ListenBrainz listening sessions.

        A candidate reached from several seeds is merged later and gains signal
        strength each time — that is how the user's own taste steers the
        ranking. Up to 60 rows per seed: smaller artists sit further down.
        """

        async def from_listenbrainz(seed: str) -> list[DiscoveryCandidate]:
            similar = await self.listenbrainz.similar_artists(seed, limit=_SIMILAR_PER_SEED)
            return [
                DiscoveryCandidate(
                    artist_name=s.name,
                    discovery_source=f"listenbrainz_similar_to_{seed}",
                    signal_strength=1,
                    similar_to=[seed],
                    mbid=s.mbid,
                )
                for s in similar
            ]

        results = await asyncio.gather(
            *[from_listenbrainz(s) for s in seeds], return_exceptions=True
        )

        candidates: list[DiscoveryCandidate] = []
        for res in results:
            if isinstance(res, Exception):
                logger.warning("Similar-artist lookup failed: %r", res)
                continue
            candidates.extend(res)

        logger.info(
            "Similar-artist discovery: %d candidates from seeds %s", len(candidates), seeds
        )
        return candidates

    async def _enrich_popularity(self, candidates: list[DiscoveryCandidate]) -> None:
        """Listener counts for every candidate with an MBID, in one batched call.

        `candidates` must be sorted strongest-first. The strongest few without
        an MBID (Discogs / Bandcamp finds) are resolved through MusicBrainz
        search first (throttled, cached).
        """
        todo = [c for c in candidates[:_MBID_LOOKUP_WINDOW] if not c.mbid][:_MAX_MBID_LOOKUPS]

        async def resolve(c: DiscoveryCandidate) -> None:
            c.mbid = await self.listenbrainz.find_mbid_safe(c.artist_name)

        if todo:
            await asyncio.gather(*[resolve(c) for c in todo])

        mbids = [c.mbid for c in candidates if c.mbid]
        if not mbids:
            return
        counts = await self.listenbrainz.popularity(mbids)
        for c in candidates:
            if c.mbid and c.mbid in counts:
                c.popularity = counts[c.mbid]

    async def _enrich_albums(self, candidates: list[DiscoveryCandidate]) -> None:
        """Attach real studio-album titles and Cover Art Archive covers."""

        async def lookup(c: DiscoveryCandidate) -> None:
            if not c.mbid:
                c.mbid = await self.listenbrainz.find_mbid_safe(c.artist_name)
            if not c.mbid or c.albums:
                return
            albums = await self.listenbrainz.top_albums(c.mbid, limit=_ALBUMS_PER_ARTIST)
            c.albums = [a.label() for a in albums]
            c.album_covers = {a.label(): a.cover_url for a in albums if a.cover_url}
            if albums and albums[0].cover_url:
                c.cover_url = albums[0].cover_url

        await asyncio.gather(*[lookup(c) for c in candidates], return_exceptions=True)

    @staticmethod
    def _interleave_by_seed(
        candidates: list[DiscoveryCandidate],
    ) -> list[DiscoveryCandidate]:
        """Round-robin candidates across their primary seed so no single seed sits first."""
        buckets: dict[str, list[DiscoveryCandidate]] = {}
        order: list[str] = []
        for c in candidates:
            key = c.similar_to[0].lower().strip() if c.similar_to else ""
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(c)
        if len(order) <= 1:
            return candidates
        out: list[DiscoveryCandidate] = []
        max_len = max(len(b) for b in buckets.values())
        for i in range(max_len):
            for key in order:
                bucket = buckets[key]
                if i < len(bucket):
                    out.append(bucket[i])
        return out

    @staticmethod
    def _build_slate(
        candidates: list[DiscoveryCandidate],
        quota: dict[str, int] | None = None,
    ) -> list[DiscoveryCandidate]:
        """Pick a fixed mix of established, mid-size and deep-cut artists.

        `candidates` must already be sorted strongest-first and have tiers set.
        `quota` maps tier -> count (default: the "balanced" mix). When multiple
        seeds produced candidates, caps each seed softly so one artist or genre
        cluster cannot sweep the whole slate; if a tier still needs slots, it
        falls back to the remaining candidates in signal order. If a tier runs
        short, the gap is filled from the others: deep cuts, then mid, then
        artists without listener data, and established artists only as a last
        resort.
        """
        quota = quota if quota is not None else _SLATE_QUOTA
        size = sum(quota.values())

        by_tier: dict[str, list[DiscoveryCandidate]] = {}
        distinct_seeds: set[str] = set()
        for c in candidates:
            by_tier.setdefault(c.tier, []).append(c)
            for s in c.similar_to:
                if s and s.strip():
                    distinct_seeds.add(s.strip().lower())

        balance_seeds = len(distinct_seeds) >= 2 and size > 0
        max_per_seed = max(2, math.ceil(size / len(distinct_seeds))) if balance_seeds else size
        seed_counts: dict[str, int] = {}

        def _within_seed_cap(c: DiscoveryCandidate) -> bool:
            if not balance_seeds or not c.similar_to:
                return True
            primary = c.similar_to[0].strip().lower()
            if seed_counts.get(primary, 0) < max_per_seed:
                return True
            return any(seed_counts.get(s.strip().lower(), 0) < max_per_seed for s in c.similar_to[1:])

        def _record_seeds(c: DiscoveryCandidate) -> None:
            for s in c.similar_to:
                k = s.strip().lower()
                if k:
                    seed_counts[k] = seed_counts.get(k, 0) + 1

        chosen: set[int] = set()
        picked: dict[str, list[DiscoveryCandidate]] = {tier: [] for tier in quota}

        # Pick mid and deep_cut before established so diverse seeds aren't spent
        # solely on established picks first.
        tier_order = [t for t in ("mid", "deep_cut", "established") if t in quota] + [
            t for t in quota if t not in ("mid", "deep_cut", "established")
        ]
        for tier in tier_order:
            want = max(quota.get(tier, 0), 0)
            if want == 0:
                continue
            pool = by_tier.get(tier, [])
            # Pass 1: respect per-seed diversity cap
            for c in pool:
                if len(picked[tier]) >= want:
                    break
                if id(c) not in chosen and _within_seed_cap(c):
                    picked[tier].append(c)
                    chosen.add(id(c))
                    _record_seeds(c)
            # Pass 2: if still short for this tier, relax seed cap
            if len(picked[tier]) < want:
                for c in pool:
                    if len(picked[tier]) >= want:
                        break
                    if id(c) not in chosen:
                        picked[tier].append(c)
                        chosen.add(id(c))
                        _record_seeds(c)

        shortfall = size - len(chosen)
        fillers: list[DiscoveryCandidate] = []
        if shortfall > 0:
            for relax in (False, True):
                for tier in _FILL_ORDER:
                    for c in by_tier.get(tier, []):
                        if shortfall <= 0:
                            break
                        if id(c) in chosen:
                            continue
                        if not relax and not _within_seed_cap(c):
                            continue
                        fillers.append(c)
                        chosen.add(id(c))
                        _record_seeds(c)
                        shortfall -= 1
                    if shortfall <= 0:
                        break
                if shortfall <= 0:
                    break

        # Interleave tiers so the list does not read as "famous first"
        slate: list[DiscoveryCandidate] = []
        groups = [picked.get("mid", []), picked.get("deep_cut", []), picked.get("established", [])]
        for i in range(max((len(g) for g in groups), default=0)):
            for g in groups:
                if i < len(g):
                    slate.append(g[i])
        return slate + fillers

    # ------------------------------------------------------------------
    # Merge & filter
    # ------------------------------------------------------------------

    def _merge_and_filter(
        self,
        candidates: list[DiscoveryCandidate],
        known_names: set[str],
    ) -> list[DiscoveryCandidate]:
        """Deduplicate candidates and filter out known artists."""
        merged: dict[str, DiscoveryCandidate] = {}

        for c in candidates:
            key = c.artist_name.lower().strip()

            # Filter known artists — catches collabs like "JPEGMAFIA x Danny Brown"
            if _matches_known_artist(key, known_names):
                continue

            # Check for fuzzy duplicates in already-merged
            match_key = None
            for existing_key, existing_c in merged.items():
                if (c.mbid and c.mbid == existing_c.mbid) or fuzz.ratio(key, existing_key) >= 85:
                    match_key = existing_key
                    break

            if match_key:
                # Merge into existing
                existing = merged[match_key]
                existing.signal_strength += 1
                if c.bandcamp_url and not existing.bandcamp_url:
                    existing.bandcamp_url = c.bandcamp_url
                if c.bandcamp_albums and not existing.bandcamp_albums:
                    existing.bandcamp_albums = c.bandcamp_albums
                if c.discogs_styles:
                    existing.discogs_styles = list(
                        set(existing.discogs_styles + c.discogs_styles)
                    )
                if c.discogs_labels:
                    existing.discogs_labels = list(
                        set(existing.discogs_labels + c.discogs_labels)
                    )
                if c.tags:
                    existing.tags = list(set(existing.tags + c.tags))
                if c.bio and not existing.bio:
                    existing.bio = c.bio
                if not existing.mbid and c.mbid:
                    existing.mbid = c.mbid
                if existing.popularity is None and c.popularity is not None:
                    existing.popularity = c.popularity
                for seed in c.similar_to:
                    if seed not in existing.similar_to:
                        existing.similar_to.append(seed)
                # Note sources
                if c.discovery_source not in existing.discovery_source:
                    existing.discovery_source += f", {c.discovery_source}"
            else:
                merged[key] = c

        return list(merged.values())

    # ------------------------------------------------------------------
    # Enrichment
    # ------------------------------------------------------------------

    async def _enrich_with_scaruffi(
        self, candidates: list[DiscoveryCandidate]
    ) -> None:
        """Check candidates against Scaruffi's index and boost those with ratings."""
        if not self.scaruffi:
            return

        names = [c.artist_name for c in candidates]
        scored = await self.scaruffi.score_candidates(names, max_lookups=10)

        for c in candidates:
            ratings = scored.get(c.artist_name)
            if ratings is None:
                continue

            # Boost signal for being in Scaruffi's index
            c.signal_strength += 1

            if ratings:
                # Has actual album ratings — add to bio
                best = sorted(ratings, key=lambda r: r.rating, reverse=True)
                top = best[0]
                c.signal_strength += 1  # extra boost for rated albums
                rating_info = f"Scaruffi rated: {top.album} ({top.rating}/10)"
                if len(best) > 1:
                    rating_info += f", {best[1].album} ({best[1].rating}/10)"
                c.bio = f"{c.bio}. {rating_info}" if c.bio else rating_info

    def _enrich_with_fantano(
        self, candidates: list[DiscoveryCandidate]
    ) -> None:
        """Check candidates against Fantano's review index and boost those with ratings."""
        names = [c.artist_name for c in candidates]
        scored = self.fantano.score_candidates(names)

        for c in candidates:
            ratings = scored.get(c.artist_name)
            if ratings is None:
                continue

            # Boost signal for being reviewed by Fantano
            c.signal_strength += 1

            if ratings:
                best = sorted(ratings, key=lambda r: r.rating, reverse=True)
                top = best[0]
                if top.rating >= 7:
                    c.signal_strength += 1  # extra boost for high Fantano scores
                rating_info = f"Fantano rated: {top.album} ({top.rating}/10)"
                if len(best) > 1:
                    rating_info += f", {best[1].album} ({best[1].rating}/10)"
                c.bio = f"{c.bio}. {rating_info}" if c.bio else rating_info

        logger.info("Fantano enrichment: %d/%d candidates found", len(scored), len(candidates))

    async def _enrich_bandcamp_urls(
        self, candidates: list[DiscoveryCandidate], max_lookups: int = 15
    ) -> None:
        """Try to find Bandcamp URLs for candidates that don't have one."""
        count = 0
        for c in candidates:
            if c.bandcamp_url:
                continue
            if count >= max_lookups:
                break
            key = c.artist_name.lower().strip()
            url = self._bandcamp_url_cache.get(key)
            if url is MISS:
                try:
                    url = await self.bandcamp.find_artist_url(c.artist_name)
                except Exception as e:  # e.g. the bot-check cooldown kicked in
                    logger.warning("Bandcamp URL lookup stopped: %r", e)
                    break
                count += 1
                if url:
                    self._bandcamp_url_cache.set(key, url, ttl=POSITIVE_TTL)
            if url:
                c.bandcamp_url = url
