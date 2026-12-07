from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable

from src.models.taste_profile import MIX_PREFERENCES, ArtistProfile, TasteProfile

FEEDBACK_VERDICTS: tuple[str, ...] = ("love", "known", "dislike")


def _contains(names: list[str], name: str) -> bool:
    key = name.strip().lower()
    return any(n.strip().lower() == key for n in names)


def _without(names: list[str], name: str) -> list[str]:
    key = name.strip().lower()
    return [n for n in names if n.strip().lower() != key]


class StorageBackend(ABC):
    """Abstract interface for persisting taste profiles.

    Subclasses implement load/save/list. The feedback helpers below are built
    on those and serialise read-modify-write per user with an asyncio lock, so
    concurrent updates for the same user in one process do not lose writes.
    """

    @abstractmethod
    async def save_profile(self, profile: TasteProfile) -> None: ...

    @abstractmethod
    async def load_profile(self, user_id: str) -> TasteProfile | None: ...

    @abstractmethod
    async def list_profiles(self) -> list[str]: ...

    async def delete_profile(self, user_id: str) -> bool:
        """Delete the user's profile. Returns False if there was none.

        Not abstract so existing backends keep working; override it.
        """
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Feedback helpers
    # ------------------------------------------------------------------

    # Shared across instances: the bot creates FileStorage objects freely.
    _user_locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, user_id: str) -> asyncio.Lock:
        lock = StorageBackend._user_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            StorageBackend._user_locks[user_id] = lock
        return lock

    async def _update(self, user_id: str, mutate: Callable[[TasteProfile], None]) -> TasteProfile:
        async with self._lock_for(user_id):
            profile = await self.load_profile(user_id) or TasteProfile(user_id=user_id)
            mutate(profile)
            await self.save_profile(profile)
            return profile

    @staticmethod
    def _add_known(profile: TasteProfile, name: str) -> None:
        if name.lower() not in profile.known_artist_names:
            profile.known_artists.append(ArtistProfile(name=name))

    async def add_known_artist(self, user_id: str, name: str) -> TasteProfile:
        """Add an artist to known_artists unless already there (case-insensitive)."""
        name = name.strip()
        if not name:
            raise ValueError("artist name must not be empty")
        return await self._update(user_id, lambda p: self._add_known(p, name))

    async def record_feedback(self, user_id: str, artist: str, verdict: str) -> TasteProfile:
        """Record the user's verdict on a recommended artist.

        love    -> liked_artists
        known   -> known_artists
        dislike -> disliked_artists
        An artist is in at most one of the three; a new verdict replaces the old.
        """
        artist = artist.strip()
        if not artist:
            raise ValueError("artist name must not be empty")
        verdict = verdict.strip().lower()
        if verdict not in FEEDBACK_VERDICTS:
            raise ValueError(f"verdict must be one of {FEEDBACK_VERDICTS}, got {verdict!r}")

        def mutate(p: TasteProfile) -> None:
            # One verdict per artist: choosing a new one replaces the old.
            # Repeating the same verdict leaves the stored entry untouched.
            key = artist.lower()
            if verdict != "love":
                p.liked_artists = _without(p.liked_artists, artist)
            if verdict != "dislike":
                p.disliked_artists = _without(p.disliked_artists, artist)
            if verdict != "known":
                p.known_artists = [a for a in p.known_artists if a.name.strip().lower() != key]
            if verdict == "known":
                self._add_known(p, artist)
            elif verdict == "love":
                if not _contains(p.liked_artists, artist):
                    p.liked_artists.append(artist)
            elif not _contains(p.disliked_artists, artist):
                p.disliked_artists.append(artist)

        return await self._update(user_id, mutate)

    async def remove_artist(self, user_id: str, artist: str) -> TasteProfile:
        """Remove an artist from liked, known, and disliked lists (case-insensitive)."""
        artist = artist.strip()
        if not artist:
            raise ValueError("artist name must not be empty")

        def mutate(p: TasteProfile) -> None:
            key = artist.lower()
            p.liked_artists = _without(p.liked_artists, artist)
            p.disliked_artists = _without(p.disliked_artists, artist)
            p.known_artists = [a for a in p.known_artists if a.name.strip().lower() != key]

        return await self._update(user_id, mutate)

    async def set_mix_preference(self, user_id: str, mix: str) -> TasteProfile:
        mix = mix.strip().lower()
        if mix not in MIX_PREFERENCES:
            raise ValueError(f"mix must be one of {MIX_PREFERENCES}, got {mix!r}")

        def mutate(p: TasteProfile) -> None:
            p.mix_preference = mix

        return await self._update(user_id, mutate)

    async def set_weekly_picks(self, user_id: str, enabled: bool) -> TasteProfile:
        def mutate(p: TasteProfile) -> None:
            p.weekly_picks = bool(enabled)

        return await self._update(user_id, mutate)
