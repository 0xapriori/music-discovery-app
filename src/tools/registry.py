"""Tool registry — defines tool schemas and maps names to handlers."""

from __future__ import annotations

from typing import Any, Callable

from .aliases import lookup_artist_aliases
from .discography import get_discography
from .recommendations import save_recommendations_md

# ---------------------------------------------------------------------------
# Shared JSON Schema fragments
# ---------------------------------------------------------------------------

_ARTIST_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "genres": {"type": "array", "items": {"type": "string"}},
        "reasons_liked": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["name"],
}

_DIMENSION_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "score": {"type": "number"},
        "description": {"type": "string"},
    },
    "required": ["name", "score"],
}

_RECOMMENDATION_SCHEMA = {
    "type": "object",
    "properties": {
        "artist_name": {"type": "string"},
        "headline": {"type": "string"},
        "score": {"type": "number"},
        "why_youll_love_it": {"type": "string"},
        "start_with_album": {"type": "string"},
        "start_with_tracks": {"type": "array", "items": {"type": "string"}},
        "bandcamp_url": {"type": "string"},
    },
    "required": ["artist_name"],
}

# ---------------------------------------------------------------------------
# Tool definitions (JSON Schema format, used by both Gemini and Anthropic)
# ---------------------------------------------------------------------------

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "save_recommendations_md",
        "description": (
            "Save the current round of music recommendations to a markdown file."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "user_id": {"type": "string"},
                "recommendations": {"type": "array", "items": _RECOMMENDATION_SCHEMA},
                "session_summary": {"type": "string"},
            },
            "required": ["user_id", "recommendations", "session_summary"],
        },
    },
    {
        "name": "discover_artists",
        "description": (
            "Find new artists for the user. Searches similar-artist data (Deezer, "
            "ListenBrainz) and Discogs styles and label rosters, steered by the "
            "user's saved taste profile, which the application adds automatically. "
            "Returns a balanced slate of about 8 candidates. Each has a `tier` "
            "(established, mid, deep_cut or unknown, from its Deezer fan count), "
            "`similar_to` (which of the user's artists led to it) and, when "
            "available, `albums` (real album titles)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "seed_artists": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Artists this request is about, up to 3. For 'more like billy woods' "
                        "pass ['billy woods']; for 'something like Yeezus' pass ['Kanye West']. "
                        "Leave empty for an open request — the application then seeds the "
                        "search from the user's profile."
                    ),
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Genre tags describing the sound wanted (e.g. 'experimental', 'noise-rock', 'ambient')",
                },
                "styles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Discogs styles to search (e.g. 'Boom Bap', 'Drone', 'Math Rock', 'Shoegaze'). Pass 2-4; they widen the pool beyond similar artists.",
                },
                "known_artist_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Artists the user already knows — these will be filtered out",
                },
            },
            "required": ["tags"],
        },
    },
    {
        "name": "get_discography",
        "description": (
            "Look up an artist's full discography from Discogs. Returns every release "
            "(albums, EPs, mixtapes, singles, compilations) sorted by year, with label info, "
            "Apple Music links, album artwork, and Bandcamp links. Use this when a user "
            "asks about a specific artist's catalog or discography."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "artist_name": {
                    "type": "string",
                    "description": "The artist name to look up",
                },
                "include_features": {
                    "type": "boolean",
                    "description": "Include releases where the artist is featured/producer (default false)",
                },
            },
            "required": ["artist_name"],
        },
    },
    {
        "name": "lookup_artist_aliases",
        "description": (
            "Look up an artist's aliases, alter egos, and collaborative projects "
            "from Wikipedia. Call this BEFORE get_discography so you can also fetch "
            "releases under other names. For example, MF DOOM also released as "
            "Madvillain, Viktor Vaughn, King Geedorah, etc."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "artist_name": {
                    "type": "string",
                    "description": "The artist name to look up aliases for",
                },
            },
            "required": ["artist_name"],
        },
    },
]

# ---------------------------------------------------------------------------
# Handler mapping — tool name → async callable(args: dict) -> result
# Note: discover_artists handler is added dynamically by the orchestrator
# since it needs the DiscoveryEngine instance.
# ---------------------------------------------------------------------------

TOOL_HANDLERS: dict[str, Callable] = {
    "save_recommendations_md": save_recommendations_md,
    "get_discography": get_discography,
    "lookup_artist_aliases": lookup_artist_aliases,
}
