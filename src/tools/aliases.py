"""Look up artist aliases from Wikipedia."""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_API = "https://en.wikipedia.org/w/api.php"
_HEADERS = {
    "User-Agent": "MusicDiscoveryBot/0.1 (https://github.com/apriori0x; apriori0x@proton.me) python-httpx",
    "Accept": "application/json",
}


async def lookup_artist_aliases(args: dict[str, Any]) -> str:
    """Look up an artist's aliases and collaborative projects from Wikipedia.

    Returns a list of other names the artist has released music under,
    so get_discography can be called for each one.
    """
    artist_name = args.get("artist_name", "").strip()
    if not artist_name:
        return "Missing artist_name parameter."

    async with httpx.AsyncClient(timeout=10, headers=_HEADERS) as client:
        # Search Wikipedia for the artist
        search_resp = await client.get(_API, params={
            "action": "opensearch",
            "search": f"{artist_name} rapper OR musician OR singer OR band",
            "limit": 3,
            "format": "json",
        })
        search_data = search_resp.json()
        if not search_data or len(search_data) < 2 or not search_data[1]:
            # Try without qualifiers
            search_resp = await client.get(_API, params={
                "action": "opensearch",
                "search": artist_name,
                "limit": 3,
                "format": "json",
            })
            search_data = search_resp.json()
            if not search_data or len(search_data) < 2 or not search_data[1]:
                return f"No Wikipedia page found for '{artist_name}'."

        page_title = search_data[1][0]

        # Fetch the intro section (section 0 = infobox + intro)
        parse_resp = await client.get(_API, params={
            "action": "parse",
            "page": page_title,
            "format": "json",
            "prop": "wikitext",
            "redirects": "1",
            "section": "0",
        })
        parse_data = parse_resp.json()
        if "parse" not in parse_data:
            return f"Could not fetch Wikipedia page for '{artist_name}'."

        wikitext = parse_data["parse"]["wikitext"]["*"]

    # Pre-clean: strip refs, citations, HTML comments before parsing
    wikitext = re.sub(r"<!--.*?-->", "", wikitext, flags=re.DOTALL)
    wikitext = re.sub(r"<ref[^>]*>.*?</ref>", "", wikitext, flags=re.DOTALL)
    wikitext = re.sub(r"<ref[^/]*/>", "", wikitext)
    wikitext = re.sub(r"\{\{[Cc]ite[^}]*\}\}", "", wikitext)
    wikitext = re.sub(r"\{\{[Ee]fn[^}]*\}\}", "", wikitext)

    aliases = set()

    # Extract from infobox alias field: | alias = {{hlist|Name1|Name2|...}}
    alias_match = re.search(r"alias\s*=\s*\{\{(?:hlist|flatlist)\|([^}]+)\}\}", wikitext, re.IGNORECASE)
    if alias_match:
        for name in alias_match.group(1).split("|"):
            name = name.strip()
            name = re.sub(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]", r"\1", name)  # clean [[links]]
            if name and len(name) > 1 and name.lower() != artist_name.lower():
                aliases.add(name)

    # Extract from past_member_of / associated_acts
    for field in ["past_member_of", "associated_acts", "member_of", "current_member_of"]:
        field_match = re.search(rf"{field}\s*=\s*\{{{{(?:hlist|flatlist|flat list)\s*\|([^}}]+)\}}}}", wikitext, re.IGNORECASE)
        if not field_match:
            field_match = re.search(rf"{field}\s*=\s*([^\n|]+)", wikitext, re.IGNORECASE)
        if field_match:
            text = field_match.group(1)
            # Extract names from [[Link|Name]] or [[Name]] or plain text
            links = re.findall(r"\[\[([^\]|]+?)(?:\|[^\]]+?)?\]\]", text)
            for name in links:
                name = name.strip()
                if name and len(name) > 1 and name.lower() != artist_name.lower():
                    aliases.add(name)

    # Extract "also known as" from prose
    aka_matches = re.findall(
        r"(?:also known as|also performs? as|under the (?:alias|name|moniker|pseudonym)s?)\s+([^.,;]+)",
        wikitext, re.IGNORECASE,
    )
    for match in aka_matches:
        # Clean wiki markup
        name = re.sub(r"\[\[([^\]|]+?)(?:\|[^\]]+?)?\]\]", r"\1", match).strip()
        if name and len(name) > 1 and len(name) < 50 and name.lower() != artist_name.lower():
            aliases.add(name)

    if not aliases:
        return f"No aliases found for '{artist_name}'. They likely only release under this name."

    # Clean up: remove wiki markup residue, URLs, references, short junk
    cleaned = set()
    for a in aliases:
        a = re.sub(r"'{2,3}", "", a)  # bold/italic markup
        a = re.sub(r"\{\{[^}]*\}\}", "", a)  # templates
        a = re.sub(r"<ref[^>]*>.*?</ref>", "", a, flags=re.DOTALL)  # refs
        a = re.sub(r"<ref[^/]*/>", "", a)
        a = re.sub(r"https?://\S+", "", a)
        a = re.sub(r"\[\[|\]\]", "", a)
        a = re.sub(r"[*#]", "", a)
        a = a.strip().strip(",").strip()
        if not a or len(a) < 2 or len(a) > 40:
            continue
        # Skip non-name entries
        skip = {"discography", "production discography", "records", "entertainment",
                "access-date", "archive-date", "url-status", "website", "title",
                "quote", "date", "url", "archive-url", "live"}
        if a.lower() in skip or "=" in a or "http" in a:
            continue
        cleaned.add(a)

    if not cleaned:
        return f"No aliases found for '{artist_name}'. They likely only release under this name."

    return f"Aliases and projects for {artist_name}: {', '.join(sorted(cleaned))}"
