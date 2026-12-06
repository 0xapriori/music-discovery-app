"""Wikipedia discography parser — fast, structured release data."""

from __future__ import annotations

import logging
import re

import httpx

logger = logging.getLogger(__name__)

_API = "https://en.wikipedia.org/w/api.php"
_HEADERS = {
    "User-Agent": "MusicDiscoveryBot/0.1 (https://github.com/apriori0x; apriori0x@proton.me) python-httpx",
    "Accept": "application/json",
}

# Sections we care about and their release type mapping
_SECTION_TYPES = {
    "studio albums": "Album",
    "studio album": "Album",
    "albums": "Album",
    "collaborative projects": "Album",
    "collaborative albums": "Album",
    "mixtapes": "Mixtape",
    "mixtape": "Mixtape",
    "extended plays": "EP",
    "eps": "EP",
    "compilations": "Compilation",
    "compilation albums": "Compilation",
    "singles": "Single",
    "as lead artist": "Single",
    "visual albums": "Visual Album",
    "live albums": "Live Album",
    "demo albums": "Demo",
    "demos": "Demo",
}

# Sections to skip entirely
_SKIP_SECTIONS = {
    "as featured artist", "guest appearances", "music videos",
    "production credits", "notes", "references", "other charted songs",
    "see also", "external links", "songwriting credits",
}


async def get_discography_from_wikipedia(artist_name: str) -> dict | None:
    """Fetch an artist's discography from Wikipedia.

    Tries "{Artist} discography" page first, falls back to the main artist page,
    then tries a Wikipedia search if direct page lookups fail.
    Returns a dict with artist_name and releases list, or None if not found.
    """
    # Try discography page first, then main page
    for page_title in [f"{artist_name} discography", artist_name]:
        wikitext = await _fetch_wikitext(page_title)
        if wikitext and _looks_like_discography(wikitext):
            releases = _parse_discography(wikitext)
            if releases:
                return {
                    "artist_name": artist_name,
                    "source": "wikipedia",
                    "releases": releases,
                }

    # Fallback: search Wikipedia for the discography page
    search_title = await _search_wikipedia(f"{artist_name} discography")
    if search_title:
        wikitext = await _fetch_wikitext(search_title)
        if wikitext:
            # Check for disambiguation page (links to separate albums/singles pages)
            if "may refer to" in wikitext or "{{set index}}" in wikitext:
                return await _handle_split_discography(artist_name, wikitext)
            if _looks_like_discography(wikitext):
                releases = _parse_discography(wikitext)
                if releases:
                    return {
                        "artist_name": artist_name,
                        "source": "wikipedia",
                        "releases": releases,
                    }

    return None


async def _handle_split_discography(artist_name: str, wikitext: str) -> dict | None:
    """Handle disambiguation pages that split albums and singles into separate pages."""
    import re
    # Find all linked pages
    links = re.findall(r"\[\[([^\]|]+?)(?:\|[^\]]+?)?\]\]", wikitext)
    all_releases: list[dict] = []

    for link in links:
        link_lower = link.lower()
        if any(x in link_lower for x in ["album", "single", "mixtape", "ep", "discography"]):
            sub_wikitext = await _fetch_wikitext(link)
            if sub_wikitext and _looks_like_discography(sub_wikitext):
                releases = _parse_discography(sub_wikitext)
                all_releases.extend(releases)

    if all_releases:
        # Deduplicate
        seen = set()
        deduped = []
        for r in all_releases:
            key = r["title"].lower()
            if key not in seen:
                seen.add(key)
                deduped.append(r)
        deduped.sort(key=lambda r: r.get("year", 9999))
        return {
            "artist_name": artist_name,
            "source": "wikipedia",
            "releases": deduped,
        }

    return None


async def _search_wikipedia(query: str) -> str | None:
    """Search Wikipedia and return the first matching page title."""
    async with httpx.AsyncClient(timeout=10, headers=_HEADERS) as client:
        params = {
            "action": "opensearch",
            "search": query,
            "limit": 3,
            "format": "json",
        }
        try:
            resp = await client.get(_API, params=params)
            data = resp.json()
            if len(data) >= 2 and data[1]:
                return data[1][0]
        except Exception:
            logger.debug("Wikipedia search failed for %r", query)
    return None


async def _fetch_wikitext(page_title: str) -> str | None:
    """Fetch wikitext for a page, following redirects."""
    async with httpx.AsyncClient(timeout=10, headers=_HEADERS) as client:
        params = {
            "action": "parse",
            "page": page_title,
            "format": "json",
            "prop": "wikitext",
            "redirects": "1",
        }
        try:
            resp = await client.get(_API, params=params)
            data = resp.json()
            if "parse" in data:
                return data["parse"]["wikitext"]["*"]
        except Exception:
            logger.debug("Wikipedia fetch failed for %r", page_title)
    return None


def _looks_like_discography(wikitext: str) -> bool:
    """Check if the wikitext contains discography content."""
    lower = wikitext.lower()
    return (
        "wikitable" in lower
        and ("album" in lower or "discography" in lower or "released" in lower)
    )


def _parse_discography(wikitext: str) -> list[dict]:
    """Parse wikitext into a list of releases."""
    releases: list[dict] = []
    seen_titles: set[str] = set()

    # Split into sections
    sections = re.split(r'\n(={2,3})\s*([^=]+?)\s*\1\n', wikitext)

    current_type = "Album"  # default

    for i, chunk in enumerate(sections):
        # Check if this is a section header
        if i > 0 and i % 3 == 2:
            section_name = chunk.strip().lower()
            if section_name in _SKIP_SECTIONS:
                current_type = "__skip__"
                continue
            current_type = _SECTION_TYPES.get(section_name, current_type)
            continue

        if current_type == "__skip__":
            continue

        # Extract only content inside wikitables — ignore prose text
        tables = re.findall(r'\{\|[^\n]*wikitable.*?\|\}', chunk, re.DOTALL)
        if not tables:
            continue

        for table in tables:
            rows = table.split("|-")
            for row in rows:
                parsed = _parse_row(row, current_type)
                if parsed and parsed["title"].lower() not in seen_titles:
                    seen_titles.add(parsed["title"].lower())
                    releases.append(parsed)

    # Sort by year
    releases.sort(key=lambda r: r.get("year", 9999))
    return releases


def _clean_title(raw: str) -> str:
    """Clean wiki markup from a title string."""
    # Handle [[Page|Display]] -> Display, [[Page]] -> Page
    cleaned = re.sub(r"\[\[([^\]|]*?\|)?([^\]]+)\]\]", r"\2", raw)
    # Remove remaining markup
    cleaned = re.sub(r"'{2,3}", "", cleaned)
    return cleaned.strip()


def _parse_row(row: str, release_type: str) -> dict | None:
    """Parse a single wikitable row into a release dict."""
    # Must have scope="row" to be an actual data row (not header)
    if 'scope="row"' not in row and "scope='row'" not in row:
        # Only parse non-scope rows if they have clear release data indicators
        if "Released" not in row and "released" not in row:
            return None

    # Look for title in scope="row" pattern first: ! scope="row" | ''[[Title]]''
    title_match = re.search(
        r"scope=[\"']row[\"'][^|]*\|\s*'{0,3}\[?\[?'*([^'|\]\n]+(?:\|([^'|\]\n]+))?)",
        row,
    )

    if not title_match:
        # Fallback: ''[[Title]]'' or ''Title''
        title_match = re.search(
            r"''\[\[([^\]|]+?)(?:\|([^\]]+?))?\]\]''|''([^']{2,}?)''",
            row,
        )

    if not title_match:
        return None

    # Pick the display name (group 2) if available, else group 1, else group 3
    groups = title_match.groups()
    title = next((g for g in reversed(groups) if g), None)
    if not title:
        return None

    title = _clean_title(title)

    if not title or len(title) < 2:
        return None

    # Skip metadata/header-like entries
    skip_words = {
        "title", "year", "album", "single", "ref", "—", "ep",
        "mixtape", "extended play", "visual album", "studio album",
        "compilation", "single (music)", "non-album single",
    }
    if title.lower() in skip_words:
        return None

    # Skip entries that look like artist names used as featured credits
    # (they show up in singles sections as "feat. Artist")
    # These typically don't have "Released:" in them
    if release_type == "Single" and "Released" not in row and "released" not in row:
        # Could be a featured artist name rather than a song title
        # Only skip if no year found nearby
        if not re.search(r"\b(19|20)\d{2}\b", row):
            return None

    # Skip entries that are chart names, Billboard references, or citation junk
    junk_patterns = [
        "billboard", "chart", "#cover", "(musician)", "title=", "url=",
        "last1=", "first1=", "cite web", "cite magazine", "stereogum",
        "pitchfork", "apple music", "tidal", "access-date",
    ]
    if any(x in title.lower() for x in junk_patterns):
        return None

    # Skip titles with unresolved wiki markup
    if title.startswith(("(with", "(feat", "{{", "<")):
        return None

    # Extract year — try "Released:" first (in full row), then bare year in cleaned text
    # Strip refs only for the bare-year fallback to avoid grabbing access-dates
    year = 0
    year_match = re.search(r"(?:Released|released)[:\s]*[^<\n]*?(\d{4})", row)
    if not year_match:
        row_clean = re.sub(r"<ref[^>]*>.*?</ref>", "", row, flags=re.DOTALL)
        row_clean = re.sub(r"<ref[^/]*/>", "", row_clean)
        row_clean = re.sub(r"\{\{cite[^}]*\}\}", "", row_clean, flags=re.IGNORECASE)
        year_match = re.search(r"\b((?:19|20)\d{2})\b", row_clean)
    if year_match:
        year = int(year_match.group(1))

    # Extract label
    label = ""
    label_match = re.search(r"(?:Label|label)[:\s]*\[\[([^\]|]+)", row)
    if not label_match:
        label_match = re.search(r"(?:Label|label)[:\s]*([^\n*<\[]+)", row)
    if label_match:
        label = label_match.group(1).strip().rstrip(",")
        label = re.sub(r"\[|\]", "", label).strip()

    return {
        "title": title,
        "year": year,
        "type": release_type,
        "label": label,
    }
