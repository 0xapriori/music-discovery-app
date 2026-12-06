"""Data models for the discovery engine."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class BandcampRelease:
    """An album/EP/single found on Bandcamp."""

    artist_name: str
    album_name: str
    url: str  # direct Bandcamp link to the release
    tags: list[str] = field(default_factory=list)
    art_url: str = ""
    artist_url: str = ""  # e.g. https://artist.bandcamp.com


@dataclass
class BandcampArtist:
    """An artist profile from Bandcamp."""

    name: str
    url: str  # e.g. https://artist.bandcamp.com
    location: str = ""
    bio: str = ""
    albums: list[BandcampRelease] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)


@dataclass
class DiscogsArtist:
    """An artist from Discogs."""

    name: str
    discogs_id: int
    genres: list[str] = field(default_factory=list)
    styles: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    profile: str = ""  # bio text


@dataclass
class DiscoveryCandidate:
    """A candidate artist from the discovery pipeline, ready for LLM evaluation."""

    artist_name: str
    bandcamp_url: str | None = None
    bandcamp_albums: list[BandcampRelease] = field(default_factory=list)
    discogs_styles: list[str] = field(default_factory=list)
    discogs_labels: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    discovery_source: str = ""  # "bandcamp_tag", "bandcamp_fan_graph", "discogs_label"
    signal_strength: int = 1  # how many independent sources found this artist
    bio: str = ""
    deezer_id: int | None = None
    popularity: int | None = None  # Deezer fan count; None = not found on Deezer
    tier: str = ""  # "established" | "mid" | "deep_cut" | "unknown", set by the engine
    similar_to: list[str] = field(default_factory=list)  # the user's artists that led here
    albums: list[str] = field(default_factory=list)  # real album titles, "Title (Year)"

    def to_dict(self) -> dict:
        """Serialize for LLM consumption."""
        d: dict = {
            "artist_name": self.artist_name,
            "discovery_source": self.discovery_source,
            "signal_strength": self.signal_strength,
        }
        if self.bandcamp_url:
            d["bandcamp_url"] = self.bandcamp_url
        if self.bandcamp_albums:
            d["bandcamp_albums"] = [
                {"album": a.album_name, "url": a.url, "tags": a.tags}
                for a in self.bandcamp_albums[:5]  # limit for context
            ]
        if self.tags:
            d["tags"] = self.tags
        if self.discogs_styles:
            d["discogs_styles"] = self.discogs_styles
        if self.discogs_labels:
            d["discogs_labels"] = self.discogs_labels
        if self.bio:
            d["bio"] = self.bio[:300]  # truncate for context
        if self.tier:
            d["tier"] = self.tier
        if self.popularity is not None:
            d["deezer_fans"] = self.popularity
        if self.similar_to:
            d["similar_to"] = self.similar_to
        if self.albums:
            d["albums"] = self.albums
        return d
