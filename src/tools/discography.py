"""Tool handler for artist discography lookup.

Uses iTunes Search/Lookup API for the full catalog — one API call, instant,
with track counts, artwork, and Apple Music URLs. No Discogs dependency.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any
from urllib.parse import quote

import httpx

from thefuzz import fuzz

from src.discovery.bandcamp import BandcampClient
from src.discovery.models import BandcampRelease

logger = logging.getLogger(__name__)

_ITUNES_BASE = "https://itunes.apple.com"


async def _find_artist_id(
    client: httpx.AsyncClient, artist_name: str,
) -> tuple[int, str] | None:
    """Search iTunes for an artist, return (artistId, canonicalName) or None."""
    resp = await client.get(f"{_ITUNES_BASE}/search", params={
        "term": artist_name,
        "entity": "musicArtist",
        "limit": 5,
    })
    data = resp.json()
    target = artist_name.lower().strip()
    for r in data.get("results", []):
        name = r.get("artistName", "")
        if name.lower().strip() == target or target in name.lower():
            return r["artistId"], name
    # If no exact match, take first result
    if data.get("results"):
        r = data["results"][0]
        return r["artistId"], r["artistName"]
    return None


async def _fetch_catalog(
    client: httpx.AsyncClient, artist_id: int, artist_name: str,
) -> list[dict]:
    """Fetch all albums by artist ID, deduplicate and classify."""
    resp = await client.get(f"{_ITUNES_BASE}/lookup", params={
        "id": artist_id,
        "entity": "album",
        "limit": 200,
    })
    data = resp.json()

    artist_lower = artist_name.lower()
    seen: dict[str, dict] = {}  # normalized_title -> release dict

    for r in data.get("results", []):
        if r.get("wrapperType") != "collection":
            continue

        name = r.get("collectionName", "")
        result_artist = r.get("artistName", "")
        tracks = r.get("trackCount", 0)
        year = r.get("releaseDate", "")[:4]
        art = r.get("artworkUrl100", "").replace("100x100", "600x600")
        apple_url = r.get("collectionViewUrl", "")

        # Skip if this artist is only featured (not primary)
        if "feat." in name.lower() and artist_lower not in result_artist.lower().split("&")[0].split(",")[0].lower():
            continue

        # Check if this is a featured single from another artist
        if "(feat." in name or "[feat." in name:
            # Only keep if the primary artist matches
            primary = result_artist.split("&")[0].split(",")[0].strip().lower()
            if artist_lower not in primary and primary not in artist_lower:
                continue

        # Normalize title for dedup
        norm = _normalize_title(name)

        # Keep the version with more tracks (prefer the fuller release)
        if norm in seen:
            if tracks <= seen[norm].get("_tracks", 0):
                continue

        # Classify
        name_lower = name.lower()
        is_single = name.endswith("- Single") or tracks <= 3
        is_ep = (name.endswith("- EP") or "- EP" in name
                 or (4 <= tracks <= 6 and not name.endswith("- Single"))
                 or re.search(r"\bep\b", name_lower))  # title contains "EP"

        if "mixtape" in name_lower:
            release_type = "Mixtape"
        elif is_single:
            release_type = "Single"
        elif is_ep:
            release_type = "EP"
        else:
            release_type = "Album"

        # Clean up display title
        display_title = name
        for suffix in [" - Single", " - EP", " (Deluxe)", " (Deluxe Version)",
                       " (Deluxe Edition)", " [Deluxe]"]:
            if display_title.endswith(suffix):
                display_title = display_title[:-len(suffix)]

        spotify_q = quote(f"{artist_name} {display_title}")
        seen[norm] = {
            "title": display_title,
            "year": int(year) if year.isdigit() else 0,
            "type": release_type,
            "apple_music_url": apple_url,
            "spotify_url": f"https://open.spotify.com/search/{spotify_q}",
            "artwork_url": art,
            "_tracks": tracks,
        }

    # Sort by year and return
    releases = sorted(seen.values(), key=lambda x: x.get("year", 9999))

    # Strip internal fields
    for r in releases:
        r.pop("_tracks", None)

    return releases


def _normalize_title(name: str) -> str:
    """Normalize album title for deduplication."""
    s = name.lower().strip()
    # Remove common suffixes
    s = re.sub(r"\s*[\(\[].*?(deluxe|edition|version|remaster|expanded|anniversary|explicit|clean|collector).*?[\)\]]", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*-\s*(single|ep)$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*\(feat\..*?\)", "", s)
    s = re.sub(r"\s*\[feat\..*?\]", "", s)
    # Strip trailing punctuation for matching
    s = s.rstrip(".")
    # Strip only true duplicates: instrumentals, anniversary re-releases
    s = re.sub(r"\s*\+?\s*instrumentals?\s*$", "", s)
    s = re.sub(r"\s*\d+\s*year\s*anniversary.*$", "", s)
    s = re.sub(r"\s*collectors?\s*edition\.?$", "", s)
    return s.strip()


async def _match_bandcamp_albums(
    releases: list[dict],
    bc_albums: list[BandcampRelease],
    artist_url: str,
) -> None:
    """Match iTunes releases to Bandcamp albums. Two-pass:

    1. Fuzzy match against the visible discography grid
    2. For unmatched albums, try constructing the URL directly and verify
       with a HEAD request (catches hidden/unlisted albums)
    """
    # Pass 1: fuzzy match against visible discography
    for rel in releases:
        title = rel["title"]
        best_score = 0
        best_url = None

        for bc in bc_albums:
            score = fuzz.ratio(title.lower(), bc.album_name.lower())
            if score > best_score and score >= 80:
                best_score = score
                best_url = bc.url

        if best_url:
            rel["bandcamp_url"] = best_url

    # Pass 2: for unmatched albums, try direct URL construction + HEAD check
    unmatched = [r for r in releases if "bandcamp_url" not in r and r["type"] in ("Album", "Mixtape", "EP")]
    if not unmatched or not artist_url:
        return

    base = artist_url.rstrip("/")

    async def _check_url(rel: dict) -> None:
        slug = _slugify(rel["title"])
        url = f"{base}/album/{slug}"
        try:
            async with httpx.AsyncClient(
                timeout=5,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0"},
            ) as client:
                resp = await client.head(url)
                if resp.status_code == 200:
                    rel["bandcamp_url"] = url
        except Exception:
            pass

    await asyncio.gather(*[_check_url(r) for r in unmatched])


def _slugify(title: str) -> str:
    """Convert album title to Bandcamp URL slug."""
    s = title.lower().strip()
    s = re.sub(r"[''']", "", s)  # remove apostrophes
    s = re.sub(r"[^a-z0-9\s-]", "", s)  # remove special chars
    s = re.sub(r"\s+", "-", s).strip("-")
    return s


async def get_discography(args: dict[str, Any]) -> str:
    """Look up an artist's full discography. Tries iTunes first, falls back to Bandcamp."""
    artist_name = args.get("artist_name", "").strip()
    if not artist_name:
        return "Missing artist_name parameter."

    releases: list[dict] = []
    canonical_name = artist_name
    bandcamp_url = None

    # 1. Try iTunes
    async with httpx.AsyncClient(timeout=10) as client:
        found = await _find_artist_id(client, artist_name)
        if found:
            artist_id, canonical_name = found
            releases = await _fetch_catalog(client, artist_id, canonical_name)

    # 2. Find Bandcamp artist page
    bandcamp = BandcampClient(requests_per_second=2.0)
    try:
        bandcamp_url = await bandcamp.find_artist_url(artist_name)

        if bandcamp_url:
            artist_page = await bandcamp.get_artist_page(bandcamp_url)

            if releases:
                # iTunes had results — match Bandcamp URLs to them
                if artist_page and artist_page.albums:
                    await _match_bandcamp_albums(releases, artist_page.albums, bandcamp_url)
                else:
                    await _match_bandcamp_albums(releases, [], bandcamp_url)
            elif artist_page and artist_page.albums:
                # iTunes had nothing — build discography from Bandcamp
                canonical_name = artist_page.name or artist_name
                for album in artist_page.albums:
                    if not album.album_name or "/track/" in album.url:
                        continue
                    q = quote(f"{canonical_name} {album.album_name}")
                    releases.append({
                        "title": album.album_name,
                        "year": 0,
                        "type": "Album",
                        "bandcamp_url": album.url,
                        "apple_music_url": f"https://music.apple.com/search?term={q}",
                        "spotify_url": f"https://open.spotify.com/search/{q}",
                    })
    except Exception:
        logger.exception("Bandcamp lookup failed for %r", artist_name)
    finally:
        await bandcamp.close()

    if not releases:
        return f"Could not find '{artist_name}' on Apple Music or Bandcamp."

    result = {
        "artist_name": canonical_name,
        "releases": releases,
    }
    if bandcamp_url:
        result["bandcamp_url"] = bandcamp_url

    # Log summary
    type_counts = {}
    for r in releases:
        type_counts[r["type"]] = type_counts.get(r["type"], 0) + 1
    logger.info("Discography for %r: %s", canonical_name, type_counts)

    return json.dumps(result, indent=2)
