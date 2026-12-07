"""Telegram bot interface for the music discovery agent.

Run with: DEEPSEEK_API_KEY=... TELEGRAM_BOT_TOKEN=... python3 telegram_bot.py

Get a bot token from @BotFather on Telegram.

Importing this module starts nothing: the Application is only built in main().
"""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import Forbidden
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from thefuzz import fuzz

from src.agents.orchestrator import DiscoverySession
from src.discovery.bandcamp import bandcamp_available
from src.services.links import music_search_urls
from src.storage.file_storage import FileStorage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
# httpx logs every request URL at INFO, and Telegram URLs contain the bot token.
# Keep it at WARNING so the token never lands in the logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Feedback group chat ID (also receives error alerts)
FEEDBACK_CHAT_ID = -5107213690

# Concurrency / scheduling knobs
CONCURRENT_UPDATES = 32
SESSION_IDLE_SECONDS = 60 * 60
SESSION_SWEEP_INTERVAL_SECONDS = 10 * 60
ALERT_INTERVAL_SECONDS = 10 * 60
ALERT_MAX_DETAIL_CHARS = 300
WEEKLY_PICKS_TIME = dt.time(hour=17, minute=0, tzinfo=dt.timezone.utc)
WEEKLY_PICKS_DAYS = (5,)  # PTB JobQueue: 0 = Sunday ... 5 = Friday
WEEKLY_PAUSE_BETWEEN_USERS_SECONDS = 5.0

# Telegram limits
CAPTION_LIMIT = 1024
CALLBACK_DATA_LIMIT = 64

# Store one session per Telegram user.
# All access to a user's entry happens under that user's lock (see _get_user_lock),
# except the idle sweep, which skips users whose lock is held.
_sessions: dict[int, DiscoverySession] = {}

# Per-user locks: one user's updates are processed strictly in order while
# different users run in parallel (the Application uses concurrent_updates).
_user_locks: dict[int, asyncio.Lock] = {}

# Guards session creation so two tasks never build two sessions for one user.
_session_init_locks: dict[int, asyncio.Lock] = {}

# Last activity per user (time.monotonic()), used for idle-session expiry.
_last_activity: dict[int, float] = {}

# Track users waiting to type feedback (only touched under the user's lock)
_awaiting_feedback: set[int] = set()

# Pending inline-button reactions (❤️ / 👂 / 👎) to inject into the user's next chat turn.
_pending_feedback: dict[int, dict[str, tuple[str, str]]] = {}

# Storage for loading existing profiles
_storage = FileStorage()

# Strong references to fire-and-forget alert tasks so they are not GC'd mid-flight.
_background_tasks: set[asyncio.Task] = set()


# ---------------------------------------------------------------------------
# Per-user locking and session lifecycle
# ---------------------------------------------------------------------------


def _get_user_lock(user_id: int) -> asyncio.Lock:
    """Return the lock for a user, creating it if needed (no await: atomic on the loop)."""
    lock = _user_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _user_locks[user_id] = lock
    return lock


def _touch(user_id: int) -> None:
    _last_activity[user_id] = time.monotonic()


async def _get_session(user_id: int) -> DiscoverySession:
    """Get or create a DiscoverySession for a Telegram user.

    Safe against two tasks asking for the same user's session at once: creation
    is serialized by a per-user init lock and re-checked after acquiring it.
    """
    session = _sessions.get(user_id)
    if session is None:
        init_lock = _session_init_locks.get(user_id)
        if init_lock is None:
            init_lock = asyncio.Lock()
            _session_init_locks[user_id] = init_lock
        async with init_lock:
            session = _sessions.get(user_id)
            if session is None:
                new_session = DiscoverySession(user_id=str(user_id))
                await new_session.start()
                _sessions[user_id] = new_session
                session = new_session
    _touch(user_id)
    return session


async def _drop_session(user_id: int) -> None:
    """Close and forget a user's session (call under the user's lock)."""
    _pending_feedback.pop(user_id, None)
    session = _sessions.pop(user_id, None)
    if session is not None:
        try:
            await session.close()
        except Exception:
            logger.exception("Error closing session for user %d", user_id)


def _lock_is_busy(lock: asyncio.Lock | None) -> bool:
    if lock is None:
        return False
    return lock.locked() or bool(getattr(lock, "_waiters", None))


async def _expire_idle_sessions(now: float | None = None) -> list[int]:
    """Close and remove sessions idle longer than SESSION_IDLE_SECONDS.

    Never touches a user whose lock is currently held (or has waiters).
    Returns the expired user ids.
    """
    now = time.monotonic() if now is None else now
    expired: list[int] = []
    for user_id, last in list(_last_activity.items()):
        if now - last <= SESSION_IDLE_SECONDS:
            continue
        lock = _user_locks.get(user_id)
        if _lock_is_busy(lock):
            continue
        # Everything below up to the first await runs atomically on the loop.
        _last_activity.pop(user_id, None)
        session = _sessions.pop(user_id, None)
        _user_locks.pop(user_id, None)
        init_lock = _session_init_locks.get(user_id)
        if not _lock_is_busy(init_lock):
            _session_init_locks.pop(user_id, None)
        expired.append(user_id)
        if session is not None:
            try:
                await session.close()
            except Exception:
                logger.exception("Error closing idle session for user %d", user_id)
    if expired:
        logger.info("Expired %d idle session(s)", len(expired))
    return expired


async def _sweep_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await _expire_idle_sessions()
    except Exception:
        logger.exception("Idle-session sweep failed")


async def _sweep_loop() -> None:
    """Fallback sweeper when PTB's JobQueue is unavailable."""
    while True:
        await asyncio.sleep(SESSION_SWEEP_INTERVAL_SECONDS)
        try:
            await _expire_idle_sessions()
        except Exception:
            logger.exception("Idle-session sweep failed")


# ---------------------------------------------------------------------------
# Admin alerts
# ---------------------------------------------------------------------------


class AlertRateLimiter:
    """At most one alert per kind per interval; counts what it suppressed."""

    def __init__(
        self,
        interval: float = ALERT_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval = interval
        self._clock = clock
        self._last_sent: dict[str, float] = {}
        self._suppressed: dict[str, int] = {}

    def check(self, kind: str) -> tuple[bool, int]:
        """Return (send_now, suppressed_since_last_send)."""
        now = self._clock()
        last = self._last_sent.get(kind)
        if last is not None and now - last < self.interval:
            self._suppressed[kind] = self._suppressed.get(kind, 0) + 1
            return False, 0
        self._last_sent[kind] = now
        return True, self._suppressed.pop(kind, 0)


_alert_limiter = AlertRateLimiter()

_SECRET_PATTERNS = [
    re.compile(r"bot\d{5,}:[A-Za-z0-9_-]{20,}"),       # Telegram token inside URLs
    re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b"),      # bare Telegram token
    re.compile(r"\bsk-[A-Za-z0-9_-]{10,}"),             # OpenAI/Anthropic/DeepSeek style keys
    re.compile(r"\bgsk_[A-Za-z0-9]{10,}"),              # Groq keys
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._-]{10,}"),
    re.compile(r"(?i)((?:api[_-]?key|token|secret|authorization)[\"']?\s*[:=]\s*)[\"']?[^\s\"',]+"),
]


def _scrub_secrets(text: str) -> str:
    for var, value in os.environ.items():
        if value and len(value) >= 8 and any(
            marker in var.upper() for marker in ("TOKEN", "KEY", "SECRET", "PASSWORD")
        ):
            text = text.replace(value, "[redacted]")
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: m.group(1) + " [redacted]", text)
        else:
            text = pattern.sub("[redacted]", text)
    return text


def _format_alert(kind: str, detail: str, suppressed: int = 0) -> str:
    detail = _scrub_secrets(str(detail))
    if len(detail) > ALERT_MAX_DETAIL_CHARS:
        detail = detail[: ALERT_MAX_DETAIL_CHARS - 1] + "…"
    msg = f"⚠️ bot alert [{kind}]\n{detail}"
    if suppressed:
        msg += f"\n(+{suppressed} more of this kind suppressed in the last {ALERT_INTERVAL_SECONDS // 60} min)"
    return msg


async def _deliver_alert(bot: Any, text: str) -> None:
    try:
        await bot.send_message(chat_id=FEEDBACK_CHAT_ID, text=text)
    except Exception as e:
        logger.warning("Could not deliver admin alert: %s", type(e).__name__)


def _fire_alert(bot: Any, kind: str, detail: str) -> None:
    """Rate-limited, fire-and-forget plain-text alert to the admin chat. Never raises."""
    try:
        send, suppressed = _alert_limiter.check(kind)
        if not send or bot is None:
            return
        text = _format_alert(kind, detail, suppressed)
        task = asyncio.get_running_loop().create_task(_deliver_alert(bot, text))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
    except Exception:
        logger.exception("Alert dispatch failed")


def _guarded(
    func: Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]],
    *,
    lock: bool = True,
) -> Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]:
    """Wrap a handler: per-user ordering, activity tracking, error alert + friendly reply."""

    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = getattr(update, "effective_user", None)
        user_id = user.id if user is not None else None

        async def run() -> None:
            try:
                await func(update, context)
            except Exception as e:
                logger.exception("Handler %s failed for user %s", func.__name__, user_id)
                bot = getattr(context, "bot", None)
                _fire_alert(
                    bot,
                    "handler_error",
                    f"{func.__name__} failed for user {user_id}: {type(e).__name__}: {e}",
                )
                chat = getattr(update, "effective_chat", None)
                if bot is not None and chat is not None:
                    try:
                        await bot.send_message(
                            chat_id=chat.id,
                            text="Something went wrong on my end. Give it another try in a moment.",
                        )
                    except Exception:
                        pass
            finally:
                if user_id is not None:
                    _touch(user_id)

        if user_id is None or not lock:
            await run()
            return
        async with _get_user_lock(user_id):
            _touch(user_id)
            await run()

    return wrapper


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Global PTB error handler: log and alert."""
    err = context.error
    logger.error("Unhandled error while processing an update", exc_info=err)
    _fire_alert(getattr(context, "bot", None), "ptb_error", f"{type(err).__name__}: {err}")


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


def _music_links(
    artist_name: str,
    album_name: str | None = None,
    bandcamp_url: str | None = None,
    apple_music_url: str | None = None,
) -> str:
    """Generate bulleted music links for a specific album (or artist fallback)."""
    urls = music_search_urls(artist_name, album_name, bandcamp_url, apple_music_url)
    lines = [
        f"• [Bandcamp]({urls['bandcamp']})",
        f"• [Apple Music]({urls['apple_music']})",
        f"• [Spotify]({urls['spotify']})",
    ]
    return "\n".join(lines)


def _split_recommendations(text: str) -> list[str]:
    """Split a response containing multiple recommendations into individual blocks.

    Looks for --- separators or numbered patterns (1., 2., etc. with bold artist names).
    Returns a list where the first item is any preamble text and the rest are
    individual recommendation blocks.
    """
    # Try splitting on --- separator lines (lenient — newline not required before ---)
    parts = re.split(r"\n?-{3,}\n", text)
    if len(parts) >= 3:
        return [p.strip() for p in parts if p.strip()]

    # Try splitting on numbered bold headers like "**1. Artist Name**" or "1. **Artist Name**"
    pattern = r"\n(?=\d+\.\s+\*\*)"
    parts = re.split(pattern, text)
    if len(parts) >= 3:
        return [p.strip() for p in parts if p.strip()]

    # No clear separation found — return as-is
    return [text]


def _is_recommendation(block: str) -> bool:
    """A block is a recommendation if it has an artist — hook first line AND a
    "Start with" or "Score" line. Conversational text is not."""
    block_lower = block.lower()
    has_rec_markers = "start with" in block_lower or "score" in block_lower
    has_artist_hook = bool(re.search(r".+\s*[—–]\s*.+", block.split("\n")[0]))
    return has_rec_markers and has_artist_hook


def _extract_artist_name(block: str) -> str:
    """Pull the artist name out of a recommendation block (bold first, then first line)."""
    match = re.search(r"\*\*(.+?)\*\*", block)
    if match:
        artist_name = match.group(1)
    else:
        artist_name = block.strip().split("\n")[0]
    artist_name = re.sub(r"^\d+\.\s*", "", artist_name)
    artist_name = re.split(r"\s*[—–]\s*", artist_name)[0].strip()
    return artist_name.strip("*_ ").strip()


def _lookup_slate(slate: dict[str, dict] | None, artist_name: str | None) -> dict | None:
    """Find a slate entry: exact lower-case key, then fuzzy (thefuzz ratio >= 90)."""
    if not slate or not artist_name:
        return None
    key = artist_name.strip().lower()
    if not key:
        return None
    entry = slate.get(key)
    if entry is not None:
        return entry
    best_key, best_score = None, 0
    for candidate in slate:
        score = fuzz.ratio(key, candidate.lower())
        if score > best_score:
            best_key, best_score = candidate, score
    if best_key is not None and best_score >= 90:
        return slate[best_key]
    return None


def _fits_caption(text: str) -> bool:
    """True if the formatted block can go out as a single photo caption."""
    return len(text) <= CAPTION_LIMIT


def _escape_md(text: str) -> str:
    """Escape Telegram Markdown V1 special characters."""
    return re.sub(r"([_*`\[])", r"\\\1", text)


def _clean_markdown(text: str) -> str:
    """Normalize LLM markdown for Telegram Markdown V1."""
    # Strip orphan bullets
    text = re.sub(r"\n•\s*\n", "\n", text)
    text = re.sub(r"\n•\s*$", "", text)
    # Convert **double bold** to *single bold* for Telegram Markdown V1
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    return text


# --- Feedback buttons -------------------------------------------------------

FEEDBACK_VERDICTS = {"l": "love", "k": "known", "d": "dislike"}
FEEDBACK_SAVED_LABELS = {
    "love": "❤️ Saved",
    "known": "👂 Noted, you know it",
    "dislike": "👎 Got it, less like this",
}
_FB_PREFIX = "fb:"
_FB_NOOP = "fb:x"


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Truncate to at most max_bytes of UTF-8 without splitting a character."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def _encode_feedback(code: str, artist: str) -> str:
    """callback_data = fb:<l|k|d>:<artist truncated to fit 64 bytes>."""
    head = f"{_FB_PREFIX}{code}:"
    budget = CALLBACK_DATA_LIMIT - len(head.encode("utf-8"))
    return head + _truncate_utf8(artist, budget)


def _decode_feedback(data: str) -> tuple[str, str] | None:
    """Return (verdict, artist) or None for malformed / no-op data."""
    if not data or not data.startswith(_FB_PREFIX):
        return None
    parts = data.split(":", 2)
    if len(parts) != 3:
        return None
    verdict = FEEDBACK_VERDICTS.get(parts[1])
    artist = parts[2].strip()
    if verdict is None or not artist:
        return None
    return verdict, artist


def _resolve_feedback_artist(slate: dict[str, dict] | None, artist: str) -> str:
    """Map a (possibly truncated) callback artist back to the slate's full name."""
    if not slate:
        return artist
    key = artist.lower()
    entry = slate.get(key)
    if entry is None:
        matches = [v for k, v in slate.items() if k.startswith(key)]
        if len(matches) == 1:
            entry = matches[0]
    if entry and entry.get("artist_name"):
        return entry["artist_name"]
    return artist


def _feedback_keyboard(artist: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("❤️ Love it", callback_data=_encode_feedback("l", artist)),
        InlineKeyboardButton("👂 Know it", callback_data=_encode_feedback("k", artist)),
        InlineKeyboardButton("👎 Not for me", callback_data=_encode_feedback("d", artist)),
    ]])


# --- Mix setting --------------------------------------------------------------

MIX_LABELS = {"balanced": "Balanced", "deep": "Deep cuts", "safe": "Familiar"}
MIX_ALIASES = {
    "balanced": "balanced", "balance": "balanced", "default": "balanced",
    "deep": "deep", "deepcuts": "deep", "deep-cuts": "deep", "obscure": "deep",
    "safe": "safe", "familiar": "safe",
}
MIX_DESCRIPTIONS = {
    "balanced": "a mix of under-the-radar and better-known names",
    "deep": "mostly deep cuts, the stuff almost nobody's heard",
    "safe": "more familiar names, closer to what you already know",
}


def _parse_mix(arg: str) -> str | None:
    return MIX_ALIASES.get(arg.strip().lower().replace(" ", ""))


def _mix_keyboard(current: str) -> InlineKeyboardMarkup:
    buttons = []
    for value in ("balanced", "deep", "safe"):
        label = MIX_LABELS[value]
        if value == current:
            label = f"✓ {label}"
        buttons.append(InlineKeyboardButton(label, callback_data=f"mix:{value}"))
    return InlineKeyboardMarkup([buttons])


# ---------------------------------------------------------------------------
# Link lookups
# ---------------------------------------------------------------------------


async def _bandcamp_album_lookup(artist_name: str, album_name: str) -> str | None:
    """Search Bandcamp for a specific album. Returns the album page URL or None.

    Bandcamp currently answers scripted requests with a bot-check page; when it
    does (or the shared client has already seen one), treat it as not found.
    """
    if not bandcamp_available():
        return None
    import httpx
    from selectolax.parser import HTMLParser
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=True) as client:
            resp = await client.get("https://bandcamp.com/search", params={
                "q": f"{artist_name} {album_name}",
                "item_type": "a",
            }, headers={"User-Agent": "Mozilla/5.0"})
            if "Client Challenge" in resp.text:
                return None
            tree = HTMLParser(resp.text)
            for el in tree.css(".result-info"):
                heading = el.css_first(".heading a")
                subhead = el.css_first(".subhead")
                if not heading:
                    continue
                result_title = heading.text(strip=True).lower()
                result_artist = (subhead.text(strip=True).lower() if subhead else "").replace("by ", "")
                # Verify it's the right album + artist
                if (album_name.lower() in result_title or result_title in album_name.lower()) and \
                   (artist_name.lower() in result_artist or result_artist in artist_name.lower()):
                    url = heading.attributes.get("href", "")
                    # Strip tracking params
                    if "?" in url:
                        url = url.split("?")[0]
                    return url
    except Exception:
        pass
    return None


async def _itunes_album_lookup(artist_name: str, album_name: str) -> dict | None:
    """Quick iTunes lookup for a specific album. Returns {url, artwork} or None."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get("https://itunes.apple.com/search", params={
                "term": f"{artist_name} {album_name}",
                "entity": "album",
                "limit": 3,
            })
            data = resp.json()
            artist_lower = artist_name.lower()
            album_lower = album_name.lower()
            for r in data.get("results", []):
                result_artist = r.get("artistName", "").lower()
                result_album = r.get("collectionName", "").lower()
                if (artist_lower in result_artist or result_artist in artist_lower) and \
                   (album_lower in result_album or result_album in album_lower):
                    artwork = r.get("artworkUrl100", "").replace("100x100", "600x600")
                    return {
                        "url": r.get("collectionViewUrl"),
                        "artwork": artwork,
                    }
    except Exception:
        pass
    return None


async def _format_block(block: str) -> tuple[str, str]:
    """Format one block. Returns (preview_prefix, body).

    The prefix is the zero-width-space preview link (album art via link preview);
    it is empty for conversational blocks and is dropped when a block goes out
    as a photo card.
    """
    if not _is_recommendation(block):
        # Just strip orphan plain-text link mentions and return
        block = re.sub(r"\n?•?\s*Bandcamp\s*$", "", block, flags=re.MULTILINE)
        block = re.sub(r"\n?•?\s*Apple Music\s*$", "", block, flags=re.MULTILINE)
        block = re.sub(r"\n?•?\s*Spotify\s*$", "", block, flags=re.MULTILINE)
        return "", block.rstrip()

    artist_name = _extract_artist_name(block)
    if not artist_name:
        return "", block

    # Extract "Start with:" album name
    album_match = re.search(r"(?:\*?Start with\*?[:\s]+)([^\n]+)", block, re.IGNORECASE)
    album_name = album_match.group(1).strip().strip("*_") if album_match else None

    # Extract existing Bandcamp URL if present
    bc_match = re.search(r"https?://[^\s\)]+bandcamp\.com[^\s\)]*", block)
    bandcamp_url = bc_match.group(0) if bc_match else None

    # Remove ALL link text the LLM might have written — complete or partial
    # We rebuild links from scratch, so nuke everything link-related
    block = re.sub(r"\n?•?\s*\[?Bandcamp\]?\(?[^\)\n]*\)?\s*$", "", block, flags=re.MULTILINE)
    block = re.sub(r"\n?•?\s*\[?Apple Music\]?\(?[^\)\n]*\)?\s*$", "", block, flags=re.MULTILINE)
    block = re.sub(r"\n?•?\s*\[?Spotify\]?\(?[^\)\n]*\)?\s*$", "", block, flags=re.MULTILINE)
    block = re.sub(r"\n?https?://[^\s]*bandcamp\.com[^\s]*", "", block)
    block = re.sub(r"\n?https?://[^\s]*apple\.com[^\s]*", "", block)
    block = re.sub(r"\n?https?://[^\s]*spotify\.com[^\s]*", "", block)

    # Look up the specific album on both Bandcamp and iTunes
    apple_music_url = None
    bc_album_url = None
    itunes_artwork = None

    if album_name:
        bc_result, itunes_result = await asyncio.gather(
            _bandcamp_album_lookup(artist_name, album_name),
            _itunes_album_lookup(artist_name, album_name),
        )
        bc_album_url = bc_result
        if itunes_result:
            apple_music_url = itunes_result.get("url")
            itunes_artwork = itunes_result.get("artwork")

    final_bc = bc_album_url or bandcamp_url

    links = _music_links(artist_name, album_name, final_bc, apple_music_url)

    # Bold the artist name — use *single asterisk* for Telegram Markdown V1
    # Remove any ** the LLM added (invalid in V1)
    block = block.replace(f"**{artist_name}**", artist_name)
    # Add *single* bold
    if f"*{artist_name}*" not in block:
        block = block.replace(artist_name, f"*{artist_name}*", 1)

    # Preview link — Bandcamp album pages render rich previews with album art.
    # Fall back to iTunes artwork URL if no Bandcamp page.
    prefix = ""
    if bc_album_url:
        prefix = f"[​]({bc_album_url})\n"
    elif itunes_artwork:
        prefix = f"[​]({itunes_artwork})\n"

    return prefix, block.rstrip() + "\n\n" + links


async def _append_music_links(block: str) -> str:
    """Replace raw Bandcamp/Apple Music text with formatted bulleted links.

    Only processes blocks that look like actual recommendations (have artist — hook
    format plus Start with or Score). Conversational blocks pass through unchanged.
    """
    prefix, body = await _format_block(block)
    return prefix + body


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------


async def _safe_send(
    bot: Any,
    chat_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Send with Markdown, falling back to plain text if Markdown fails.

    Forbidden (user blocked the bot) is re-raised so callers can react to it.
    """
    text = _clean_markdown(text)
    logger.info("SENDING TO TELEGRAM:\n%s", text)
    try:
        await bot.send_message(
            chat_id=chat_id, text=text, parse_mode=ParseMode.MARKDOWN, reply_markup=reply_markup,
        )
    except Forbidden:
        raise
    except Exception as e:
        logger.warning("Markdown parse failed (%s), sending plain text:\n%s", e, text)
        await bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)


async def _safe_reply(update: Update, text: str) -> None:
    """Reply in the update's chat with Markdown, falling back to plain text."""
    await _safe_send(update.get_bot(), update.effective_chat.id, text)


def _cover_candidates(entry: dict | None, block: str, prefix: str) -> list[str]:
    """Image URLs to try for a card, best first.

    1. The cover of the album the model actually recommended ("Start with"),
       matched against the slate entry's album_covers.
    2. The entry's default cover_url.
    3. The iTunes artwork found while building links (carried in the prefix).
    Any of these can fail to load, so the caller tries them in order.
    """
    urls: list[str] = []

    if entry:
        album_match = re.search(r"(?:\*?Start with\*?[:\s]+)([^\n]+)", block, re.IGNORECASE)
        album = album_match.group(1).strip().strip("*_ ") if album_match else ""
        covers = entry.get("album_covers") or {}
        if album and covers:
            def norm(t: str) -> str:
                return re.sub(r"\s*\(\d{4}\)\s*$", "", t).strip().lower()

            best_url, best_score = None, 0
            for title, url in covers.items():
                score = fuzz.ratio(norm(album), norm(title))
                if score > best_score:
                    best_url, best_score = url, score
            if best_url and best_score >= 80:
                urls.append(best_url)
        if entry.get("cover_url"):
            urls.append(entry["cover_url"])

    art = re.search(r"\]\((https?://[^)\s]+)\)", prefix or "")
    if art and "bandcamp.com" not in art.group(1):
        urls.append(art.group(1))

    seen: set[str] = set()
    return [u for u in urls if u and not (u in seen or seen.add(u))]


async def _send_block(bot: Any, chat_id: int, block: str, slate: dict[str, dict] | None) -> None:
    """Send one block: photo card when a cover image loads, else text. Buttons on recs."""
    is_rec = _is_recommendation(block)
    artist = _extract_artist_name(block) if is_rec else ""
    entry = _lookup_slate(slate, artist) if artist else None

    prefix, body = await _format_block(block)
    keyboard = None
    if is_rec and artist:
        keyboard = _feedback_keyboard((entry or {}).get("artist_name") or artist)

    covers = _cover_candidates(entry, block, prefix) if is_rec else []
    body_md = _clean_markdown(body)
    fits = _fits_caption(body_md)
    display = (entry or {}).get("artist_name") or artist

    for cover_url in covers:
        try:
            if fits:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=cover_url,
                    caption=body_md,
                    parse_mode=ParseMode.MARKDOWN,
                    reply_markup=keyboard,
                )
            else:
                # Caption too long: photo with the artist name, then the full text.
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=cover_url,
                    caption=f"*{_escape_md(display)}*",
                    parse_mode=ParseMode.MARKDOWN,
                )
                await _safe_send(bot, chat_id, body, reply_markup=keyboard)
            return
        except Forbidden:
            raise
        except Exception as e:
            logger.warning("Photo card failed (%s); trying next image or text", type(e).__name__)

    await _safe_send(bot, chat_id, prefix + body, reply_markup=keyboard)


async def _send_to_agent(
    session: DiscoverySession,
    text: str,
    chat: object | None = None,
    *,
    bot: Any = None,
    user_id: int | None = None,
) -> str:
    """Send a message to the agent and collect the full text response."""
    chunks: list[str] = []
    discovery_notified = False

    async for event in session.send_message(text):
        if event.type == "text_delta":
            chunks.append(event.text)
        elif event.type == "tool_start" and event.tool_name == "discover_artists":
            if chat and not discovery_notified:
                discovery_notified = True
                try:
                    await chat.send_action("typing")
                    await chat.send_message(
                        "Searching for new music for you... this can take up to a minute."
                    )
                except Exception:
                    pass
        elif event.type == "tool_result" and event.tool_name == "discover_artists":
            if (event.text or "").startswith("No candidates found"):
                alert_bot = bot
                if alert_bot is None and chat is not None:
                    try:
                        alert_bot = chat.get_bot()
                    except Exception:
                        alert_bot = None
                _fire_alert(
                    alert_bot,
                    "empty_discovery",
                    f"Discovery came back empty for user {user_id}: {event.text}",
                )

    return "".join(chunks)


async def _send_response(
    bot: Any,
    chat_id: int,
    session: DiscoverySession | None,
    response: str,
    user_id: int | str | None = None,
) -> None:
    """Send a response, splitting recommendations into individual messages/cards."""
    if not response:
        await bot.send_message(chat_id=chat_id, text="Hmm, I didn't get a response. Try again.")
        return

    # Split response into blocks — try --- separators, then double-newline before "Artist —"
    blocks = _split_recommendations(response)

    if len(blocks) <= 1:
        fallback_blocks = re.split(r"\n\n(?=\S+\s*[—–-]\s*)", response)
        if len(fallback_blocks) >= 2:
            blocks = [b.strip() for b in fallback_blocks if b.strip()]

    # Load profile artists to filter — only the user's OWN known artists
    # Past recommendations are filtered at the engine level, not here
    profile_names: set[str] = set()
    if user_id is not None:
        profile = await _storage.load_profile(str(user_id))
        if profile:
            profile_names = {a.name.lower() for a in profile.known_artists}

    slate = getattr(session, "last_slate", None) or {}

    for block in blocks:
        if not block:
            continue

        # Strip leading/trailing --- separators from the block
        block = re.sub(r"^-{3,}\s*\n?", "", block).strip()
        block = re.sub(r"\n?-{3,}\s*$", "", block).strip()
        if not block:
            continue

        # Filter: skip blocks recommending artists already in the user's profile
        if profile_names:
            first_line = block.strip().split("\n")[0]
            artist_check = re.sub(r"^\d+\.\s*", "", first_line)
            artist_check = re.split(r"\s*[—–]\s*", artist_check)[0].strip().strip("*")
            if artist_check.lower() in profile_names:
                logger.info("Filtered profile artist from output: %s", artist_check)
                continue

        await _send_block(bot, chat_id, block, slate)
        await asyncio.sleep(0.3)


def _returning_user_primer(user_id: int, profile_json: str) -> str:
    return (
        f"[SYSTEM] Returning user (user_id: {user_id}). Their existing taste profile:\n\n"
        f"{profile_json}\n\n"
        f"SKIP Phase 1 entirely. Phase 1 is DONE. "
        f"If they say 'yes', 'recommend', ask for music, or anything that means "
        f"'find me something' — call discover_artists IMMEDIATELY with tags from "
        f"their profile. Do NOT ask clarifying questions. Just search. "
        f"If they type an artist name, call get_discography. "
        f"After presenting recommendations, call save_recommendations_md "
        f"with user_id='{user_id}'. "
        f"Do NOT respond to this system message."
    )


# ---------------------------------------------------------------------------
# Command handlers (registered wrapped in _guarded; call each other unwrapped)
# ---------------------------------------------------------------------------


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start command."""
    user_id = update.effective_user.id

    await _drop_session(user_id)
    session = await _get_session(user_id)

    # Check for existing taste profile
    existing_profile = await _storage.load_profile(str(user_id))

    if existing_profile:
        await _safe_reply(
            update,
            "Welcome back. I've got your taste profile from last time.\n\n"
            "Paste a *Spotify*, *Apple Music*, or *Bandcamp* link "
            "to expand your profile — or just tell me what you've been into lately.\n\n"
            "Type any artist's name to see their full discography.\n\n"
            "/mix sets how deep the picks go. /weekly on gets you fresh picks every Friday.",
        )

        # Prime the LLM with the existing profile
        profile_json = existing_profile.model_dump_json(indent=2)
        await _send_to_agent(
            session,
            _returning_user_primer(user_id, profile_json),
            bot=context.bot,
            user_id=user_id,
        )
    else:
        await _safe_reply(
            update,
            "Hey, welcome. I'm here to help you find music you'll actually love.\n\n"
            "To get started, paste a *Spotify*, *Apple Music*, or *Bandcamp* link "
            "and I'll build your taste profile from it — or just start telling me what you like "
            "and we can build your profile from there.\n\n"
            "Type any artist's name to see their full discography.\n\n"
            "Your taste profile saves automatically so you can always come back for more.\n\n"
            "/mix sets how deep the picks go. /weekly on gets you fresh picks every Friday.",
        )


async def cmd_new(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /new command — fresh discovery round."""
    user_id = update.effective_user.id
    existing = _sessions.get(user_id)
    if existing is not None:
        await existing.reset()
    session = await _get_session(user_id)

    response = await _send_to_agent(
        session,
        "[SYSTEM] The user wants a fresh discovery round. Ask what direction "
        "they want to explore this time.",
        bot=context.bot,
        user_id=user_id,
    )
    await _safe_reply(update, response)


async def cmd_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /save command — save last recommendations."""
    user_id = str(update.effective_user.id)
    session = await _get_session(update.effective_user.id)

    await _send_to_agent(
        session,
        "[SYSTEM] Call save_recommendations_md now with user_id='" + user_id + "' "
        "and the recommendations you just presented. Include artist_name, "
        "start_with_album, and score for each one. Do NOT respond with anything "
        "other than confirming the save.",
        bot=context.bot,
        user_id=update.effective_user.id,
    )
    await _safe_reply(update, "Saved!")


async def cmd_saved(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /saved command — show past recommendations."""
    from src.config import RECOMMENDATIONS_DIR
    import json as _json

    user_id = str(update.effective_user.id)
    json_path = RECOMMENDATIONS_DIR / f"{user_id}.json"

    if not json_path.exists():
        await _safe_reply(update, "No saved recommendations yet. Ask for some first!")
        return

    try:
        data = _json.loads(json_path.read_text())
        recs = data.get("recommendations", [])
    except Exception:
        await _safe_reply(update, "Could not load saved recommendations.")
        return

    if not recs:
        await _safe_reply(update, "No saved recommendations yet.")
        return

    # Format as a single list
    lines = [f"*Your saved recommendations ({len(recs)})*\n"]
    for r in recs:
        artist = r.get("artist_name", "?")
        album = r.get("start_with_album", "")
        score = r.get("score")
        line = f"**{artist}**"
        if album:
            line += f" — {album}"
        if score:
            line += f" ({score}/10)"
        lines.append(line)

    text = "\n".join(lines)
    if len(text) > 4000:
        for i in range(0, len(text), 4000):
            await _safe_reply(update, text[i : i + 4000])
    else:
        await _safe_reply(update, text)


async def cmd_taste(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /taste command — show the user their taste fingerprint."""
    user_id = str(update.effective_user.id)
    profile = await _storage.load_profile(user_id)

    if not profile or not profile.known_artists:
        await _safe_reply(
            update,
            "No taste profile yet. Paste a Spotify, Apple Music, or Bandcamp link to build one.",
        )
        return

    await update.message.chat.send_action("typing")

    from src.tools.taste_analysis import analyze_taste
    import json as _json

    analysis = await analyze_taste(profile)

    if analysis.get("artist_count", 0) == 0:
        await _safe_reply(update, "Your profile is empty. Import a playlist to get started.")
        return

    # Give the LLM structured data and ask it to write a tight taste summary
    session = await _get_session(update.effective_user.id)
    analysis_json = _json.dumps(analysis, indent=2)

    response = await _send_to_agent(
        session,
        f"[SYSTEM] The user typed /taste. Write a taste fingerprint based on this analysis data. "
        f"Do NOT use the tools. Just write.\n\n"
        f"Analysis:\n{analysis_json}\n\n"
        f"Rules for this response:\n"
        f"1. Keep it under 150 words. Be specific, not generic.\n"
        f"2. Open with a sharp observation about what connects their taste — not genre labels.\n"
        f"3. Mention 3-4 specific artists from their library to ground it.\n"
        f"4. If there are tensions (e.g. hip-hop + post-rock), call them out as interesting.\n"
        f"5. End with: 'Something off? Tell me what I'm missing.'\n"
        f"6. Do NOT flatter. Do NOT say 'sophisticated' or 'eclectic' or 'diverse'. "
        f"Be matter-of-fact, like a friend who actually knows music.\n"
        f"7. Include the artist count and underground ratio as a one-liner at the end, "
        f"formatted like: '{analysis['artist_count']} artists · "
        f"{'mostly underground' if analysis['underground_ratio'] > 0.5 else 'mixed underground/mainstream'}'\n"
        f"8. Do NOT write any links.",
        bot=context.bot,
        user_id=update.effective_user.id,
    )

    await _safe_reply(update, response)


async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /clear command — wipe profile and recommendations to start fresh."""
    from src.config import PROFILES_DIR, RECOMMENDATIONS_DIR

    user_id = str(update.effective_user.id)

    deleted = []
    for directory, label in [(PROFILES_DIR, "profile"), (RECOMMENDATIONS_DIR, "recommendations")]:
        for ext in [".json", ".md"]:
            path = directory / f"{user_id}{ext}"
            if path.exists():
                path.unlink()
                deleted.append(f"{label}{ext}")

    # Also kill the in-memory session
    await _drop_session(update.effective_user.id)

    if deleted:
        await _safe_reply(update, f"Cleared: {', '.join(deleted)}. You're starting fresh.\n\nHit /start to begin.")
    else:
        await _safe_reply(update, "Nothing to clear — you don't have a saved profile yet.\n\nHit /start to begin.")


async def cmd_debug(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Temporary debug command — show what's stored for this user."""
    from src.config import PROFILES_DIR, RECOMMENDATIONS_DIR

    user_id = str(update.effective_user.id)
    lines = [f"*Debug for user {user_id}*\n"]

    # Check profile
    profile_path = PROFILES_DIR / f"{user_id}.json"
    lines.append(f"Profile path: `{profile_path}`")
    lines.append(f"Profile exists: {profile_path.exists()}")
    if profile_path.exists():
        size = os.path.getsize(profile_path)
        lines.append(f"Profile size: {size} bytes")
        profile = await _storage.load_profile(user_id)
        if profile:
            lines.append(f"Artists: {len(profile.known_artists)}")
            names = [a.name for a in profile.known_artists[:10]]
            lines.append(f"First 10: {', '.join(names)}")

    # Check recommendations
    rec_path = RECOMMENDATIONS_DIR / f"{user_id}.json"
    lines.append(f"\nRecs path: `{rec_path}`")
    lines.append(f"Recs exists: {rec_path.exists()}")
    if rec_path.exists():
        import json
        data = json.loads(rec_path.read_text())
        recs = data.get("recommendations", [])
        lines.append(f"Saved recs: {len(recs)}")

    # List all files in data dir
    lines.append(f"\nProfiles dir contents:")
    if PROFILES_DIR.exists():
        for f in sorted(PROFILES_DIR.iterdir()):
            lines.append(f"  {f.name} ({os.path.getsize(f)} bytes)")
    else:
        lines.append("  DIR DOES NOT EXIST")

    await _safe_reply(update, "\n".join(lines))


async def cmd_feedback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /feedback command — forward user's feedback to the founder."""
    user = update.effective_user
    feedback_text = " ".join(context.args) if context.args else ""

    if not feedback_text:
        _awaiting_feedback.add(user.id)
        await update.message.reply_text("What's on your mind? Type your feedback and I'll pass it along.")
        return

    # Forward to founder
    username = f"@{user.username}" if user.username else user.first_name
    forward_msg = (
        f"📬 *Feedback from {username}* (ID: {user.id})\n\n"
        f"{feedback_text}"
    )
    try:
        bot = update.get_bot()
        await bot.send_message(chat_id=FEEDBACK_CHAT_ID, text=forward_msg, parse_mode=ParseMode.MARKDOWN)
    except Exception:
        logger.exception("Failed to forward feedback to admin")

    await update.message.reply_text("Thanks! Your feedback has been sent to the team.")


async def cmd_playlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /playlist command — import from Apple Music or Bandcamp URL."""
    from src.discovery.playlist_import import import_from_url

    url = " ".join(context.args).strip() if context.args else ""

    if not url:
        await _safe_reply(
            update,
            "Send a playlist or collection URL after the command:\n\n"
            "• `/playlist https://music.apple.com/us/playlist/...`\n"
            "• `/playlist https://bandcamp.com/yourusername`",
        )
        return

    await update.message.reply_text("Importing your playlist... one moment.")

    result = await import_from_url(url)

    if result.error:
        await _safe_reply(update, f"Import failed: {result.error}")
        return

    if not result.artists:
        await _safe_reply(update, "Couldn't find any artists in that link. Make sure it's a public playlist.")
        return

    # Format the artist list for the LLM
    artist_names = [a.name for a in result.artists]
    count = len(artist_names)
    preview = ", ".join(artist_names[:10])
    if count > 10:
        preview += f", and {count - 10} more"

    await _safe_reply(
        update,
        f"Found *{count} artists* from {result.source.replace('_', ' ').title()}"
        + (f" — _{result.playlist_name}_" if result.playlist_name else "")
        + f"\n\n{preview}\n\nBuilding your taste profile from this...",
    )

    # Save artists directly to profile — NO LLM involvement to prevent hallucination
    user_id = update.effective_user.id
    session = await _get_session(user_id)

    from src.models.taste_profile import ArtistProfile, TasteProfile

    existing = await _storage.load_profile(str(user_id))

    if existing:
        # Add new artists to existing profile
        existing_names = {a.name.lower() for a in existing.known_artists}
        added = []
        for a in result.artists:
            if a.name.lower() not in existing_names:
                existing.known_artists.append(ArtistProfile(name=a.name, genres=a.genres))
                existing_names.add(a.name.lower())
                added.append(a.name)
        await _storage.save_profile(existing)

        total = len(existing.known_artists)
        if added:
            added_preview = ", ".join(added[:10])
            if len(added) > 10:
                added_preview += f", and {len(added) - 10} more"
            new_word = "artist" if len(added) == 1 else "artists"
            await _safe_reply(
                update,
                f"Got it — {len(added)} new {new_word} added: {added_preview}\n\n"
                f"Your profile now has {total} artists total. Want me to find you something new?",
            )
        else:
            await _safe_reply(
                update,
                f"You already know all {count} artists from that playlist ({total} in your profile). "
                f"Want me to find you something similar but new?",
            )
    else:
        # Create new profile from imported artists
        profile = TasteProfile(
            user_id=str(user_id),
            known_artists=[ArtistProfile(name=a.name, genres=a.genres) for a in result.artists],
            summary=f"Profile built from {result.source.replace('_', ' ')} import: {result.playlist_name}",
        )
        await _storage.save_profile(profile)

        artist_preview = ", ".join(a.name for a in result.artists[:8])
        if len(result.artists) > 8:
            artist_preview += f", and {len(result.artists) - 8} more"
        await _safe_reply(
            update,
            f"Built your taste profile from {len(result.artists)} artists: {artist_preview}\n\n"
            f"Want me to find you something new based on this?",
        )

    # Prime the LLM with the updated profile so it knows what the user likes
    updated_profile = await _storage.load_profile(str(user_id))
    if updated_profile:
        profile_json = updated_profile.model_dump_json(indent=2)
        await _send_to_agent(
            session,
            f"[SYSTEM] User imported a playlist (user_id: {user_id}). Updated profile:\n\n{profile_json}\n\n"
            f"Phase 1 is DONE. Do NOT ask profiling questions. "
            f"If the user says 'yes', 'yeah', 'sure', 'go', or anything affirmative, "
            f"call discover_artists IMMEDIATELY with tags from their profile. "
            f"Do NOT ask what direction or what kind of music. Just search. "
            f"After presenting recommendations, call save_recommendations_md "
            f"with user_id='{user_id}'.",
            bot=context.bot,
            user_id=user_id,
        )


async def cmd_discography(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /discography command — look up an artist's full catalog."""
    artist_name = " ".join(context.args).strip() if context.args else ""

    if not artist_name:
        await _safe_reply(
            update,
            "Type an artist name after the command:\n\n"
            "• `/discography Kendrick Lamar`\n"
            "• `/discography JPEGMAFIA`\n"
            "• `/discography clipping.`",
        )
        return

    user_id = update.effective_user.id
    session = await _get_session(user_id)
    await update.message.chat.send_action("typing")

    response = await _send_to_agent(
        session,
        f"Show me the discography for {artist_name}",
        chat=update.message.chat,
        bot=context.bot,
        user_id=user_id,
    )
    await _send_response(context.bot, update.effective_chat.id, session, response, user_id)


async def _current_mix(user_id: int) -> str:
    profile = await _storage.load_profile(str(user_id))
    mix = getattr(profile, "mix_preference", None) if profile else None
    return mix if mix in MIX_LABELS else "balanced"


async def cmd_mix(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /mix — show or set how deep recommendations go."""
    user_id = update.effective_user.id
    arg = " ".join(context.args).strip() if context.args else ""

    if not arg:
        current = await _current_mix(user_id)
        await update.message.reply_text(
            f"Your mix is set to {MIX_LABELS[current]}: {MIX_DESCRIPTIONS[current]}.\n\n"
            "Pick one to change it:",
            reply_markup=_mix_keyboard(current),
        )
        return

    mix = _parse_mix(arg)
    if mix is None:
        await update.message.reply_text(
            "Pick one of: /mix balanced, /mix deep, or /mix safe."
        )
        return

    await _storage.set_mix_preference(str(user_id), mix)
    await update.message.reply_text(
        f"Mix set to {MIX_LABELS[mix]}: {MIX_DESCRIPTIONS[mix]}. Applies from your next round."
    )


async def cmd_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /weekly — opt in/out of Friday picks."""
    user_id = update.effective_user.id
    arg = (context.args[0].strip().lower() if context.args else "")

    if not arg:
        profile = await _storage.load_profile(str(user_id))
        enabled = bool(getattr(profile, "weekly_picks", False)) if profile else False
        status = "on" if enabled else "off"
        await update.message.reply_text(
            f"Weekly picks are {status}. When they're on, I send a fresh round every Friday.\n\n"
            "/weekly on or /weekly off to change it."
        )
        return

    if arg in ("on", "yes", "enable", "start"):
        await _storage.set_weekly_picks(str(user_id), True)
        await update.message.reply_text(
            "Weekly picks are on. Look out for a fresh round every Friday. /weekly off to stop."
        )
    elif arg in ("off", "no", "disable", "stop"):
        await _storage.set_weekly_picks(str(user_id), False)
        await update.message.reply_text("Weekly picks are off. /weekly on whenever you want them back.")
    else:
        await update.message.reply_text("Use /weekly on or /weekly off.")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle regular text messages."""
    user_id = update.effective_user.id
    text = update.message.text.strip()

    # Check if user is responding to a /feedback prompt
    if user_id in _awaiting_feedback:
        _awaiting_feedback.discard(user_id)
        # Send feedback directly
        user = update.effective_user
        username = f"@{user.username}" if user.username else user.first_name
        forward_msg = f"📬 *Feedback from {username}* (ID: {user.id})\n\n{text}"
        try:
            bot = update.get_bot()
            await bot.send_message(chat_id=FEEDBACK_CHAT_ID, text=forward_msg, parse_mode=ParseMode.MARKDOWN)
        except Exception:
            logger.exception("Failed to forward feedback")
        await update.message.reply_text("Thanks, passed it along.")
        return

    # Auto-detect playlist URLs in regular messages
    from src.discovery.playlist_import import detect_url_type
    if detect_url_type(text):
        # Treat it as a /playlist command (context is per-update, so this is race-free)
        context.args = [text]
        await cmd_playlist(update, context)
        return

    session = await _get_session(user_id)
    await update.message.chat.send_action("typing")

    pending = _pending_feedback.pop(user_id, None)
    prompt = text
    if pending:
        labels = {
            "love": 'loved "{name}"',
            "known": 'marked "{name}" as already known',
            "dislike": 'marked "{name}" as not for them',
        }
        parts = [labels.get(v, 'rated "{name}"').format(name=n) for n, v in pending.values()]
        prompt = (
            "[SYSTEM update from buttons since your last reply: the user "
            + "; ".join(parts)
            + ". Factor these reactions into your response and next picks.]\n\n"
            + text
        )

    # Errors propagate to _guarded, which alerts the admin chat and replies politely.
    response = await _send_to_agent(
        session, prompt, chat=update.message.chat, bot=context.bot, user_id=user_id,
    )
    await _send_response(context.bot, update.effective_chat.id, session, response, user_id)


# ---------------------------------------------------------------------------
# Callback-query handlers (inline buttons)
# ---------------------------------------------------------------------------


async def on_feedback_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Record ❤️ / 👂 / 👎 on a recommendation. Works after restarts: the artist
    travels in callback_data; the in-memory slate only restores truncated names."""
    query = update.callback_query
    try:
        await query.answer()
    except Exception:
        pass

    decoded = _decode_feedback(query.data or "")
    if decoded is None:
        return
    verdict, artist = decoded
    user_id = update.effective_user.id

    async with _get_user_lock(user_id):
        _touch(user_id)
        session = _sessions.get(user_id)
        artist = _resolve_feedback_artist(getattr(session, "last_slate", None), artist)
        await _storage.record_feedback(str(user_id), artist, verdict)
        _pending_feedback.setdefault(user_id, {})[artist.lower()] = (artist, verdict)

    logger.info("Feedback recorded: user=%d verdict=%s artist=%s", user_id, verdict, artist)
    try:
        await query.edit_message_reply_markup(
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton(FEEDBACK_SAVED_LABELS[verdict], callback_data=_FB_NOOP)
            ]])
        )
    except Exception as e:
        logger.debug("Could not edit feedback keyboard: %s", type(e).__name__)


async def on_mix_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the Balanced / Deep cuts / Familiar buttons from /mix."""
    query = update.callback_query
    try:
        await query.answer()
    except Exception:
        pass

    mix = _parse_mix((query.data or "").split(":", 1)[-1])
    if mix is None:
        return
    user_id = update.effective_user.id

    async with _get_user_lock(user_id):
        _touch(user_id)
        await _storage.set_mix_preference(str(user_id), mix)

    try:
        await query.edit_message_text(
            f"Mix set to {MIX_LABELS[mix]}: {MIX_DESCRIPTIONS[mix]}. Applies from your next round.",
            reply_markup=_mix_keyboard(mix),
        )
    except Exception as e:
        logger.debug("Could not edit mix message: %s", type(e).__name__)


# ---------------------------------------------------------------------------
# Weekly picks job
# ---------------------------------------------------------------------------


async def _deliver_weekly_picks(bot: Any, user_id: int) -> None:
    """Run one user's weekly picks under their lock and deliver as cards."""
    from src.agents.orchestrator import WEEKLY_PICKS_MESSAGE

    async with _get_user_lock(user_id):
        _touch(user_id)
        fresh = user_id not in _sessions
        session = await _get_session(user_id)
        if fresh:
            # A new session has no idea who this is: prime it like /start does.
            profile = await _storage.load_profile(str(user_id))
            if profile is not None:
                await _send_to_agent(
                    session,
                    _returning_user_primer(user_id, profile.model_dump_json(indent=2)),
                    bot=bot,
                    user_id=user_id,
                )
        response = await _send_to_agent(session, WEEKLY_PICKS_MESSAGE, bot=bot, user_id=user_id)
        if not response:
            _fire_alert(bot, "weekly_empty", f"Weekly picks produced no text for user {user_id}")
            return
        await _send_response(bot, user_id, session, response, user_id)
        _touch(user_id)


async def run_weekly_picks(bot: Any, pause: float = WEEKLY_PAUSE_BETWEEN_USERS_SECONDS) -> int:
    """Send weekly picks to every opted-in user, one at a time. Returns count delivered."""
    try:
        user_ids = await _storage.list_profiles()
    except Exception as e:
        logger.exception("Weekly picks: could not list profiles")
        _fire_alert(bot, "weekly_error", f"Could not list profiles: {type(e).__name__}: {e}")
        return 0

    delivered = 0
    first = True
    for raw_id in sorted(user_ids):
        if not str(raw_id).isdigit():
            continue
        try:
            profile = await _storage.load_profile(str(raw_id))
            if not profile or not getattr(profile, "weekly_picks", False):
                continue
            if not first:
                await asyncio.sleep(pause)
            first = False
            await _deliver_weekly_picks(bot, int(raw_id))
            delivered += 1
        except Forbidden:
            logger.info("User %s blocked the bot; turning weekly picks off", raw_id)
            try:
                await _storage.set_weekly_picks(str(raw_id), False)
            except Exception:
                logger.exception("Could not turn off weekly picks for %s", raw_id)
        except Exception as e:
            logger.exception("Weekly picks failed for user %s", raw_id)
            _fire_alert(bot, "weekly_error", f"Weekly picks failed for user {raw_id}: {type(e).__name__}: {e}")
    logger.info("Weekly picks delivered to %d user(s)", delivered)
    return delivered


async def _weekly_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await run_weekly_picks(context.bot)
    except Exception as e:
        logger.exception("Weekly picks job crashed")
        _fire_alert(context.bot, "weekly_error", f"Weekly job crashed: {type(e).__name__}: {e}")


# ---------------------------------------------------------------------------
# App lifecycle
# ---------------------------------------------------------------------------


def _cleanup_junk_profiles() -> None:
    """Remove profile files created by LLM hallucination (non-numeric IDs).

    Preserves Telegram user IDs (digits) and HTTP API account IDs (u_<12 alnum>).
    """
    from src.config import PROFILES_DIR
    if not PROFILES_DIR.exists():
        return
    for f in PROFILES_DIR.iterdir():
        name = f.stem
        if not (name.isdigit() or re.fullmatch(r"u_[a-z0-9]{12}", name)):
            logger.info("Removing junk profile: %s", f.name)
            f.unlink()


async def _post_init(app: Application) -> None:
    if app.job_queue is None:
        # No JobQueue: still expire idle sessions with a plain background task.
        task = asyncio.get_running_loop().create_task(_sweep_loop())
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)


async def _post_shutdown(app: Application) -> None:
    for user_id in list(_sessions):
        await _drop_session(user_id)
    try:
        from src.discovery.shared import close_shared_engine
        await close_shared_engine()
    except Exception:
        logger.exception("close_shared_engine failed during shutdown")


def build_application(token: str) -> Application:
    """Build the Application with handlers and jobs. Does not start polling."""
    app = (
        Application.builder()
        .token(token)
        .concurrent_updates(CONCURRENT_UPDATES)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )

    commands = [
        ("start", cmd_start),
        ("new", cmd_new),
        ("save", cmd_save),
        ("saved", cmd_saved),
        ("taste", cmd_taste),
        ("clear", cmd_clear),
        ("debug", cmd_debug),
        ("feedback", cmd_feedback),
        ("playlist", cmd_playlist),
        ("discography", cmd_discography),
        ("mix", cmd_mix),
        ("weekly", cmd_weekly),
    ]
    for name, handler in commands:
        app.add_handler(CommandHandler(name, _guarded(handler)))
    app.add_handler(CallbackQueryHandler(_guarded(on_feedback_button, lock=False), pattern=r"^fb:"))
    app.add_handler(CallbackQueryHandler(_guarded(on_mix_button, lock=False), pattern=r"^mix:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, _guarded(handle_message)))
    app.add_error_handler(_on_error)

    if app.job_queue is None:
        logger.warning(
            "JobQueue unavailable (install python-telegram-bot[job-queue]); "
            "weekly picks are disabled and idle sessions use a fallback sweeper."
        )
    else:
        app.job_queue.run_repeating(
            _sweep_job,
            interval=SESSION_SWEEP_INTERVAL_SECONDS,
            first=SESSION_SWEEP_INTERVAL_SECONDS,
            name="expire_idle_sessions",
        )
        app.job_queue.run_daily(
            _weekly_job,
            time=WEEKLY_PICKS_TIME,
            days=WEEKLY_PICKS_DAYS,
            name="weekly_picks",
        )
    return app


def main() -> None:
    _cleanup_junk_profiles()
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        print("Set TELEGRAM_BOT_TOKEN env var. Get one from @BotFather on Telegram.")
        return

    provider = os.environ.get("LLM_PROVIDER", "deepseek")
    key_var = {"anthropic": "ANTHROPIC_API_KEY", "deepseek": "DEEPSEEK_API_KEY", "openai": "OPENAI_API_KEY", "groq": "GROQ_API_KEY"}.get(provider)
    if key_var and not os.environ.get(key_var):
        print(f"Set {key_var} env var for the LLM provider.")
        return

    app = build_application(token)
    logger.info("Telegram bot starting (provider=%s)...", provider)
    app.run_polling()


if __name__ == "__main__":
    main()
