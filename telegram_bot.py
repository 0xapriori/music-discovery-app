"""Telegram bot interface for the music discovery agent.

Run with: DEEPSEEK_API_KEY=... TELEGRAM_BOT_TOKEN=... python3 telegram_bot.py

Get a bot token from @BotFather on Telegram.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from urllib.parse import quote

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from src.agents.orchestrator import DiscoverySession
from src.storage.file_storage import FileStorage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
# httpx logs every request URL at INFO, and Telegram URLs contain the bot token.
# Keep it at WARNING so the token never lands in the logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Feedback group chat ID
FEEDBACK_CHAT_ID = -5107213690

# Store one session per Telegram user
_sessions: dict[int, DiscoverySession] = {}

# Track users waiting to type feedback
_awaiting_feedback: set[int] = set()

# Storage for loading existing profiles
_storage = FileStorage()


def _music_links(
    artist_name: str,
    album_name: str | None = None,
    bandcamp_url: str | None = None,
    apple_music_url: str | None = None,
) -> str:
    """Generate bulleted music links for a specific album (or artist fallback)."""
    # Album-specific search if we have an album name
    search_term = f"{artist_name} {album_name}" if album_name else artist_name
    q = quote(search_term)

    apple = apple_music_url or f"https://music.apple.com/search?term={q}"
    bc_link = bandcamp_url or f"https://bandcamp.com/search?q={q}&item_type=a"
    spotify = f"https://open.spotify.com/search/{q}"

    lines = [
        f"• [Bandcamp]({bc_link})",
        f"• [Apple Music]({apple})",
        f"• [Spotify]({spotify})",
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


async def _bandcamp_album_lookup(artist_name: str, album_name: str) -> str | None:
    """Search Bandcamp for a specific album. Returns the album page URL or None."""
    import httpx
    from selectolax.parser import HTMLParser
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=True) as client:
            resp = await client.get("https://bandcamp.com/search", params={
                "q": f"{artist_name} {album_name}",
                "item_type": "a",
            }, headers={"User-Agent": "Mozilla/5.0"})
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


async def _append_music_links(block: str) -> str:
    """Replace raw Bandcamp/Apple Music text with formatted bulleted links.

    Only processes blocks that look like actual recommendations (have artist — hook
    format plus Start with or Score). Conversational blocks pass through unchanged.
    """
    block_lower = block.lower()

    # Must look like a recommendation — need BOTH an artist—hook first line
    # AND a "Start with" or "Score" line. Conversational text passes through.
    has_rec_markers = ("start with" in block_lower or "score" in block_lower)
    has_artist_hook = bool(re.search(r".+\s*[—–]\s*.+", block.split("\n")[0]))

    if not (has_rec_markers and has_artist_hook):
        # Just strip orphan plain-text link mentions and return
        block = re.sub(r"\n?•?\s*Bandcamp\s*$", "", block, flags=re.MULTILINE)
        block = re.sub(r"\n?•?\s*Apple Music\s*$", "", block, flags=re.MULTILINE)
        block = re.sub(r"\n?•?\s*Spotify\s*$", "", block, flags=re.MULTILINE)
        return block.rstrip()

    # Extract artist name — try bold first, then first line
    match = re.search(r"\*\*(.+?)\*\*", block)
    if match:
        artist_name = match.group(1)
    else:
        first_line = block.strip().split("\n")[0]
        artist_name = first_line

    artist_name = re.sub(r"^\d+\.\s*", "", artist_name)
    artist_name = re.split(r"\s*[—–]\s*", artist_name)[0].strip()
    if not artist_name:
        return block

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
        bc_task = _bandcamp_album_lookup(artist_name, album_name)
        itunes_task = _itunes_album_lookup(artist_name, album_name)
        bc_result, itunes_result = await asyncio.gather(bc_task, itunes_task)

        bc_album_url = bc_result
        if itunes_result:
            apple_music_url = itunes_result.get("url")
            itunes_artwork = itunes_result.get("artwork")

    final_bc = bc_album_url or bandcamp_url

    links = _music_links(artist_name, album_name, final_bc, apple_music_url)

    # Bold the artist name — use *single asterisk* for Telegram Markdown V1
    if artist_name:
        # Remove any ** the LLM added (invalid in V1)
        block = block.replace(f"**{artist_name}**", artist_name)
        # Add *single* bold
        if f"*{artist_name}*" not in block:
            block = block.replace(artist_name, f"*{artist_name}*", 1)

    # Prepend preview link — Bandcamp album pages render rich previews with album art
    # Fall back to iTunes artwork URL if no Bandcamp page
    prefix = ""
    if bc_album_url:
        prefix = f"[\u200b]({bc_album_url})\n"
    elif itunes_artwork:
        prefix = f"[\u200b]({itunes_artwork})\n"

    return prefix + block.rstrip() + "\n\n" + links


async def _get_session(user_id: int) -> DiscoverySession:
    """Get or create a DiscoverySession for a Telegram user."""
    if user_id not in _sessions:
        session = DiscoverySession(user_id=str(user_id))
        await session.start()
        _sessions[user_id] = session
    return _sessions[user_id]


async def _send_to_agent(
    session: DiscoverySession,
    text: str,
    chat: object | None = None,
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

    return "".join(chunks)


async def _send_response(update: Update, response: str) -> None:
    """Send a response, splitting recommendations into individual messages."""
    if not response:
        await update.message.reply_text("Hmm, I didn't get a response. Try again.")
        return

    # Split response into blocks — try --- separators, then double-newline before "Artist —"
    blocks = _split_recommendations(response)

    if len(blocks) <= 1:
        fallback_blocks = re.split(r"\n\n(?=\S+\s*[—–-]\s*)", response)
        if len(fallback_blocks) >= 2:
            blocks = [b.strip() for b in fallback_blocks if b.strip()]

    # Load profile artists to filter — only the user's OWN known artists
    # Past recommendations are filtered at the engine level, not here
    user_id = str(update.effective_user.id) if update.effective_user else None
    profile_names: set[str] = set()
    if user_id:
        profile = await _storage.load_profile(user_id)
        if profile:
            profile_names = {a.name.lower() for a in profile.known_artists}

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

        block = await _append_music_links(block)
        await _safe_reply(update, block)
        await asyncio.sleep(0.3)


async def _safe_reply(update: Update, text: str) -> None:
    """Send a reply with Markdown, falling back to plain text if Markdown fails."""
    # Strip orphan bullets
    text = re.sub(r"\n•\s*\n", "\n", text)
    text = re.sub(r"\n•\s*$", "", text)
    # Convert **double bold** to *single bold* for Telegram Markdown V1
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    # Log exactly what we're sending
    logger.info("SENDING TO TELEGRAM:\n%s", text)
    try:
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        logger.warning("Markdown parse failed (%s), sending plain text:\n%s", e, text)
        await update.message.reply_text(text)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start command."""
    user_id = update.effective_user.id

    if user_id in _sessions:
        await _sessions[user_id].close()
        del _sessions[user_id]

    session = await _get_session(user_id)

    # Check for existing taste profile
    existing_profile = await _storage.load_profile(str(user_id))

    if existing_profile:
        await _safe_reply(
            update,
            "Welcome back. I've got your taste profile from last time.\n\n"
            "Paste a *Spotify*, *Apple Music*, or *Bandcamp* link "
            "to expand your profile — or just tell me what you've been into lately.\n\n"
            "Type any artist's name to see their full discography.",
        )

        # Prime the LLM with the existing profile
        profile_json = existing_profile.model_dump_json(indent=2)
        await _send_to_agent(
            session,
            f"[SYSTEM] Returning user (user_id: {user_id}). Their existing taste profile:\n\n"
            f"{profile_json}\n\n"
            f"SKIP Phase 1 entirely. Phase 1 is DONE. "
            f"If they say 'yes', 'recommend', ask for music, or anything that means "
            f"'find me something' — call discover_artists IMMEDIATELY with tags from "
            f"their profile. Do NOT ask clarifying questions. Just search. "
            f"If they type an artist name, call get_discography. "
            f"After presenting recommendations, call save_recommendations_md "
            f"with user_id='{user_id}'. "
            f"Do NOT respond to this system message.",
        )
    else:
        await _safe_reply(
            update,
            "Hey, welcome. I'm here to help you find music you'll actually love.\n\n"
            "To get started, paste a *Spotify*, *Apple Music*, or *Bandcamp* link "
            "and I'll build your taste profile from it — or just start telling me what you like "
            "and we can build your profile from there.\n\n"
            "Type any artist's name to see their full discography.\n\n"
            "Your taste profile saves automatically so you can always come back for more.",
        )


async def cmd_new(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /new command — fresh discovery round."""
    user_id = update.effective_user.id
    if user_id in _sessions:
        await _sessions[user_id].reset()
    session = await _get_session(user_id)

    response = await _send_to_agent(
        session,
        "[SYSTEM] The user wants a fresh discovery round. Ask what direction "
        "they want to explore this time.",
    )
    await _safe_reply(update, response)


async def cmd_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /save command — save last recommendations."""
    user_id = str(update.effective_user.id)
    session = await _get_session(update.effective_user.id)

    response = await _send_to_agent(
        session,
        "[SYSTEM] Call save_recommendations_md now with user_id='" + user_id + "' "
        "and the recommendations you just presented. Include artist_name, "
        "start_with_album, and score for each one. Do NOT respond with anything "
        "other than confirming the save.",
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
    uid = update.effective_user.id
    if uid in _sessions:
        await _sessions[uid].close()
        del _sessions[uid]

    if deleted:
        await _safe_reply(update, f"Cleared: {', '.join(deleted)}. You're starting fresh.\n\nHit /start to begin.")
    else:
        await _safe_reply(update, "Nothing to clear — you don't have a saved profile yet.\n\nHit /start to begin.")


async def cmd_debug(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Temporary debug command — show what's stored for this user."""
    from src.config import PROFILES_DIR, RECOMMENDATIONS_DIR
    import os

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
    )
    await _send_response(update, response)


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
        # Treat it as a /playlist command
        context.args = [text]
        await cmd_playlist(update, context)
        return

    session = await _get_session(user_id)
    await update.message.chat.send_action("typing")


    try:
        response = await _send_to_agent(session, text, chat=update.message.chat)
    except Exception as e:
        logger.exception("Error processing message for user %d", user_id)
        response = f"Something went wrong: {e}"

    await _send_response(update, response)


def _cleanup_junk_profiles() -> None:
    """Remove profile files created by LLM hallucination (non-numeric IDs)."""
    from src.config import PROFILES_DIR
    for f in PROFILES_DIR.iterdir():
        name = f.stem
        if not name.isdigit():
            logger.info("Removing junk profile: %s", f.name)
            f.unlink()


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

    app = Application.builder().token(token).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("new", cmd_new))
    app.add_handler(CommandHandler("save", cmd_save))
    app.add_handler(CommandHandler("saved", cmd_saved))
    app.add_handler(CommandHandler("taste", cmd_taste))
    app.add_handler(CommandHandler("clear", cmd_clear))
    app.add_handler(CommandHandler("debug", cmd_debug))
    app.add_handler(CommandHandler("feedback", cmd_feedback))
    app.add_handler(CommandHandler("playlist", cmd_playlist))
    app.add_handler(CommandHandler("discography", cmd_discography))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    logger.info("Telegram bot starting (provider=%s)...", provider)
    app.run_polling()


if __name__ == "__main__":
    main()
