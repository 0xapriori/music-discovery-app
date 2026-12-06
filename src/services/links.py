"""Listening / buying links for an artist or album.

One place builds these URLs so the Telegram bot and the HTTP API agree.
"""

from __future__ import annotations

from urllib.parse import quote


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
