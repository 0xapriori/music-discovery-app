"""Assemble one discovery call for a user.

Shared by the Telegram bot (src/agents/orchestrator.py, discover_artists tool)
and the HTTP API (server/api_v1.py). Selection, ranking and the tier mix come
from the discovery engine; this module only decides what to ask it for:

1. load the user's profile,
2. build the exclusion list (known, liked, disliked, past recommendations,
   explicit known names, seeds),
3. choose seeds (explicit ones, else a rotating sample of the profile),
4. normalise `mix` (argument, else the profile's preference, else balanced),
5. call `engine.discover(...)` and keep the first `slate_size` candidates.
"""

from __future__ import annotations

import logging
import random
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from src.models.taste_profile import MIX_PREFERENCES, TasteProfile
from src.storage.base import StorageBackend

logger = logging.getLogger(__name__)

# Seeds sampled from the profile for an open request ("find me something new").
PROFILE_SEED_COUNT = 4
# Candidates kept per discovery call.
SLATE_SIZE = 8


def pick_profile_seeds(
    profile: TasteProfile, count: int = PROFILE_SEED_COUNT, rng: random.Random | None = None
) -> list[str]:
    """Sample seed artists from the profile for an open request.

    When the user has liked artists, about half the seeds come from them; the
    rest come from known_artists. If one pool runs short the other fills in.
    Disliked artists are never used as seeds. Case-insensitive de-duplication.
    """
    rng = rng or random
    disliked = {n.lower() for n in profile.disliked_artists}

    def unique(names: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for n in names:
            n = n.strip()
            if n and n.lower() not in seen and n.lower() not in disliked:
                seen.add(n.lower())
                out.append(n)
        return out

    liked = unique(profile.liked_artists)
    liked_keys = {n.lower() for n in liked}
    known = [n for n in unique([a.name for a in profile.known_artists]) if n.lower() not in liked_keys]
    rng.shuffle(liked)
    rng.shuffle(known)

    n_liked = min(len(liked), (count + 1) // 2) if liked else 0
    seeds = liked[:n_liked] + known[: count - n_liked]
    if len(seeds) < count:
        seeds += liked[n_liked : n_liked + count - len(seeds)]
    return seeds


# The engine appends critic ratings to a candidate's bio for ranking
# ("<bio>. Scaruffi rated: Album (8/10), ..." / "Fantano rated: ..."; see
# src/discovery/engine.py). Owner decision 2026-12-06: no critic scores in
# user-facing copy, so the text never goes to a language model.
# Cut at the first mention of either critic: the engine only appends, and
# to_dict() truncates bios to 300 chars, which can leave a partial marker.
_RATING_MARKERS = re.compile(r"\.?\s*\b(?:Scaruffi|Fantano)\b", re.IGNORECASE)


def strip_critic_ratings(text: str | None) -> str:
    """Remove the engine's appended critic-rating text from a bio."""
    if not text:
        return ""
    m = _RATING_MARKERS.search(text)
    if m is None:
        return text
    return text[: m.start()].rstrip(" ;,")


def model_safe_candidate_dict(d: dict) -> dict:
    """Copy of a candidate dict with critic-rating text removed from its bio."""
    if "bio" not in d:
        return d
    out = dict(d)
    bio = strip_critic_ratings(out.get("bio"))
    if bio:
        out["bio"] = bio
    else:
        out.pop("bio")
    return out


def normalise_mix(mix: Any, profile: TasteProfile | None) -> str:
    """Clean a mix value; fall back to the profile's preference, then balanced."""
    if isinstance(mix, str):
        # The model sometimes wraps the value in extra quotes ('"deep"')
        mix = mix.strip().strip("\"'").strip().lower()
    if mix not in MIX_PREFERENCES:
        mix = profile.mix_preference if profile and profile.mix_preference in MIX_PREFERENCES else "balanced"
    return mix


@dataclass
class SlateResult:
    candidates: list[Any]  # DiscoveryCandidate (or a test fake), at most slate_size
    seeds: list[str]
    mix: str
    exclusions: list[str]
    profile: TasteProfile | None = None
    extra: dict = field(default_factory=dict)


async def discover_slate(
    engine: Any,
    storage: StorageBackend,
    user_id: str,
    *,
    tags: Iterable[str] | None = None,
    styles: Iterable[str] | None = None,
    known_artist_names: Iterable[Any] | None = None,
    seed_artists: Iterable[Any] | None = None,
    mix: Any = None,
    past_recommendations: Iterable[str] | None = None,
    slate_size: int = SLATE_SIZE,
) -> SlateResult:
    """Run one discovery call for `user_id` and return the slate.

    `past_recommendations` are artist names already shown to this user; the
    caller supplies them (see src.storage.picks for the shared history).
    """
    tags = list(tags or [])
    styles = list(styles or [])
    known = [k for k in (known_artist_names or []) if isinstance(k, str) and k.strip()]
    # Artists this request is explicitly about ("more like billy woods")
    seeds = [s.strip() for s in (seed_artists or []) if isinstance(s, str) and s.strip()][:3]

    keys = {k.lower() for k in known}

    def add_to_filter(names) -> None:
        for name in names:
            if name and name.lower() not in keys:
                known.append(name)
                keys.add(name.lower())

    # ALWAYS load the saved profile — don't trust the caller to pass them all
    profile = await storage.load_profile(user_id)
    if profile:
        add_to_filter(a.name for a in profile.known_artists)
        # Liked and disliked artists were already recommended once
        add_to_filter(profile.liked_artists)
        add_to_filter(profile.disliked_artists)
        logger.info(
            "Loaded profile for user %s: %d known, %d liked, %d disliked artists added to filter",
            user_id,
            len(profile.known_artists),
            len(profile.liked_artists),
            len(profile.disliked_artists),
        )
    else:
        logger.warning("NO PROFILE FOUND for user %s — known artist filter is empty!", user_id)

    prev_recs = list(past_recommendations or [])
    if prev_recs:
        add_to_filter(prev_recs)
        logger.info("Filtering %d previously recommended artists", len(prev_recs))

    # Open request: seed from a rotating sample of the profile, weighted
    # toward liked artists. If the request named artists ("more like
    # Grouper"), stay on those and do not dilute them.
    if not seeds and profile:
        seeds = pick_profile_seeds(profile)

    # Seeds are artists the user already knows — never recommend them back
    add_to_filter(seeds)

    mix = normalise_mix(mix, profile)

    logger.info("Discovery for user %s: seeds=%s mix=%s", user_id, seeds, mix)

    candidates = await engine.discover(
        tags=tags, styles=styles, known_artist_names=known, seed_artists=seeds, mix=mix,
    )
    # The engine puts the slate first (mixed by tier per `mix`).
    slate = list(candidates or [])[:slate_size]
    return SlateResult(candidates=slate, seeds=seeds, mix=mix, exclusions=known, profile=profile)
