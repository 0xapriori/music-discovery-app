"""Import playlists from Apple Music, Spotify, and Bandcamp collections.

Extracts artist names and metadata from user-provided URLs to seed
the taste profile without requiring a manual conversation.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)


@dataclass
class ImportedArtist:
    """An artist extracted from an imported playlist/collection."""

    name: str
    genres: list[str] = field(default_factory=list)
    source: str = ""  # "spotify", "apple_music", "bandcamp"


@dataclass
class PlaylistImportResult:
    """Result of importing a playlist or collection."""

    source: str  # "spotify", "apple_music", "bandcamp"
    playlist_name: str = ""
    artists: list[ImportedArtist] = field(default_factory=list)
    error: str | None = None


def detect_url_type(url: str) -> str | None:
    """Detect whether a URL is Spotify, Apple Music, or Bandcamp."""
    url = url.strip()
    if "open.spotify.com/playlist" in url or "spotify.com/playlist" in url:
        return "spotify"
    if "open.spotify.com/user" in url or "spotify.com/user" in url:
        return "spotify_profile"
    if "music.apple.com" in url:
        return "apple_music"
    if "bandcamp.com" in url and urlparse(url).path.strip("/"):
        return "bandcamp"
    return None


# ---------------------------------------------------------------------------
# Spotify
# ---------------------------------------------------------------------------


async def import_spotify_playlist(url: str) -> PlaylistImportResult:
    """Import a Spotify playlist by scraping the embed page.

    No API key or user auth needed — the embed page has track data
    in __NEXT_DATA__ for SEO/SSR purposes.
    """
    # Extract playlist ID
    playlist_id = None
    if "playlist/" in url:
        playlist_id = url.split("playlist/")[1].split("?")[0].split("/")[0]
    elif "playlist:" in url:
        playlist_id = url.split("playlist:")[1].split("?")[0]

    if not playlist_id:
        return PlaylistImportResult(source="spotify", error="Could not parse Spotify playlist URL.")

    try:
        embed_url = f"https://open.spotify.com/embed/playlist/{playlist_id}"
        async with httpx.AsyncClient(follow_redirects=True, timeout=15) as client:
            resp = await client.get(embed_url, headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()

        import json

        nd_match = re.search(
            r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>',
            resp.text, re.DOTALL,
        )
        if not nd_match:
            return PlaylistImportResult(
                source="spotify",
                error="Could not read playlist data. The playlist may be private.",
            )

        data = json.loads(nd_match.group(1))
        try:
            entity = data["props"]["pageProps"]["state"]["data"]["entity"]
        except KeyError:
            return PlaylistImportResult(
                source="spotify",
                error="Could not read playlist data. The playlist may be private or the link may be invalid.",
            )

        playlist_name = entity.get("title", "Spotify Playlist")
        tracks = entity.get("trackList", [])

        if not tracks:
            return PlaylistImportResult(
                source="spotify",
                playlist_name=playlist_name,
                error="Playlist is empty or private.",
            )

        # Extract unique artists from track subtitles
        # subtitle format: "Artist1,\xa0Artist2"
        seen: set[str] = set()
        artists: list[ImportedArtist] = []
        for t in tracks:
            subtitle = t.get("subtitle", "")
            for artist_name in re.split(r"[,\xa0]+", subtitle):
                name = artist_name.strip()
                if name and name.lower() not in seen:
                    seen.add(name.lower())
                    artists.append(ImportedArtist(name=name, source="spotify"))

        return PlaylistImportResult(
            source="spotify",
            playlist_name=playlist_name,
            artists=artists,
        )

    except Exception as e:
        logger.exception("Spotify import failed")
        return PlaylistImportResult(source="spotify", error=str(e))


async def import_spotify_profile(url: str) -> PlaylistImportResult:
    """Import from a Spotify user profile by scraping their public playlists.

    Chain: profile page → extract playlist IDs → embed trick for each → artists.
    Only works for public playlists.
    """
    # Extract user ID
    user_id_match = re.search(r"user/([a-zA-Z0-9]+)", url)
    if not user_id_match:
        return PlaylistImportResult(source="spotify", error="Could not parse Spotify user ID.")

    spotify_user_id = user_id_match.group(1)

    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=15) as client:
            # Step 1: Get playlist IDs from profile page
            resp = await client.get(
                f"https://open.spotify.com/user/{spotify_user_id}",
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"},
            )
            resp.raise_for_status()

            playlist_ids = re.findall(r"/playlist/([a-zA-Z0-9]{22})", resp.text)
            if not playlist_ids:
                return PlaylistImportResult(
                    source="spotify",
                    error="No public playlists found on this profile. Make sure playlists are set to public.",
                )

            # Step 2: For each playlist, use embed trick to get tracks
            import json

            seen: set[str] = set()
            artists: list[ImportedArtist] = []
            playlist_names: list[str] = []

            for pid in playlist_ids:
                embed_url = f"https://open.spotify.com/embed/playlist/{pid}"
                try:
                    embed_resp = await client.get(embed_url, headers={"User-Agent": "Mozilla/5.0"})
                    nd_match = re.search(
                        r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>',
                        embed_resp.text, re.DOTALL,
                    )
                    if not nd_match:
                        continue

                    data = json.loads(nd_match.group(1))
                    entity = data["props"]["pageProps"]["state"]["data"]["entity"]
                    playlist_names.append(entity.get("title", ""))

                    for t in entity.get("trackList", []):
                        subtitle = t.get("subtitle", "")
                        for artist_name in re.split(r"[,\xa0]+", subtitle):
                            name = artist_name.strip()
                            if name and name.lower() not in seen:
                                seen.add(name.lower())
                                artists.append(ImportedArtist(name=name, source="spotify"))
                except Exception:
                    continue

            if not artists:
                return PlaylistImportResult(
                    source="spotify",
                    error="Could not extract artists from public playlists. They may be empty or private.",
                )

            label = ", ".join(n for n in playlist_names if n)[:100] or "Spotify profile"
            return PlaylistImportResult(
                source="spotify",
                playlist_name=f"{label} ({len(playlist_ids)} playlists)",
                artists=artists,
            )

    except Exception as e:
        logger.exception("Spotify profile import failed")
        return PlaylistImportResult(source="spotify", error=str(e))


# ---------------------------------------------------------------------------
# Apple Music
# ---------------------------------------------------------------------------


async def import_apple_music_playlist(url: str) -> PlaylistImportResult:
    """Import an Apple Music playlist URL by scraping the page."""
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=20) as client:
            resp = await client.get(url, headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
            })
            resp.raise_for_status()
            html = resp.text

        import json
        from selectolax.parser import HTMLParser

        tree = HTMLParser(html)

        # Get playlist name from JSON-LD or og:title
        playlist_name = "Apple Music Playlist"
        ld_matches = re.findall(
            r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            html, re.DOTALL,
        )
        for ld_text in ld_matches:
            try:
                ld = json.loads(ld_text)
                if isinstance(ld, dict) and ld.get("name"):
                    playlist_name = ld["name"]
                    break
            except json.JSONDecodeError:
                continue

        if playlist_name == "Apple Music Playlist":
            og = tree.css_first('meta[property="og:title"]')
            if og:
                playlist_name = og.attributes.get("content", playlist_name)

        # Extract artists from <a> tags linking to /artist/ pages
        seen: set[str] = set()
        artists: list[ImportedArtist] = []

        for a in tree.css("a"):
            href = a.attributes.get("href", "")
            if "/artist/" not in href:
                continue
            name = a.text(strip=True)
            # Filter out junk (CSS, empty, too short, contains braces)
            if not name or len(name) < 2 or "{" in name or ";" in name:
                continue
            if name.lower() not in seen:
                seen.add(name.lower())
                artists.append(ImportedArtist(name=name, source="apple_music"))

        if not artists:
            return PlaylistImportResult(
                source="apple_music",
                playlist_name=playlist_name,
                error="Could not extract artists from this Apple Music URL. Make sure it's a public playlist link.",
            )

        return PlaylistImportResult(
            source="apple_music",
            playlist_name=playlist_name,
            artists=artists,
        )

    except Exception as e:
        logger.exception("Apple Music import failed")
        return PlaylistImportResult(source="apple_music", error=str(e))


# ---------------------------------------------------------------------------
# Bandcamp Collection
# ---------------------------------------------------------------------------


async def import_bandcamp_collection(url: str) -> PlaylistImportResult:
    """Import a Bandcamp fan collection page (what they've purchased/supported)."""
    # Fan page URL: https://bandcamp.com/username
    from .bandcamp import BandcampClient

    # Extract username from URL
    parsed = urlparse(url)
    username = parsed.path.strip("/").split("/")[0] if parsed.path else ""

    if not username:
        return PlaylistImportResult(source="bandcamp", error="Could not parse Bandcamp username from URL.")

    fan_url = f"https://bandcamp.com/{username}"

    try:
        async with BandcampClient(requests_per_second=2) as bc:
            # Fetch the fan page
            resp = await bc._get(fan_url)
            html = resp.text

        from selectolax.parser import HTMLParser
        tree = HTMLParser(html)

        # Fan collection items are in the collection grid
        seen: set[str] = set()
        artists: list[ImportedArtist] = []

        # Look for collection items
        for item in tree.css(".collection-item-container"):
            artist_el = item.css_first(".collection-item-artist")
            if artist_el:
                # Format is usually "by Artist Name"
                text = artist_el.text(strip=True)
                name = re.sub(r"^by\s+", "", text, flags=re.IGNORECASE).strip()
                if name and name.lower() not in seen:
                    seen.add(name.lower())
                    artists.append(ImportedArtist(name=name, source="bandcamp"))

        # Fallback: try the fan page data blob
        if not artists:
            import json
            data_match = re.search(r'data-blob="([^"]+)"', html)
            if data_match:
                import html as html_mod
                try:
                    blob = json.loads(html_mod.unescape(data_match.group(1)))
                    for item in blob.get("item_cache", {}).get("collection", {}).values():
                        name = item.get("band_name", "")
                        if name and name.lower() not in seen:
                            seen.add(name.lower())
                            artists.append(ImportedArtist(name=name, source="bandcamp"))
                except (json.JSONDecodeError, ValueError):
                    pass

        if not artists:
            return PlaylistImportResult(
                source="bandcamp",
                error=f"Could not find any collection items for '{username}'. Make sure the profile is public.",
            )

        return PlaylistImportResult(
            source="bandcamp",
            playlist_name=f"{username}'s Bandcamp collection",
            artists=artists,
        )

    except Exception as e:
        logger.exception("Bandcamp collection import failed")
        return PlaylistImportResult(source="bandcamp", error=str(e))


# ---------------------------------------------------------------------------
# Unified import
# ---------------------------------------------------------------------------


async def import_from_url(url: str) -> PlaylistImportResult:
    """Auto-detect URL type and import."""
    url_type = detect_url_type(url)

    if url_type == "spotify":
        return await import_spotify_playlist(url)
    elif url_type == "spotify_profile":
        return await import_spotify_profile(url)
    elif url_type == "apple_music":
        return await import_apple_music_playlist(url)
    elif url_type == "bandcamp":
        return await import_bandcamp_collection(url)
    else:
        return PlaylistImportResult(
            source="unknown",
            error="Unrecognized URL. Send a Spotify, Apple Music, or Bandcamp link.",
        )
