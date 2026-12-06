"""Tests for telegram_bot helpers. No network, no Telegram, no LLM calls."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import telegram_bot as tb


# --- callback_data encode/decode -------------------------------------------


@pytest.mark.parametrize(
    "artist",
    [
        "Can",
        "Godspeed You! Black Emperor",
        "A" * 200,
        "坂本龍一 " * 20,
        "Sigur Rós and the extremely long name with emoji 🎸🎸🎸🎸🎸🎸🎸🎸🎸🎸🎸",
        "Artist: with: colons",
    ],
)
@pytest.mark.parametrize("code,verdict", [("l", "love"), ("k", "known"), ("d", "dislike")])
def test_callback_round_trip_fits_64_bytes(artist, code, verdict):
    data = tb._encode_feedback(code, artist)
    assert len(data.encode("utf-8")) <= 64
    decoded = tb._decode_feedback(data)
    assert decoded is not None
    got_verdict, got_artist = decoded
    assert got_verdict == verdict
    # Either intact or a valid UTF-8 prefix of the original.
    assert artist.startswith(got_artist) or artist.strip().startswith(got_artist)
    assert got_artist


def test_short_artist_survives_intact():
    assert tb._decode_feedback(tb._encode_feedback("l", "Can")) == ("love", "Can")


def test_decode_rejects_garbage():
    for bad in ["", "fb:", "fb:x", "fb:z:Can", "mix:deep", "fb:l:", "fb:l:   "]:
        assert tb._decode_feedback(bad) is None


def test_resolve_truncated_artist_against_slate():
    long_name = "The Extremely Long Named Orchestra of Many Instruments and Friends"
    slate = {long_name.lower(): {"artist_name": long_name}, "can": {"artist_name": "Can"}}
    _, truncated = tb._decode_feedback(tb._encode_feedback("l", long_name))
    assert truncated != long_name
    assert tb._resolve_feedback_artist(slate, truncated) == long_name
    assert tb._resolve_feedback_artist(slate, "can") == "Can"
    # No slate (e.g. after a restart): the callback's own name is used.
    assert tb._resolve_feedback_artist(None, truncated) == truncated


def test_feedback_keyboard_buttons():
    kb = tb._feedback_keyboard("坂本龍一" * 30)
    row = kb.inline_keyboard[0]
    assert [b.text for b in row] == ["❤️ Love it", "👂 Know it", "👎 Not for me"]
    for b in row:
        assert len(b.callback_data.encode("utf-8")) <= 64


# --- alert rate limiter ----------------------------------------------------


def test_alert_rate_limiter_suppresses_and_counts():
    now = [1000.0]
    limiter = tb.AlertRateLimiter(interval=600, clock=lambda: now[0])
    assert limiter.check("handler_error") == (True, 0)
    assert limiter.check("handler_error") == (False, 0)
    assert limiter.check("handler_error") == (False, 0)
    # Different kind is independent
    assert limiter.check("empty_discovery") == (True, 0)
    now[0] += 599
    assert limiter.check("handler_error") == (False, 0)
    now[0] += 2
    assert limiter.check("handler_error") == (True, 3)
    assert limiter.check("handler_error") == (False, 0)


def test_format_alert_truncates_and_scrubs(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456789:AAFakeTokenValueThatIsLongEnough_xyz")
    detail = (
        "boom https://api.telegram.org/bot123456789:AAFakeTokenValueThatIsLongEnough_xyz/sendMessage "
        "key sk-ant-abcdefghijklmnop " + "x" * 1000
    )
    msg = tb._format_alert("handler_error", detail, suppressed=4)
    assert "AAFakeToken" not in msg
    assert "sk-ant-abcdefghijklmnop" not in msg
    body = msg.split("\n")[1]
    assert len(body) <= tb.ALERT_MAX_DETAIL_CHARS
    assert "+4 more" in msg


def test_fire_alert_never_raises_without_loop_or_bot():
    tb._fire_alert(None, "x-test-kind", "detail")  # no bot
    tb._fire_alert(object(), "x-test-kind-2", "detail")  # no running loop


def test_fire_alert_sends_once_then_suppresses(monkeypatch):
    monkeypatch.setattr(tb, "_alert_limiter", tb.AlertRateLimiter(interval=600))
    sent: list[str] = []

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            assert chat_id == tb.FEEDBACK_CHAT_ID
            assert "parse_mode" not in kw
            sent.append(text)

    async def run():
        bot = Bot()
        tb._fire_alert(bot, "empty_discovery", "No candidates found for user 1")
        tb._fire_alert(bot, "empty_discovery", "No candidates found for user 2")
        await asyncio.sleep(0.01)

    asyncio.run(run())
    assert len(sent) == 1


def test_failing_alert_delivery_is_swallowed(monkeypatch):
    monkeypatch.setattr(tb, "_alert_limiter", tb.AlertRateLimiter(interval=600))

    class Bot:
        async def send_message(self, *a, **kw):
            raise RuntimeError("network down")

    async def run():
        tb._fire_alert(Bot(), "k", "d")
        await asyncio.sleep(0.01)

    asyncio.run(run())


# --- per-user lock ordering ------------------------------------------------


def _fake_update(user_id: int):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=user_id),
    )


def test_same_user_runs_in_order_different_users_in_parallel(monkeypatch):
    monkeypatch.setattr(tb, "_user_locks", {})
    monkeypatch.setattr(tb, "_last_activity", {})
    events: list[str] = []

    async def slow_handler(update, context):
        uid = update.effective_user.id
        tag = context.tag
        events.append(f"start {uid}{tag}")
        await asyncio.sleep(0.05)
        events.append(f"end {uid}{tag}")

    wrapped = tb._guarded(slow_handler)

    async def run():
        ctx = lambda tag: SimpleNamespace(tag=tag, bot=None)  # noqa: E731
        await asyncio.gather(
            wrapped(_fake_update(1), ctx("a")),
            wrapped(_fake_update(1), ctx("b")),
            wrapped(_fake_update(2), ctx("a")),
        )

    asyncio.run(run())
    # User 1: second message starts only after the first ends.
    assert events.index("end 1a") < events.index("start 1b")
    # User 2 ran concurrently with user 1's first message.
    assert events.index("start 2a") < events.index("end 1a")


def test_guarded_alerts_and_replies_on_error(monkeypatch):
    monkeypatch.setattr(tb, "_user_locks", {})
    monkeypatch.setattr(tb, "_alert_limiter", tb.AlertRateLimiter(interval=600))
    sent: list[tuple[int, str]] = []

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            sent.append((chat_id, text))

    async def bad_handler(update, context):
        raise ValueError("kaboom")

    async def run():
        await tb._guarded(bad_handler)(_fake_update(7), SimpleNamespace(bot=Bot()))
        await asyncio.sleep(0.01)

    asyncio.run(run())
    chats = [c for c, _ in sent]
    assert 7 in chats  # user got a polite message
    assert tb.FEEDBACK_CHAT_ID in chats  # admin got an alert
    alert = next(t for c, t in sent if c == tb.FEEDBACK_CHAT_ID)
    assert "kaboom" in alert and "bad_handler" in alert


def test_get_session_creates_once_under_concurrency(monkeypatch):
    created: list[str] = []

    class FakeSession:
        def __init__(self, user_id):
            self.user_id = user_id
            self.last_slate = {}

        async def start(self):
            created.append(self.user_id)
            await asyncio.sleep(0.02)

        async def close(self):
            pass

    monkeypatch.setattr(tb, "DiscoverySession", FakeSession)
    monkeypatch.setattr(tb, "_sessions", {})
    monkeypatch.setattr(tb, "_session_init_locks", {})
    monkeypatch.setattr(tb, "_last_activity", {})

    async def run():
        return await asyncio.gather(tb._get_session(5), tb._get_session(5))

    a, b = asyncio.run(run())
    assert a is b
    assert created == ["5"]


def test_idle_sweep_skips_locked_users(monkeypatch):
    closed: list[int] = []

    class FakeSession:
        def __init__(self, uid):
            self.uid = uid

        async def close(self):
            closed.append(self.uid)

    async def run():
        monkeypatch.setattr(tb, "_sessions", {1: FakeSession(1), 2: FakeSession(2), 3: FakeSession(3)})
        monkeypatch.setattr(tb, "_user_locks", {})
        monkeypatch.setattr(tb, "_session_init_locks", {})
        now = 100_000.0
        monkeypatch.setattr(tb, "_last_activity", {1: now - 4000, 2: now - 4000, 3: now - 10})
        lock2 = tb._get_user_lock(2)
        await lock2.acquire()
        expired = await tb._expire_idle_sessions(now=now)
        lock2.release()
        return expired

    expired = asyncio.run(run())
    assert expired == [1]
    assert closed == [1]
    assert 1 not in tb._sessions and 2 in tb._sessions and 3 in tb._sessions


# --- slate lookup ----------------------------------------------------------

SLATE = {
    "godspeed you! black emperor": {"artist_name": "Godspeed You! Black Emperor", "cover_url": "https://x/a.jpg"},
    "can": {"artist_name": "Can", "cover_url": None},
    "sigur rós": {"artist_name": "Sigur Rós", "cover_url": "https://x/s.jpg"},
}


def test_slate_exact_match_case_insensitive():
    assert tb._lookup_slate(SLATE, "CAN")["artist_name"] == "Can"
    assert tb._lookup_slate(SLATE, "Sigur Rós")["artist_name"] == "Sigur Rós"


def test_slate_fuzzy_match():
    entry = tb._lookup_slate(SLATE, "Godspeed You Black Emperor")
    assert entry is not None and entry["artist_name"] == "Godspeed You! Black Emperor"


def test_slate_no_match():
    assert tb._lookup_slate(SLATE, "Radiohead") is None
    assert tb._lookup_slate(SLATE, "Cat") is None  # ratio below 90
    assert tb._lookup_slate({}, "Can") is None
    assert tb._lookup_slate(None, "Can") is None
    assert tb._lookup_slate(SLATE, "") is None


def test_extract_artist_name_from_block():
    block = "1. **Can** — krautrock that never stops moving\n*Start with:* Tago Mago\nScore: 9"
    assert tb._is_recommendation(block)
    assert tb._extract_artist_name(block) == "Can"
    assert not tb._is_recommendation("Here are some picks for you.")


# --- caption fallback / card sending ------------------------------------------


def test_caption_length_decision():
    assert tb._fits_caption("x" * 1024)
    assert not tb._fits_caption("x" * 1025)


class RecordingBot:
    def __init__(self, fail_photo=False):
        self.calls: list[tuple[str, dict]] = []
        self.fail_photo = fail_photo

    async def send_photo(self, **kw):
        if self.fail_photo:
            raise RuntimeError("bad photo url")
        self.calls.append(("photo", kw))

    async def send_message(self, **kw):
        self.calls.append(("text", kw))


async def _no_lookup(*a, **kw):
    return None


def _rec_block(extra: str = "") -> str:
    return (
        "**Sigur Rós** — glacial post-rock from Iceland\n"
        "*Start with:* Ágætis byrjun\nScore: 9" + extra
    )


def test_send_block_short_goes_as_single_photo(monkeypatch):
    monkeypatch.setattr(tb, "_bandcamp_album_lookup", _no_lookup)
    monkeypatch.setattr(tb, "_itunes_album_lookup", _no_lookup)
    bot = RecordingBot()
    asyncio.run(tb._send_block(bot, 42, _rec_block(), SLATE))
    assert [c[0] for c in bot.calls] == ["photo"]
    kw = bot.calls[0][1]
    assert kw["photo"] == "https://x/s.jpg"
    assert "​" not in kw["caption"]
    assert kw["reply_markup"] is not None


def test_send_block_long_sends_photo_then_text(monkeypatch):
    monkeypatch.setattr(tb, "_bandcamp_album_lookup", _no_lookup)
    monkeypatch.setattr(tb, "_itunes_album_lookup", _no_lookup)
    bot = RecordingBot()
    asyncio.run(tb._send_block(bot, 42, _rec_block("\n" + "words " * 300), SLATE))
    kinds = [c[0] for c in bot.calls]
    assert kinds == ["photo", "text"]
    assert bot.calls[0][1]["caption"] == "*Sigur Rós*"
    assert bot.calls[1][1]["reply_markup"] is not None


def test_send_block_photo_failure_falls_back_to_text(monkeypatch):
    monkeypatch.setattr(tb, "_bandcamp_album_lookup", _no_lookup)
    monkeypatch.setattr(tb, "_itunes_album_lookup", _no_lookup)
    bot = RecordingBot(fail_photo=True)
    asyncio.run(tb._send_block(bot, 42, _rec_block(), SLATE))
    assert [c[0] for c in bot.calls] == ["text"]
    assert bot.calls[0][1]["reply_markup"] is not None


def test_send_block_without_cover_is_text(monkeypatch):
    monkeypatch.setattr(tb, "_bandcamp_album_lookup", _no_lookup)
    monkeypatch.setattr(tb, "_itunes_album_lookup", _no_lookup)
    bot = RecordingBot()
    block = "**Can** — krautrock\n*Start with:* Tago Mago\nScore: 9"
    asyncio.run(tb._send_block(bot, 42, block, SLATE))
    assert [c[0] for c in bot.calls] == ["text"]


def test_conversational_block_has_no_buttons(monkeypatch):
    bot = RecordingBot()
    asyncio.run(tb._send_block(bot, 42, "Want me to go deeper?", SLATE))
    assert bot.calls[0][1]["reply_markup"] is None


def test_bandcamp_lookup_short_circuits_when_unavailable(monkeypatch):
    monkeypatch.setattr(tb, "bandcamp_available", lambda: False)
    assert asyncio.run(tb._bandcamp_album_lookup("Can", "Tago Mago")) is None


def test_mix_parsing():
    assert tb._parse_mix("deep") == "deep"
    assert tb._parse_mix("Familiar") == "safe"
    assert tb._parse_mix("balanced") == "balanced"
    assert tb._parse_mix("loud") is None


# --- feedback callback + weekly job (fake storage/bot) -----------------------


class FakeStorage:
    def __init__(self, profiles=None):
        self.profiles = profiles or {}
        self.feedback: list[tuple[str, str, str]] = []
        self.weekly: dict[str, bool] = {}

    async def record_feedback(self, user_id, artist, verdict):
        self.feedback.append((user_id, artist, verdict))

    async def set_weekly_picks(self, user_id, enabled):
        self.weekly[user_id] = enabled

    async def list_profiles(self):
        return list(self.profiles)

    async def load_profile(self, user_id):
        return self.profiles.get(user_id)


def test_feedback_callback_records_without_session(monkeypatch):
    storage = FakeStorage()
    monkeypatch.setattr(tb, "_storage", storage)
    monkeypatch.setattr(tb, "_sessions", {})
    monkeypatch.setattr(tb, "_user_locks", {})
    edits: list = []

    class Query:
        data = tb._encode_feedback("d", "Sigur Rós")

        async def answer(self, *a, **kw):
            pass

        async def edit_message_reply_markup(self, reply_markup=None):
            edits.append(reply_markup)

    update = SimpleNamespace(callback_query=Query(), effective_user=SimpleNamespace(id=9))
    asyncio.run(tb.on_feedback_button(update, SimpleNamespace(bot=None)))
    assert storage.feedback == [("9", "Sigur Rós", "dislike")]
    assert edits[0].inline_keyboard[0][0].text == tb.FEEDBACK_SAVED_LABELS["dislike"]


def test_weekly_turns_off_blocked_users_and_continues(monkeypatch):
    from telegram.error import Forbidden

    storage = FakeStorage({
        "1": SimpleNamespace(weekly_picks=True),
        "2": SimpleNamespace(weekly_picks=False),
        "3": SimpleNamespace(weekly_picks=True),
        "junk": SimpleNamespace(weekly_picks=True),
    })
    monkeypatch.setattr(tb, "_storage", storage)
    delivered: list[int] = []

    async def fake_deliver(bot, user_id):
        if user_id == 1:
            raise Forbidden("bot was blocked by the user")
        delivered.append(user_id)

    monkeypatch.setattr(tb, "_deliver_weekly_picks", fake_deliver)
    count = asyncio.run(tb.run_weekly_picks(bot=None, pause=0))
    assert delivered == [3]
    assert count == 1
    assert storage.weekly == {"1": False}


# --- cover selection ---------------------------------------------------------

def test_cover_candidates_prefers_the_recommended_album():
    entry = {
        "artist_name": "Slowdive",
        "cover_url": "https://img/first",
        "album_covers": {
            "Just for a Day (1991)": "https://img/first",
            "Souvlaki (1993)": "https://img/souvlaki",
        },
    }
    block = "**Slowdive** — hazy\nWhy you'll dig them: x\n*Start with:* Souvlaki\nScore: 8/10"
    prefix = "[​](https://is1-ssl.mzstatic.com/image/art.jpg)\n"
    assert tb._cover_candidates(entry, block, prefix) == [
        "https://img/souvlaki",
        "https://img/first",
        "https://is1-ssl.mzstatic.com/image/art.jpg",
    ]


def test_cover_candidates_without_slate_entry_uses_artwork_only():
    block = "**Someone** — hook\n*Start with:* An Album\nScore: 7/10"
    assert tb._cover_candidates(None, block, "[​](https://art/x.jpg)\n") == ["https://art/x.jpg"]
    # A Bandcamp page link is a preview link, not an image
    assert tb._cover_candidates(None, block, "[​](https://x.bandcamp.com/album/y)\n") == []
    assert tb._cover_candidates(None, block, "") == []
