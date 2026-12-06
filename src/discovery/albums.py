"""Clean studio-album lists from MusicBrainz / ListenBrainz release-group data.

Two inputs:
- MusicBrainz release-group browse JSON (``/ws/2/release-group?artist=MBID``):
  each group has ``primary-type`` and ``secondary-types``, so compilations,
  live albums, soundtracks, remixes, demos etc. are dropped by type.
- ListenBrainz ``top-release-groups-for-artist`` JSON (token endpoint): each
  row has ``release_group.type`` (primary type) but no secondary types, so
  title heuristics stand in for them.

Both paths also collapse reissues ("(Remastered 2004)", "[Deluxe Edition]")
onto the original title and de-duplicate.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

COVER_ART_URL = "https://coverartarchive.org/release-group/{rgid}/front-500"


@dataclass
class Album:
    title: str
    year: str  # "" when unknown
    release_group_mbid: str | None = None
    listens: int | None = None  # only from the popularity endpoint

    def label(self) -> str:
        return f"{self.title} ({self.year})" if self.year else self.title

    @property
    def cover_url(self) -> str | None:
        """Cover Art Archive front cover (500 px). Not checked for existence."""
        if not self.release_group_mbid:
            return None
        return COVER_ART_URL.format(rgid=self.release_group_mbid)


# Titles that are not a plain studio album (used where type data is missing).
_EXCLUDE_PATTERNS = [
    # compilations
    r"\bbest of\b", r"\bgreatest hits\b", r"\bhits\b", r"\banthology\b",
    r"\bcollection\b", r"\bessential\b", r"\bthe very best\b", r"\bsingles\b",
    r"\brarities\b", r"\bb-sides\b", r"\bretrospective\b", r"\bcompilation\b",
    r"\bthe complete\b", r"\bgold\b$", r"\b(19|20)\d\d\s*[-~–—]\s*(19|20)\d\d\b",
    r"\bremixes\b", r"\bremixed\b",
    # live recordings
    r"\blive (at|in|from|on|@)\b", r"[(\[\-–:]\s*live\b", r"\blive\s*[)\]]",
    r"\blive$", r"\bin concert\b", r"\bunplugged\b", r"\bsessions?\b",
    # soundtracks / cast recordings
    r"\bsoundtracks?\b", r"\bo\.?s\.?t\.?\b", r"\boriginal score\b",
    r"\bmotion picture\b", r"\bmusic from (the|and inspired)\b", r"\bcast recording\b",
    r"\boriginal (broadway|london|cast)\b", r"\bthe musical\b",
    # multi-artist / charity records
    r"&\s*friends\b", r"\band friends\b", r"\btogether for\b", r"\bbenefit\b",
    r"\bcharity\b", r"\btribute to\b", r"\bvarious artists\b",
]
_EXCLUDE_RE = re.compile("|".join(_EXCLUDE_PATTERNS), re.IGNORECASE)

# Edition markers: parenthesised / bracketed / dashed suffixes that mark a
# reissue of a studio album. Stripped to recover the original title.
_EDITION_WORDS = (
    r"remaster(ed)?|deluxe|expanded|anniversary|reissue|edition|bonus tracks?|"
    r"special|collector'?s|legacy|super|mono|stereo|re-?mix(ed)?"
)
_EDITION_SUFFIX_RE = re.compile(
    rf"\s*[(\[][^)\]]*\b({_EDITION_WORDS})\b[^)\]]*[)\]]", re.IGNORECASE
)
_EDITION_DASH_RE = re.compile(
    rf"\s+[-–—]\s+[^-–—]*\b({_EDITION_WORDS})\b.*$", re.IGNORECASE
)


def looks_like_non_studio(title: str) -> bool:
    return bool(_EXCLUDE_RE.search(title))


def base_title(title: str) -> tuple[str, bool]:
    """Strip edition suffixes. Returns (clean title, was it an edition)."""
    title = title.strip()
    clean = _EDITION_SUFFIX_RE.sub("", title)
    clean = _EDITION_DASH_RE.sub("", clean).strip()
    return (clean or title), clean != title


def _dedupe(albums: list[Album]) -> list[Album]:
    """Keep the first album per base title (input order = preference order)."""
    out: list[Album] = []
    seen: set[str] = set()
    for a in albums:
        clean, _ = base_title(a.title)
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        a.title = clean
        out.append(a)
    return out


def albums_from_release_groups(data: dict, limit: int = 10) -> list[Album]:
    """Studio albums from a MusicBrainz release-group browse, oldest first.

    Keeps primary type "Album" with no secondary types. Groups without a date
    go last. Falls back to title heuristics only if the type data is absent.
    """
    groups = data.get("release-groups") or []
    kept: list[tuple[str, Album]] = []
    for rg in groups:
        title = (rg.get("title") or "").strip()
        if not title:
            continue
        if "primary-type" not in rg:  # no type data: judge by title
            if looks_like_non_studio(title):
                continue
        elif rg.get("primary-type") != "Album" or rg.get("secondary-types"):
            continue
        date = (rg.get("first-release-date") or "").strip()
        kept.append((date, Album(title=title, year=date[:4], release_group_mbid=rg.get("id"))))
    kept.sort(key=lambda item: (item[0] == "", item[0]))  # dated first, oldest first
    return _dedupe([a for _, a in kept])[:limit]


def albums_from_top_release_groups(rows: list, limit: int = 10, artist_mbid: str | None = None) -> list[Album]:
    """Studio albums from ListenBrainz top-release-groups-for-artist, most-listened first.

    That endpoint carries only the primary type, so compilations / live /
    soundtrack records are caught by title heuristics instead.
    """
    kept: list[Album] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        rg = row.get("release_group") or {}
        title = (rg.get("name") or "").strip()
        if not title or rg.get("type") != "Album":
            continue
        if rg.get("secondary_types"):  # in case the API starts sending them
            continue
        if looks_like_non_studio(title):
            continue
        if artist_mbid:
            # The list includes records the artist only guests on; keep those
            # where they are the first credited artist.
            credited = ((row.get("artist") or {}).get("artists") or [])
            if credited and credited[0].get("artist_mbid") != artist_mbid:
                continue
        date = (rg.get("date") or "").strip()
        kept.append(
            Album(
                title=title,
                year=date[:4],
                release_group_mbid=row.get("release_group_mbid"),
                listens=row.get("total_listen_count"),
            )
        )
    kept.sort(key=lambda a: a.listens or 0, reverse=True)
    return _dedupe(kept)[:limit]
