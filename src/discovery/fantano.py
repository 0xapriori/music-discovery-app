"""Fantano (theneedledrop) — album review scores for candidate validation.

Uses a prebuilt dataset of ~2,658 reviews from the tnd-reviews project.
Data source: https://github.com/andrewjleung/tnd-reviews
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from thefuzz import fuzz

logger = logging.getLogger(__name__)

_DATA_PATH = Path(__file__).parent / "fantano_data.json"


@dataclass
class FantanoRating:
    artist: str
    album: str
    rating: int  # 0-10
    genres: list[str]


class FantanoClient:
    """Fantano review lookup — no network calls, pure local JSON."""

    def __init__(self) -> None:
        # artist_name_lower -> list of {album, rating, genres}
        self._index: dict[str, list[dict]] = {}
        self._loaded = False

    def load_index(self) -> None:
        """Load the JSON index from disk. Safe to call multiple times."""
        if self._loaded:
            return

        if not _DATA_PATH.exists():
            logger.warning("Fantano data file not found: %s", _DATA_PATH)
            return

        try:
            self._index = json.loads(_DATA_PATH.read_text())
            self._loaded = True
            logger.info("Fantano index loaded: %d artists", len(self._index))
        except Exception:
            logger.exception("Failed to load Fantano index")

    def find_artist(self, artist_name: str, threshold: int = 85) -> str | None:
        """Find an artist in the index with fuzzy matching. Returns the matched key or None."""
        key = artist_name.lower()
        if key in self._index:
            return key
        for indexed_name in self._index:
            if fuzz.ratio(key, indexed_name) >= threshold:
                return indexed_name
        return None

    def get_artist_ratings(self, artist_name: str) -> list[FantanoRating]:
        """Get all reviewed albums for an artist."""
        self.load_index()

        matched_key = self.find_artist(artist_name)
        if not matched_key:
            return []

        entries = self._index[matched_key]
        return [
            FantanoRating(
                artist=artist_name,
                album=e["album"],
                rating=e["rating"],
                genres=e.get("genres", []),
            )
            for e in entries
        ]

    def score_candidates(
        self, artist_names: list[str]
    ) -> dict[str, list[FantanoRating]]:
        """Check a list of candidate artists against Fantano's reviews.

        Returns artist_name -> ratings for artists found in the index.
        No network calls — just local JSON lookups.
        """
        self.load_index()

        found: dict[str, list[FantanoRating]] = {}

        for name in artist_names:
            matched_key = self.find_artist(name)
            if not matched_key:
                continue

            entries = self._index[matched_key]
            found[name] = [
                FantanoRating(
                    artist=name,
                    album=e["album"],
                    rating=e["rating"],
                    genres=e.get("genres", []),
                )
                for e in entries
            ]

        logger.info(
            "Fantano scoring: %d/%d candidates found in index",
            len(found), len(artist_names),
        )
        return found
