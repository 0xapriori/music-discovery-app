"""Discovery engine — combines Bandcamp and Discogs data for artist discovery."""

from __future__ import annotations

import asyncio
import json
import logging
import re

from thefuzz import fuzz

from .bandcamp import BandcampClient, bandcamp_available
from .deezer import DeezerClient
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


# Popularity tiers, by Deezer fan count.
_ESTABLISHED_MIN_FANS = 50_000
_MID_MIN_FANS = 5_000

# How many picks of each tier go into one recommendation round.
_SLATE_QUOTA = {"established": 2, "mid": 3, "deep_cut": 3}
_SLATE_SIZE = sum(_SLATE_QUOTA.values())


def _tier_for(fans: int | None) -> str:
    if fans is None:
        return "unknown"
    if fans >= _ESTABLISHED_MIN_FANS:
        return "established"
    if fans >= _MID_MIN_FANS:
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
        deezer: DeezerClient | None = None,
        listenbrainz: ListenBrainzClient | None = None,
    ) -> None:
        self.bandcamp = bandcamp
        self.discogs = discogs
        self.scaruffi = scaruffi
        self.fantano = fantano or FantanoClient()
        self.deezer = deezer or DeezerClient()
        self.listenbrainz = listenbrainz or ListenBrainzClient()

    async def discover(
        self,
        tags: list[str],
        styles: list[str] | None = None,
        known_artist_names: list[str] | None = None,
        seed_bandcamp_urls: list[str] | None = None,
        seed_artists: list[str] | None = None,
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

        Returns:
            Deduplicated list of DiscoveryCandidates sorted by signal strength.
        """
        known = {n.lower() for n in (known_artist_names or [])}
        styles = styles or []

        # Run all discovery sources in parallel
        tasks = []

        # 1. Bandcamp tag search (skipped while Bandcamp is serving its bot-check)
        if tags and bandcamp_available():
            tasks.append(self._bandcamp_tag_search(tags))

        # 2. Discogs style search
        if styles:
            tasks.append(self._discogs_style_search(styles))

        # Seeds: explicit ones first; otherwise fall back to the first known artist
        seeds = [n for n in (seed_artists or []) if n and n.strip()]
        if not seeds and known_artist_names:
            seeds = list(known_artist_names)[:1]

        # 3. Discogs label traversal (one seed — it is the slowest source)
        if seeds:
            tasks.append(self._label_graph_discovery(seeds[:1], seed_styles=styles))

        # 4. Similar artists for every seed (Deezer + ListenBrainz)
        if seeds:
            tasks.append(self._similar_artist_discovery(seeds[:4]))

        # Load Scaruffi index (for scoring candidates later)
        if self.scaruffi:
            await self.scaruffi.load_index()

        # Run all sources with a 30-second timeout each — return whatever we have.
        # (Label traversal on Discogs takes ~15s uncached; 15s cut it off.)
        results = await asyncio.gather(
            *[asyncio.wait_for(t, timeout=30) for t in tasks],
            return_exceptions=True,
        )

        # Flatten all candidates
        all_candidates: list[DiscoveryCandidate] = []
        for result in results:
            if isinstance(result, Exception):
                logger.exception("Discovery task failed: %s", result)
                continue
            all_candidates.extend(result)

        # Merge duplicates and filter known artists
        merged = self._merge_and_filter(all_candidates, known)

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

        # Popularity: fill in Deezer fan counts, then sort candidates into tiers
        await self._enrich_popularity(merged, max_lookups=30)
        for c in merged:
            c.tier = _tier_for(c.popularity)

        # Balanced slate first (a fixed mix of established / mid / deep cuts),
        # then everything else in signal order.
        slate = self._build_slate(merged)
        slate_ids = {id(c) for c in slate}
        ordered = slate + [c for c in merged if id(c) not in slate_ids]

        # Real album titles and Bandcamp URLs for the slate only (keeps it fast)
        await self._enrich_albums(slate)
        if bandcamp_available():
            await self._enrich_bandcamp_urls(slate, max_lookups=5)

        logger.info(
            "Discovery complete: %d candidates from %d raw results; slate tiers: %s",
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
        """Artists similar to each seed, from Deezer and ListenBrainz.

        A candidate reached from several seeds, or from both sources, is merged
        later and gains signal strength each time — that is how the user's own
        taste steers the ranking.
        """

        async def from_deezer(seed: str) -> list[DiscoveryCandidate]:
            artist = await self.deezer.find_artist(seed)
            if artist is None:
                logger.info("Deezer: no match for seed %r", seed)
                return []
            related = await self.deezer.related(artist.deezer_id)
            return [
                DiscoveryCandidate(
                    artist_name=r.name,
                    discovery_source=f"deezer_similar_to_{seed}",
                    signal_strength=1,
                    deezer_id=r.deezer_id,
                    popularity=r.fans,
                    similar_to=[seed],
                )
                for r in related
            ]

        async def from_listenbrainz(seed: str) -> list[DiscoveryCandidate]:
            similar = await self.listenbrainz.similar_artists(seed, limit=25)
            return [
                DiscoveryCandidate(
                    artist_name=name,
                    discovery_source=f"listenbrainz_similar_to_{seed}",
                    signal_strength=1,
                    similar_to=[seed],
                )
                for name, _score in similar
            ]

        jobs = [from_deezer(s) for s in seeds] + [from_listenbrainz(s) for s in seeds]
        results = await asyncio.gather(*jobs, return_exceptions=True)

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

    async def _enrich_popularity(
        self, candidates: list[DiscoveryCandidate], max_lookups: int = 30
    ) -> None:
        """Look up Deezer fan counts for the strongest candidates that lack one."""
        todo = [c for c in candidates if c.popularity is None][:max_lookups]
        if not todo:
            return

        async def lookup(c: DiscoveryCandidate) -> None:
            artist = await self.deezer.find_artist(c.artist_name)
            if artist is not None:
                c.deezer_id = artist.deezer_id
                c.popularity = artist.fans

        await asyncio.gather(*[lookup(c) for c in todo], return_exceptions=True)

    async def _enrich_albums(self, candidates: list[DiscoveryCandidate]) -> None:
        """Attach real album titles so recommendations never invent one."""

        async def lookup(c: DiscoveryCandidate) -> None:
            if c.deezer_id is not None and not c.albums:
                c.albums = await self.deezer.top_albums(c.deezer_id, limit=2)

        await asyncio.gather(*[lookup(c) for c in candidates], return_exceptions=True)

    @staticmethod
    def _build_slate(candidates: list[DiscoveryCandidate]) -> list[DiscoveryCandidate]:
        """Pick a fixed mix of established, mid-size and deep-cut artists.

        `candidates` must already be sorted strongest-first and have tiers set.
        Each tier contributes its quota; if a tier runs short, the gap is filled
        from the others (smaller artists first, then artists not on Deezer).
        """
        by_tier: dict[str, list[DiscoveryCandidate]] = {}
        for c in candidates:
            by_tier.setdefault(c.tier, []).append(c)

        picked: dict[str, list[DiscoveryCandidate]] = {
            tier: by_tier.get(tier, [])[:quota] for tier, quota in _SLATE_QUOTA.items()
        }
        chosen = {id(c) for group in picked.values() for c in group}

        shortfall = _SLATE_SIZE - len(chosen)
        fillers: list[DiscoveryCandidate] = []
        for tier in ("deep_cut", "mid", "unknown", "established"):
            for c in by_tier.get(tier, []):
                if shortfall <= 0:
                    break
                if id(c) not in chosen:
                    fillers.append(c)
                    chosen.add(id(c))
                    shortfall -= 1

        # Interleave tiers so the list does not read as "famous first"
        slate: list[DiscoveryCandidate] = []
        groups = [picked["mid"], picked["deep_cut"], picked["established"]]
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
            for existing_key in merged:
                if fuzz.ratio(key, existing_key) >= 85:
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
                if existing.popularity is None and c.popularity is not None:
                    existing.popularity = c.popularity
                    existing.deezer_id = c.deezer_id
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
            url = await self.bandcamp.find_artist_url(c.artist_name)
            if url:
                c.bandcamp_url = url
            count += 1
