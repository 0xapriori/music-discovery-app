"""Taste analysis — builds a structured fingerprint from a user's artist list.

Does NOT use the LLM for analysis. Gathers data from iTunes, Fantano, and
the artist list itself, then structures it for the LLM to write prose from.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from typing import Any
from urllib.parse import quote

import httpx

from src.discovery.fantano import FantanoClient
from src.models.taste_profile import TasteProfile

logger = logging.getLogger(__name__)


async def _itunes_artist_genres(
    client: httpx.AsyncClient, artist_name: str,
) -> list[str]:
    """Get genre tags for an artist from iTunes."""
    try:
        resp = await client.get("https://itunes.apple.com/search", params={
            "term": artist_name,
            "entity": "musicArtist",
            "limit": 1,
        })
        data = resp.json()
        if data.get("results"):
            genre = data["results"][0].get("primaryGenreName", "")
            return [genre] if genre else []
    except Exception:
        pass
    return []


async def analyze_taste(profile: TasteProfile) -> dict[str, Any]:
    """Analyze a taste profile and return structured data for prose generation.

    Returns a dict with:
    - artist_count: int
    - genre_clusters: list of (genre, count) — top genres
    - era_distribution: dict of decade -> count
    - underground_ratio: float (0-1, how underground)
    - fantano_overlap: list of artist names Fantano has reviewed
    - defining_artists: list of 3-5 artists that best represent the taste
    - tensions: list of interesting contradictions/range
    - common_thread: str — what connects their taste
    """
    artists = profile.known_artists
    artist_names = [a.name for a in artists]

    if not artist_names:
        return {"artist_count": 0}

    # Gather genre data from iTunes (concurrent)
    async with httpx.AsyncClient(timeout=5) as client:
        tasks = [_itunes_artist_genres(client, name) for name in artist_names]
        genre_results = await asyncio.gather(*tasks)

    # Build genre counts
    all_genres: list[str] = []
    artist_genres: dict[str, list[str]] = {}
    for name, genres in zip(artist_names, genre_results):
        # Also include genres from the profile itself
        profile_genres = next((a.genres for a in artists if a.name == name), [])
        combined = genres + profile_genres
        artist_genres[name] = combined
        all_genres.extend(combined)

    genre_counter = Counter(all_genres)
    top_genres = genre_counter.most_common(8)

    # Check Fantano overlap
    fantano = FantanoClient()
    fantano_reviewed = []
    for name in artist_names:
        ratings = fantano.get_artist_ratings(name)
        if ratings:
            best = max(ratings, key=lambda r: r.rating)
            fantano_reviewed.append({
                "name": name,
                "best_album": best.album,
                "rating": best.rating,
            })

    # Calculate underground ratio
    # Heuristic: artists NOT on iTunes are more underground
    on_itunes = sum(1 for g in genre_results if g)
    underground_ratio = 1 - (on_itunes / len(artist_names)) if artist_names else 0

    # Find genre clusters (groups of related genres)
    hip_hop_count = sum(c for g, c in genre_counter.items() if "hip" in g.lower() or "rap" in g.lower())
    electronic_count = sum(c for g, c in genre_counter.items() if "electr" in g.lower() or "ambient" in g.lower() or "techno" in g.lower())
    rock_count = sum(c for g, c in genre_counter.items() if "rock" in g.lower() or "metal" in g.lower() or "punk" in g.lower())
    experimental_count = sum(c for g, c in genre_counter.items() if "experiment" in g.lower() or "avant" in g.lower() or "noise" in g.lower())
    other_count = len(all_genres) - hip_hop_count - electronic_count - rock_count - experimental_count

    clusters = []
    if hip_hop_count > 0:
        clusters.append(("hip-hop/rap", hip_hop_count))
    if electronic_count > 0:
        clusters.append(("electronic/ambient", electronic_count))
    if rock_count > 0:
        clusters.append(("rock/metal/punk", rock_count))
    if experimental_count > 0:
        clusters.append(("experimental/avant-garde", experimental_count))
    if other_count > 0:
        clusters.append(("other", other_count))
    clusters.sort(key=lambda x: x[1], reverse=True)

    # Find tensions — artists from very different genre clusters
    tensions = []
    hip_hop_artists = [n for n, g in artist_genres.items() if any("hip" in x.lower() or "rap" in x.lower() for x in g)]
    rock_artists = [n for n, g in artist_genres.items() if any("rock" in x.lower() or "metal" in x.lower() for x in g)]
    electronic_artists = [n for n, g in artist_genres.items() if any("electr" in x.lower() or "ambient" in x.lower() for x in g)]

    if hip_hop_artists and rock_artists:
        tensions.append(f"ranges from {hip_hop_artists[0]} to {rock_artists[0]}")
    if hip_hop_artists and electronic_artists:
        tensions.append(f"bridges {hip_hop_artists[0]} and {electronic_artists[0]}")
    if rock_artists and electronic_artists:
        tensions.append(f"connects {rock_artists[0]} with {electronic_artists[0]}")

    # Defining artists — pick from different clusters to show range
    defining = []
    used_clusters: set[str] = set()
    for name, genres in artist_genres.items():
        if len(defining) >= 5:
            break
        cluster_key = ""
        for g in genres:
            gl = g.lower()
            if "hip" in gl or "rap" in gl:
                cluster_key = "hiphop"
            elif "electr" in gl or "ambient" in gl:
                cluster_key = "electronic"
            elif "rock" in gl or "metal" in gl:
                cluster_key = "rock"
            else:
                cluster_key = "other"
        if cluster_key not in used_clusters or len(defining) < 3:
            defining.append(name)
            if cluster_key:
                used_clusters.add(cluster_key)

    # If we don't have enough defining artists, just pick the first few
    if len(defining) < 3:
        defining = artist_names[:5]

    return {
        "artist_count": len(artist_names),
        "genre_clusters": clusters,
        "top_genres": top_genres,
        "underground_ratio": round(underground_ratio, 2),
        "fantano_reviewed": fantano_reviewed[:5],
        "defining_artists": defining,
        "tensions": tensions,
        "all_artist_names": artist_names,
        "hip_hop_artists": hip_hop_artists[:5],
        "rock_artists": rock_artists[:5],
        "electronic_artists": electronic_artists[:5],
    }
