"""Tests for /v1/playlist, /v1/chat, chat pick saving, and profile cleanup."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from server.api_v1 import ApiV1Deps, get_deps
from server.main import create_app
from src.agents.conversation import StreamEvent
from src.discovery.playlist_import import ImportedArtist, PlaylistImportResult
from src.services.chat_service import ChatService, extract_playlist_url, parse_chat_recommendations
from src.services.picks_service import PicksService
from src.storage.file_storage import FileStorage
from src.storage.picks import FilePicksStore


class _FakeSession:
    def __init__(
        self,
        user_id: str,
        reply: str,
        slate: dict[str, dict] | None = None,
        saved_recs: list[dict] | None = None,
    ) -> None:
        self.user_id = user_id
        self._reply = reply
        self._slate = slate or {}
        self._saved_recs = saved_recs
        self.last_slate: dict[str, dict] = {}
        self.prompts: list[str] = []
        self.closed = False

    async def start(self) -> None:
        pass

    async def send_message(self, prompt: str):
        self.prompts.append(prompt)
        if prompt.startswith("[SYSTEM]"):
            return
        self.last_slate = dict(self._slate)
        if self._reply:
            yield StreamEvent(type="text_delta", text=self._reply)
        if self._saved_recs is not None:
            yield StreamEvent(
                type="tool_start",
                tool_name="save_recommendations_md",
                tool_input={"user_id": self.user_id, "recommendations": self._saved_recs},
            )

    async def close(self) -> None:
        self.closed = True


class _FakeEngine:
    async def discover(self, **_kw):
        return []


def _make_client(
    tmp_path: Path,
    monkeypatch,
    *,
    reply: str = "Try Grouper.",
    slate: dict | None = None,
    saved_recs: list[dict] | None = None,
    media_lookup=None,
):
    monkeypatch.setenv("API_DEV_TOKENS", "tok:u_testuser0001")
    storage = FileStorage(directory=tmp_path / "profiles")
    picks_store = FilePicksStore(
        api_dir=tmp_path / "api",
        history_dir=tmp_path / "history",
    )

    async def fake_importer(url: str) -> PlaylistImportResult:
        if "private" in url:
            return PlaylistImportResult(source="spotify", error="Playlist is private.")
        return PlaylistImportResult(
            source="spotify",
            playlist_name="Late Night Crate",
            artists=[
                ImportedArtist(name="Burial", genres=["dubstep"], source="spotify"),
                ImportedArtist(name="Grouper", genres=["ambient"], source="spotify"),
            ],
        )

    sessions: list[_FakeSession] = []

    def factory(uid: str):
        s = _FakeSession(uid, reply=reply, slate=slate, saved_recs=saved_recs)
        sessions.append(s)
        return s

    chat = ChatService(
        storage,
        chat_dir=tmp_path / "api" / "chat",
        session_factory=factory,
        playlist_importer=fake_importer,
        media_lookup=media_lookup,
    )
    deps = ApiV1Deps(
        storage=storage,
        picks_store=picks_store,
        picks=PicksService(storage, picks_store, engine_provider=lambda: _FakeEngine(), writer=None),
        chat=chat,
    )
    app = create_app(static_dir=None)
    app.dependency_overrides[get_deps] = lambda: deps
    return TestClient(app), {"Authorization": "Bearer tok"}, sessions, deps


def test_extract_playlist_url_handles_bare_and_embedded():
    assert extract_playlist_url("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M") == (
        "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
    )
    assert extract_playlist_url(
        "check this out https://music.apple.com/us/playlist/test/pl.u-123."
    ) == "https://music.apple.com/us/playlist/test/pl.u-123"
    assert extract_playlist_url("more like billy woods") is None


def test_parse_chat_recommendations_builds_cards_and_strips_ratings():
    slate = {
        "duster": {
            "artist_name": "Duster",
            "tier": "mid",
            "listeners": 45000,
            "similar_to": ["Grouper"],
            "albums": ["Stratosphere (1998)", "Contemporary Movement (2000)"],
            "cover_url": "https://covers.example/duster.jpg",
            "album_covers": {"Stratosphere (1998)": "https://covers.example/strat.jpg"},
            "musicbrainz_url": "https://musicbrainz.org/artist/11111111-2222-3333-4444-555555555555",
        }
    }
    raw = (
        "Here is one for you.\n"
        "---\n"
        "**Duster** — Tape-hiss slowcore that drifts.\n"
        "Why you'll dig them: Same hazy atmosphere as Grouper. Fantano rated it 9/10.\n"
        "*Start with:* Stratosphere\n"
        "Score: 9/10\n"
        "---\n"
        "Let me know what lands."
    )
    intro, picks, outro = parse_chat_recommendations(raw, slate)
    assert "Here is one for you." in intro
    assert "Let me know what lands." in outro
    assert "Score:" not in intro and "Score:" not in outro
    assert len(picks) == 1
    p = picks[0]
    assert p["id"] == "11111111-2222-3333-4444-555555555555"
    assert p["artist_name"] == "Duster"
    assert p["start_with"] == "Stratosphere (1998)"
    assert p["cover_url"] == "https://covers.example/strat.jpg"
    assert "Fantano" not in p["reason"]
    assert "Same hazy atmosphere as Grouper." in p["reason"]
    assert "spotify" in p["links"]


def test_parse_chat_handles_numbered_hyphens_and_inline_intro():
    slate = {
        "vanilla": {
            "artist_name": "Vanilla",
            "tier": "deep_cut",
            "listeners": 2400,
            "similar_to": ["Lana Del Rey"],
            "albums": ["Origin (2015)"],
            "cover_url": None,
            "album_covers": {},
            "musicbrainz_url": None,
        }
    }
    raw = (
        "Got it, pulling from Ultraviolence:\n"
        "**1. Vanilla** - Hazy beat tape textures\n"
        "Warm late-night mood.\n"
        "*Start with:* Origin"
    )
    intro, picks, outro = parse_chat_recommendations(raw, slate)
    assert intro == "Got it, pulling from Ultraviolence:"
    assert outro == ""
    assert len(picks) == 1
    assert picks[0]["artist_name"] == "Vanilla"
    assert picks[0]["headline"] == "Hazy beat tape textures"
    assert picks[0]["start_with"] == "Origin (2015)"


def test_playlist_endpoint_imports_and_updates_profile(tmp_path, monkeypatch):
    client, headers, _, _ = _make_client(tmp_path, monkeypatch)

    r = client.post(
        "/v1/playlist",
        headers=headers,
        json={"url": "https://open.spotify.com/playlist/abc123", "mix": "deep", "build_picks": False},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "spotify"
    assert body["playlist_name"] == "Late Night Crate"
    assert body["imported_count"] == 2
    assert body["added_count"] == 2
    assert body["profile"]["onboarded"] is True
    assert body["profile"]["mix_preference"] == "deep"
    assert body["profile"]["known_artists"] == ["Burial", "Grouper"]

    bad = client.post(
        "/v1/playlist",
        headers=headers,
        json={"url": "https://open.spotify.com/playlist/private123", "build_picks": False},
    )
    assert bad.status_code == 400


def test_chat_returns_cards_persists_history_and_allows_saving_pick(tmp_path, monkeypatch):
    slate = {
        "duster": {
            "artist_name": "Duster",
            "tier": "mid",
            "listeners": 45000,
            "similar_to": ["Grouper"],
            "albums": ["Stratosphere (1998)"],
            "cover_url": "https://covers.example/duster.jpg",
            "album_covers": {"Stratosphere (1998)": "https://covers.example/strat.jpg"},
            "musicbrainz_url": "https://musicbrainz.org/artist/11111111-2222-3333-4444-555555555555",
        }
    }
    reply = (
        "---\n"
        "**Duster** — Hazy tape-saturated slowcore.\n"
        "Why you'll dig them: Same nocturnal hush as Grouper.\n"
        "*Start with:* Stratosphere\n"
        "Score: 9/10\n"
        "---\n"
        "Want more in this vein?"
    )
    client, headers, _, _ = _make_client(tmp_path, monkeypatch, reply=reply, slate=slate)

    r = client.post("/v1/chat", headers=headers, json={"message": "more like Grouper"})
    assert r.status_code == 200
    data = r.json()
    assert data["message"]["role"] == "assistant"
    assert "Want more in this vein?" in data["message"]["outro"]
    assert len(data["message"]["picks"]) == 1
    pick_id = data["message"]["picks"][0]["id"]

    # History persisted
    hist = client.get("/v1/chat/history", headers=headers)
    assert hist.status_code == 200
    assert len(hist.json()["messages"]) == 2

    # Saving a pick discovered in chat works via /v1/saved
    saved = client.post("/v1/saved", headers=headers, json={"pick_id": pick_id})
    assert saved.status_code == 201
    assert saved.json()["artist_name"] == "Duster"

    # Reset clears chat history
    reset = client.post("/v1/chat/reset", headers=headers)
    assert reset.status_code == 204
    assert client.get("/v1/chat/history", headers=headers).json()["messages"] == []


def test_chat_auto_detects_playlist_link(tmp_path, monkeypatch):
    client, headers, _, _ = _make_client(tmp_path, monkeypatch)
    r = client.post(
        "/v1/chat",
        headers=headers,
        json={"message": "https://open.spotify.com/playlist/abc123"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["imported"]["playlist_name"] == "Late Night Crate"
    assert data["profile"]["known_artists"] == ["Burial", "Grouper"]
    assert "Late Night Crate" in data["message"]["text"]


def test_chat_uses_saved_recs_fallback_and_itunes_media(tmp_path, monkeypatch):
    slate = {
        "vanilla": {
            "artist_name": "Vanilla",
            "tier": "deep_cut",
            "listeners": 2400,
            "similar_to": ["Lana Del Rey"],
            "albums": ["Origin (2015)"],
            "cover_url": None,
            "album_covers": {},
            "musicbrainz_url": None,
        }
    }
    saved_recs = [
        {
            "artist_name": "Vanilla",
            "headline": "Smoky late-night beats",
            "why_youll_love_it": "Same nocturnal haze as Ultraviolence.",
            "start_with_album": "Origin",
        }
    ]

    async def fake_itunes(artist: str, album: str | None):
        return {
            "url": "https://music.apple.com/us/album/origin/12345",
            "artwork": "https://is1-ssl.mzstatic.com/image/thumb/600x600bb.jpg",
        }

    client, headers, _, _ = _make_client(
        tmp_path,
        monkeypatch,
        reply="Pulled a late-night pick for you.",
        slate=slate,
        saved_recs=saved_recs,
        media_lookup=fake_itunes,
    )
    r = client.post("/v1/chat", headers=headers, json={"message": "enjoying Ultraviolence"})
    assert r.status_code == 200
    msg = r.json()["message"]
    assert msg["text"] == "Pulled a late-night pick for you."
    assert len(msg["picks"]) == 1
    p = msg["picks"][0]
    assert p["artist_name"] == "Vanilla"
    assert p["cover_url"] == "https://is1-ssl.mzstatic.com/image/thumb/600x600bb.jpg"
    assert p["links"]["apple_music"] == "https://music.apple.com/us/album/origin/12345"
    assert "spotify.com" in p["links"]["spotify"]
    assert "bandcamp.com" in p["links"]["bandcamp"]


def test_feedback_buttons_and_artist_removal_sync_into_chat(tmp_path, monkeypatch):
    client, headers, sessions, _ = _make_client(tmp_path, monkeypatch, reply="Got it, steering toward Duster.")

    # Start a chat session
    r0 = client.post("/v1/chat", headers=headers, json={"message": "hey"})
    assert r0.status_code == 200
    assert len(sessions) == 1

    # Tap buttons: Love Duster, Know AC/DC, Dislike Pleymo
    assert client.post("/v1/feedback", headers=headers, json={"artist_name": "Duster", "verdict": "love"}).status_code == 200
    assert client.post("/v1/feedback", headers=headers, json={"artist_name": "AC/DC", "verdict": "known"}).status_code == 200
    assert client.post("/v1/feedback", headers=headers, json={"artist_name": "Pleymo", "verdict": "dislike"}).status_code == 200

    # Remove AC/DC from known_artists (tests special char '/' and getting out of 'known')
    rem = client.delete("/v1/profile/artists", headers=headers, params={"name": "AC/DC"})
    assert rem.status_code == 200
    prof = rem.json()
    assert prof["known_artists"] == []
    assert prof["liked_artists"] == ["Duster"]
    assert prof["disliked_artists"] == ["Pleymo"]

    # Next chat turn receives the button/profile updates in its prompt
    r1 = client.post("/v1/chat", headers=headers, json={"message": "more like what I just loved"})
    assert r1.status_code == 200
    last_prompt = sessions[0].prompts[-1]
    assert 'loved "Duster"' in last_prompt
    assert 'marked "Pleymo" as not for them' in last_prompt
    assert 'removed "AC/DC" from their taste profile' in last_prompt
    assert last_prompt.endswith("more like what I just loved")

    # Following turn should NOT repeat already-consumed button updates
    r2 = client.post("/v1/chat", headers=headers, json={"message": "thanks"})
    assert r2.status_code == 200
    assert sessions[0].prompts[-1] == "thanks"


def test_cleanup_junk_profiles_keeps_api_user_ids(tmp_path, monkeypatch):
    import src.config as cfg
    import telegram_bot as tb

    monkeypatch.setattr(cfg, "PROFILES_DIR", tmp_path)
    (tmp_path / "12345678.json").write_text("{}")
    (tmp_path / "u_abc123def456.json").write_text("{}")
    (tmp_path / "hallucinated_name.json").write_text("{}")

    tb._cleanup_junk_profiles()

    assert (tmp_path / "12345678.json").exists()
    assert (tmp_path / "u_abc123def456.json").exists()
    assert not (tmp_path / "hallucinated_name.json").exists()
