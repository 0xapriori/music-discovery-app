"""Conversational music discovery & playlist import for the HTTP API.

Reuses the exact same DiscoverySession agent (src.agents.orchestrator) and
playlist importer (src.discovery.playlist_import) that power the Telegram bot,
while parsing recommendation blocks into structured Pick dicts (with cover art,
albums, links, and critic-rating stripping) so the web/iOS client can render
interactive PickCards directly in the chat stream.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from thefuzz import fuzz

from src.agents.orchestrator import DiscoverySession
from src.discovery.playlist_import import PlaylistImportResult, detect_url_type, import_from_url
from src.models.taste_profile import ArtistProfile, TasteProfile
from src.services.links import itunes_album_lookup, music_search_urls
from src.services.picks_service import (
    album_title,
    has_rating_text,
    match_album,
    pick_id_for,
    strip_rating_sentences,
)
from src.storage.base import StorageBackend
from src.storage.picks import _read_json, atomic_write_json, safe_user_id

logger = logging.getLogger(__name__)

SESSION_IDLE_SECONDS = 60 * 60
MAX_HISTORY_MESSAGES = 60

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_SCORE_LINE_RE = re.compile(r"(?im)^\s*\*?\*?score\s*:\s*[^\n]*$", re.MULTILINE)
_START_WITH_RE = re.compile(r"(?im)^\s*[-•*]?\s*\*?\*?start\s+with\s*:?\*?\*?\s*:?\s*(.+?)\s*$")
_WHY_PREFIX_RE = re.compile(r"(?i)^[-•*]?\s*\*?\*?why\s+you['’]?ll\s+(?:dig|love)\s+them\s*:?\*?\*?\s*:?\s*")
_LEADING_DECOR_RE = re.compile(r"^(?:#+\s*|[-•*]\s+|\d+[.)]\s+)+")
_HEADER_SPLIT_RE = re.compile(r"\s+(?:—|–|-)\s+|\s*[—–]\s*|:\s+")


class PlaylistImportError(Exception):
    """Raised when a playlist URL cannot be parsed or yields no artists."""


class ChatTimeout(Exception):
    """Raised when the chat turn exceeds the allowed timeout."""


class ChatUnavailable(Exception):
    """Raised when the LLM session cannot be started (e.g. missing API key)."""


@dataclass
class PlaylistImportSummary:
    source: str
    playlist_name: str
    imported_count: int
    added_count: int
    total_known: int
    artists_preview: list[str]
    profile: TasteProfile


def extract_playlist_url(text: str) -> str | None:
    """Return the first supported playlist/collection URL in `text`, or None."""
    if not text:
        return None
    for match in _URL_RE.finditer(text):
        candidate = match.group(0).rstrip(".,);!?'\"")
        if detect_url_type(candidate):
            return candidate
    stripped = text.strip()
    if not any(ch.isspace() for ch in stripped) and detect_url_type(stripped):
        return stripped if stripped.startswith(("http://", "https://")) else f"https://{stripped}"
    return None


async def import_playlist_for_user(
    storage: StorageBackend,
    user_id: str,
    url: str,
    *,
    importer: Callable[[str], Awaitable[PlaylistImportResult]] = import_from_url,
) -> PlaylistImportSummary:
    """Import artists from a Spotify, Apple Music, or Bandcamp URL into the user's profile."""
    clean_url = extract_playlist_url(url)
    if not clean_url:
        raise PlaylistImportError(
            "Paste a public Spotify playlist, Apple Music playlist, or Bandcamp collection link."
        )

    result = await importer(clean_url)
    if result.error:
        raise PlaylistImportError(result.error)
    if not result.artists:
        raise PlaylistImportError("Couldn't find any artists in that link. Make sure it's a public playlist.")

    existing = await storage.load_profile(user_id)
    if existing:
        existing_names = {a.name.lower() for a in existing.known_artists}
        added: list[str] = []
        for a in result.artists:
            if a.name.lower() not in existing_names:
                existing.known_artists.append(ArtistProfile(name=a.name, genres=a.genres))
                existing_names.add(a.name.lower())
                added.append(a.name)
        profile = existing
    else:
        profile = TasteProfile(
            user_id=user_id,
            known_artists=[ArtistProfile(name=a.name, genres=a.genres) for a in result.artists],
            summary=f"Profile built from {result.source.replace('_', ' ')} import: {result.playlist_name}",
        )
        added = [a.name for a in result.artists]

    await storage.save_profile(profile)
    preview = [a.name for a in result.artists[:10]]
    return PlaylistImportSummary(
        source=result.source,
        playlist_name=result.playlist_name or "",
        imported_count=len(result.artists),
        added_count=len(added),
        total_known=len(profile.known_artists),
        artists_preview=preview,
        profile=profile,
    )


def _match_slate_card(artist_name: str, slate: dict[str, dict]) -> dict | None:
    """Match a recommended artist name back to its enriched slate card."""
    if not artist_name or not slate:
        return None
    key = artist_name.strip().lower()
    if key in slate:
        return slate[key]
    best_score = 0
    best_card: dict | None = None
    for k, card in slate.items():
        score = fuzz.ratio(key, k)
        if score >= 85 and score > best_score:
            best_score = score
            best_card = card
    return best_card


def _card_to_pick(
    card: dict,
    *,
    headline: str,
    reason: str,
    raw_start_with: str | None,
) -> dict:
    """Turn a slate card dict + parsed model copy into a public API Pick dict."""
    artist_name = card.get("artist_name") or ""
    albums = list(card.get("albums") or [])
    start_with = match_album(raw_start_with, albums) if raw_start_with else None
    if start_with is None and albums:
        start_with = albums[0]
    album_covers = dict(card.get("album_covers") or {})
    cover = album_covers.get(start_with) if start_with else None
    cover = cover or card.get("cover_url")
    urls = music_search_urls(
        artist_name,
        album_title(start_with),
        bandcamp_url=card.get("bandcamp_url"),
    )
    similar_to = list(card.get("similar_to") or [])

    clean_headline = (headline or "").strip()[:200]
    if not clean_headline or has_rating_text(clean_headline):
        clean_headline = f"For fans of {', '.join(similar_to[:2])}" if similar_to else "Picked for your taste"
    clean_reason = strip_rating_sentences(reason or "")[:1200]
    if not clean_reason:
        clean_reason = (
            f"{artist_name} connects to {', '.join(similar_to[:2])}."
            if similar_to
            else f"{artist_name} fits what you're looking for."
        )

    mbid = card.get("mbid")
    if not mbid and card.get("musicbrainz_url"):
        mbid = card["musicbrainz_url"].rstrip("/").rsplit("/", 1)[-1] or None

    return {
        "id": pick_id_for(artist_name, mbid),
        "artist_name": artist_name,
        "tier": card.get("tier") or "unknown",
        "listeners": card.get("listeners"),
        "similar_to": similar_to,
        "albums": albums,
        "start_with": start_with,
        "cover_url": cover,
        "headline": clean_headline,
        "reason": clean_reason,
        "links": {
            "musicbrainz_url": card.get("musicbrainz_url"),
            "bandcamp": urls["bandcamp"],
            "apple_music": urls["apple_music"],
            "spotify": urls["spotify"],
        },
    }


def _parse_artist_header(line: str, slate: dict[str, dict]) -> tuple[dict, str] | None:
    """If `line` starts a recommendation for an artist in `slate`, return (card, headline)."""
    cleaned = line.strip()
    if not cleaned:
        return None
    # Strip markdown headings, bullets, numbering, and outer bold/italic markers
    cleaned = _LEADING_DECOR_RE.sub("", cleaned).strip()
    parts = _HEADER_SPLIT_RE.split(cleaned, maxsplit=1)
    raw_name = parts[0].strip().strip("*_`").strip()
    raw_name = _LEADING_DECOR_RE.sub("", raw_name).strip().strip("*_`").strip()
    card = _match_slate_card(raw_name, slate)
    if card is None:
        return None
    headline = parts[1].strip().strip("*_`").strip() if len(parts) > 1 else ""
    return card, headline


def _split_recommendation_blocks(response: str, slate: dict[str, dict]) -> list[str]:
    """Split an LLM response into blocks, separating intro text from recommendation cards."""
    raw_blocks = [b.strip() for b in re.split(r"(?:^|\n)\s*-{3,}\s*(?:\n|$)", response) if b.strip()]
    if len(raw_blocks) <= 1:
        alt = re.split(r"\n\n(?=(?:#+\s*|\d+[.)]\s*)?\*\*.+?\*\*)", response)
        if len(alt) >= 2:
            raw_blocks = [b.strip() for b in alt if b.strip()]

    # If a block has intro lines before an artist header (or multiple artist cards
    # without --- separators), split right before each matching artist header line.
    blocks: list[str] = []
    for block in raw_blocks:
        lines = block.splitlines()
        cur: list[str] = []
        for ln in lines:
            if cur and _parse_artist_header(ln, slate) is not None:
                joined = "\n".join(cur).strip()
                if joined:
                    blocks.append(joined)
                cur = [ln]
            else:
                cur.append(ln)
        joined = "\n".join(cur).strip()
        if joined:
            blocks.append(joined)
    return blocks


def parse_chat_recommendations(
    response: str,
    slate: dict[str, dict],
    saved_recs: list[dict] | None = None,
) -> tuple[str, list[dict], str]:
    """Split a DiscoverySession reply into (intro_text, structured_picks, outro_text).

    Blocks matching an artist in `slate` become Pick dicts (so the client renders
    full interactive PickCards with cover art and verdict/save actions). Any
    structured recommendations captured from `save_recommendations_md` fill in
    cards that weren't parsed from text so recommendations never leak as plain text.
    """
    if not response or not response.strip():
        response = ""

    # If slate is empty but we have saved_recs, build minimal synthetic cards
    effective_slate = dict(slate or {})
    for rec in saved_recs or []:
        name = (rec.get("artist_name") or "").strip()
        if name and name.lower() not in effective_slate:
            effective_slate[name.lower()] = {
                "artist_name": name,
                "tier": "unknown",
                "listeners": None,
                "similar_to": [],
                "albums": [rec["start_with_album"]] if rec.get("start_with_album") else [],
                "cover_url": None,
                "album_covers": {},
                "musicbrainz_url": None,
            }

    if not effective_slate:
        cleaned = _SCORE_LINE_RE.sub("", response)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        return cleaned, [], ""

    blocks = _split_recommendation_blocks(response, effective_slate) if response else []

    intro_blocks: list[str] = []
    outro_blocks: list[str] = []
    picks: list[dict] = []
    seen_ids: set[str] = set()

    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        parsed = _parse_artist_header(lines[0], effective_slate)
        if parsed is None:
            cleaned = _SCORE_LINE_RE.sub("", block).strip()
            if cleaned:
                if picks:
                    outro_blocks.append(cleaned)
                else:
                    intro_blocks.append(cleaned)
            continue

        card, headline = parsed
        raw_start_with: str | None = None
        reason_lines: list[str] = []
        for ln in lines[1:]:
            if _SCORE_LINE_RE.match(ln):
                continue
            m = _START_WITH_RE.match(ln)
            if m:
                raw_start_with = m.group(1).strip().strip("*_")
                continue
            reason_lines.append(_WHY_PREFIX_RE.sub("", ln).strip())

        pick = _card_to_pick(
            card,
            headline=headline,
            reason=" ".join(r for r in reason_lines if r),
            raw_start_with=raw_start_with,
        )
        if pick["id"] not in seen_ids:
            seen_ids.add(pick["id"])
            picks.append(pick)

    # Fallback: add any recommendations saved via save_recommendations_md that
    # weren't already parsed from the text blocks.
    for rec in saved_recs or []:
        name = (rec.get("artist_name") or "").strip()
        if not name:
            continue
        card = _match_slate_card(name, effective_slate)
        if card is None:
            continue
        pick = _card_to_pick(
            card,
            headline=str(rec.get("headline") or ""),
            reason=str(rec.get("why_youll_love_it") or rec.get("reason") or ""),
            raw_start_with=rec.get("start_with_album") or rec.get("start_with"),
        )
        if pick["id"] not in seen_ids:
            seen_ids.add(pick["id"])
            picks.append(pick)

    return "\n\n".join(intro_blocks).strip(), picks, "\n\n".join(outro_blocks).strip()


async def enrich_picks_media(
    picks: list[dict],
    lookup: Callable[[str, str | None], Awaitable[dict[str, str | None] | None]] | None = itunes_album_lookup,
) -> list[dict]:
    """Attach 600x600 iTunes album art and direct Apple Music album URLs in parallel."""
    if not picks or lookup is None:
        return picks

    async def _one(p: dict) -> None:
        try:
            info = await lookup(p["artist_name"], album_title(p.get("start_with")))
        except Exception:
            return
        if not info:
            return
        if info.get("artwork"):
            p["cover_url"] = info["artwork"]
        if info.get("url") and isinstance(p.get("links"), dict):
            p["links"]["apple_music"] = info["url"]

    await asyncio.gather(*[_one(p) for p in picks], return_exceptions=True)
    return picks


def _profile_primer(user_id: str, profile: TasteProfile) -> str:
    profile_json = profile.model_dump_json(indent=2)
    return (
        f"[SYSTEM] Returning Wax app user (user_id: {user_id}). Their taste profile:\n\n"
        f"{profile_json}\n\n"
        f"SKIP Phase 1 entirely. Phase 1 is DONE. "
        f"When they ask for music, say 'yes', 'recommend', or name an artist/vibe, "
        f"call discover_artists IMMEDIATELY. Do NOT mention Telegram commands like /save, /mix, /weekly, or /taste. "
        f"After presenting recommendations, call save_recommendations_md with user_id='{user_id}'. "
        f"Do NOT respond to this system message."
    )


class ChatService:
    """Manages conversational DiscoverySession instances and persisted chat history for API users."""

    def __init__(
        self,
        storage: StorageBackend,
        *,
        chat_dir: Path | None = None,
        session_factory: Callable[[str], Any] = DiscoverySession,
        playlist_importer: Callable[[str], Awaitable[PlaylistImportResult]] = import_from_url,
        media_lookup: Callable[[str, str | None], Awaitable[dict[str, str | None] | None]] | None = itunes_album_lookup,
        turn_timeout: float = 120.0,
    ) -> None:
        self._storage = storage
        self._chat_dir = Path(chat_dir) if chat_dir is not None else None
        self._session_factory = session_factory
        self._playlist_importer = playlist_importer
        self._media_lookup = media_lookup
        self._turn_timeout = turn_timeout

        self._sessions: dict[str, Any] = {}
        self._last_activity: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # Pending button verdicts / profile edits to surface on the next chat turn.
        self._pending_feedback: dict[str, dict[str, tuple[str, str]]] = {}

    def note_feedback(self, user_id: str, artist_name: str, action: str) -> None:
        """Record a button tap or profile edit so the chat session knows on the next turn."""
        clean = (artist_name or "").strip()
        if not clean:
            return
        self._pending_feedback.setdefault(user_id, {})[clean.lower()] = (clean, action)

    def _consume_feedback_note(self, user_id: str) -> str:
        pending = self._pending_feedback.pop(user_id, None)
        if not pending:
            return ""
        labels = {
            "love": 'loved "{name}"',
            "known": 'marked "{name}" as already known',
            "dislike": 'marked "{name}" as not for them',
            "removed": 'removed "{name}" from their taste profile',
        }
        parts = [
            labels.get(action, 'updated "{name}"').format(name=name)
            for name, action in pending.values()
        ]
        return (
            "[SYSTEM update from app buttons since your last reply: the user "
            + "; ".join(parts)
            + ". Factor these reactions into your response and next picks.]"
        )

    def _history_path(self, user_id: str) -> Path:
        if self._chat_dir is not None:
            base = self._chat_dir
        else:
            from src import config

            base = config.DATA_DIR / "api" / "chat"
        return base / f"{safe_user_id(user_id)}.json"

    def _lock(self, user_id: str) -> asyncio.Lock:
        lock = self._locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[user_id] = lock
        return lock

    def _load_history_sync(self, user_id: str) -> list[dict]:
        data = _read_json(self._history_path(user_id))
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            return [m for m in data["messages"] if isinstance(m, dict)]
        return []

    def _save_history_sync(self, user_id: str, messages: list[dict]) -> None:
        trimmed = messages[-MAX_HISTORY_MESSAGES:]
        atomic_write_json(self._history_path(user_id), {"messages": trimmed})

    async def get_history(self, user_id: str) -> list[dict]:
        return self._load_history_sync(user_id)

    async def find_pick(self, user_id: str, pick_id: str) -> dict | None:
        """Look up a pick by id from the user's chat history (newest first)."""
        messages = self._load_history_sync(user_id)
        for msg in reversed(messages):
            for pick in msg.get("picks") or []:
                if isinstance(pick, dict) and pick.get("id") == pick_id:
                    return pick
        return None

    async def _expire_idle(self) -> None:
        now = time.monotonic()
        for uid, last in list(self._last_activity.items()):
            if now - last <= SESSION_IDLE_SECONDS:
                continue
            lock = self._locks.get(uid)
            if lock and lock.locked():
                continue
            self._last_activity.pop(uid, None)
            session = self._sessions.pop(uid, None)
            if session is not None:
                with contextlib.suppress(Exception):
                    await session.close()

    async def _get_or_start_session(self, user_id: str) -> tuple[Any, bool]:
        session = self._sessions.get(user_id)
        if session is not None:
            self._last_activity[user_id] = time.monotonic()
            return session, False

        session = self._session_factory(user_id)
        try:
            await session.start()
        except Exception as e:
            raise ChatUnavailable(f"Chat is unavailable: {e}") from e
        self._sessions[user_id] = session
        self._last_activity[user_id] = time.monotonic()
        return session, True

    async def _collect_turn(self, session: Any, prompt: str) -> tuple[str, list[dict]]:
        chunks: list[str] = []
        saved_recs: list[dict] = []

        async def _run() -> tuple[str, list[dict]]:
            async for event in session.send_message(prompt):
                etype = getattr(event, "type", None)
                if etype == "text_delta" and getattr(event, "text", None):
                    chunks.append(event.text)
                elif etype == "tool_start" and getattr(event, "tool_name", None) == "save_recommendations_md":
                    tool_in = getattr(event, "tool_input", None)
                    if isinstance(tool_in, dict) and isinstance(tool_in.get("recommendations"), list):
                        saved_recs.extend(
                            r for r in tool_in["recommendations"] if isinstance(r, dict)
                        )
            return "".join(chunks).strip(), saved_recs

        try:
            return await asyncio.wait_for(_run(), timeout=self._turn_timeout)
        except asyncio.TimeoutError as e:
            raise ChatTimeout("Chat response timed out") from e

    async def _prime_if_needed(self, user_id: str, session: Any, profile: TasteProfile | None) -> None:
        if profile and (profile.liked_artists or profile.known_artists):
            await self._collect_turn(session, _profile_primer(user_id, profile))

    async def send(self, user_id: str, message: str) -> dict:
        """Process one user chat turn (or playlist link) and persist the exchange."""
        await self._expire_idle()
        clean = message.strip()
        if not clean:
            raise ValueError("Message cannot be empty.")

        async with self._lock(user_id):
            now_iso = datetime.now(timezone.utc).isoformat()
            user_msg = {
                "id": f"m_{uuid.uuid4().hex[:12]}",
                "role": "user",
                "text": clean,
                "picks": [],
                "created_at": now_iso,
            }

            playlist_url = extract_playlist_url(clean)
            if playlist_url:
                try:
                    summary = await import_playlist_for_user(
                        self._storage,
                        user_id,
                        playlist_url,
                        importer=self._playlist_importer,
                    )
                except PlaylistImportError as e:
                    assistant_msg = {
                        "id": f"m_{uuid.uuid4().hex[:12]}",
                        "role": "assistant",
                        "text": f"Couldn't import that link: {e}",
                        "picks": [],
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }
                    history = self._load_history_sync(user_id)
                    history.extend([user_msg, assistant_msg])
                    self._save_history_sync(user_id, history)
                    return {"message": assistant_msg, "imported": None}

                # Prime existing/new session if LLM is configured; ignore if offline/no key.
                with contextlib.suppress(ChatUnavailable, ChatTimeout, Exception):
                    session, _ = await self._get_or_start_session(user_id)
                    await self._prime_if_needed(user_id, session, summary.profile)

                source_label = summary.source.replace("_", " ").title()
                title = f" — {summary.playlist_name}" if summary.playlist_name else ""
                preview = ", ".join(summary.artists_preview[:8])
                if summary.imported_count > 8:
                    preview += f", and {summary.imported_count - 8} more"
                if summary.added_count > 0:
                    reply = (
                        f"Imported {summary.imported_count} artists from {source_label}{title} "
                        f"({summary.added_count} new to your profile).\n\n"
                        f"{preview}\n\n"
                        f"Your profile now has {summary.total_known} artists. "
                        f"Say \"recommend\" for picks from this, or tell me a vibe to steer toward."
                    )
                else:
                    reply = (
                        f"Found {summary.imported_count} artists from {source_label}{title} — "
                        f"all of them were already in your profile ({summary.total_known} total).\n\n"
                        f"Want me to find something new from them?"
                    )

                assistant_msg = {
                    "id": f"m_{uuid.uuid4().hex[:12]}",
                    "role": "assistant",
                    "text": reply,
                    "picks": [],
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                history = self._load_history_sync(user_id)
                history.extend([user_msg, assistant_msg])
                self._save_history_sync(user_id, history)
                return {
                    "message": assistant_msg,
                    "imported": {
                        "source": summary.source,
                        "playlist_name": summary.playlist_name,
                        "imported_count": summary.imported_count,
                        "added_count": summary.added_count,
                        "artists_preview": summary.artists_preview,
                    },
                }

            session, is_new = await self._get_or_start_session(user_id)
            profile = await self._storage.load_profile(user_id)
            if is_new:
                await self._prime_if_needed(user_id, session, profile)

            # Reset last_slate so we only attach cards discovered on THIS turn.
            session.last_slate = {}
            fb_note = self._consume_feedback_note(user_id)
            prompt = f"{fb_note}\n\n{clean}" if fb_note else clean
            raw_reply, saved_recs = await self._collect_turn(session, prompt)
            slate = dict(getattr(session, "last_slate", None) or {})
            reply_text, picks, outro_text = parse_chat_recommendations(raw_reply, slate, saved_recs)
            if picks:
                await enrich_picks_media(picks, lookup=self._media_lookup)
            if not reply_text and not picks and not outro_text:
                reply_text = "I didn't get a response that time — try asking again."

            assistant_msg = {
                "id": f"m_{uuid.uuid4().hex[:12]}",
                "role": "assistant",
                "text": reply_text,
                "outro": outro_text,
                "picks": picks,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            history = self._load_history_sync(user_id)
            history.extend([user_msg, assistant_msg])
            self._save_history_sync(user_id, history)
            return {"message": assistant_msg, "imported": None}

    async def reset(self, user_id: str) -> None:
        """Start a fresh conversation while keeping the user's taste profile."""
        async with self._lock(user_id):
            session = self._sessions.pop(user_id, None)
            self._last_activity.pop(user_id, None)
            self._pending_feedback.pop(user_id, None)
            if session is not None:
                with contextlib.suppress(Exception):
                    await session.close()
            path = self._history_path(user_id)
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    async def delete_user(self, user_id: str) -> None:
        await self.reset(user_id)
        self._locks.pop(user_id, None)
