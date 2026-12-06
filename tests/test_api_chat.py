"""Tests for /v1/playlist, /v1/chat, chat pick saving, and profile cleanup."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fastapi.testclient import TestClient

from server.api_v1 import ApiV1Deps, get_deps
from server.main import create_app
from src.discovery.playlist_import import ImportedArtist, PlaylistImportResult
from src.services.chat_service import ChatService, extract_playlist_url, parse_chat_recommendations
from src.services.picks_service import PicksService
from src.storage.file_storage import FileStorage
from src.storage.picks import FilePicksStore


@dataclass
class _FakeEvent:
    type: str
    content: str = ""


class _FakeSession:
    def __init__(self, user_id: str, reply: str, slate: dict[str, dict] | None = None) -> None:
        self.user_id = user_id
        self._reply = reply
        self._slate = slate or {}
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
        yield _FakeEvent(type="text", content=self._reply)

    async def close(self) -> None:
        self.closed = True


class _FakeEngine:
    async def discover(self, **_kw):
        return []


def _make_client(tmp_path: Path, monkeypatch, *, reply: str = "Try Grouper.", slate: dict | None = None):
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
        s = _FakeSession(uid, reply=reply, slate=slate)
        sessions.append(s)
        return s

    chat = ChatService(
        storage,
        chat_dir=tmp_path / "api" / "chat",
        session_factory=factory,
        playlist_importer=fake_importer,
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
    text, picks = parse_chat_recommendations(raw, slate)
    assert "Here is one for you." in text
    assert "Let me know what lands." in text
    assert "Score:" not in text
    assert len(picks) == 1
    p = picks[0]
    assert p["id"] == "11111111-2222-3333-4444-555555555555"
    assert p["artist_name"] == "Duster"
    assert p["start_with"] == "Stratosphere (1998)"
    assert p["cover_url"] == "https://covers.example/strat.jpg"
    assert "Fantano" not in p["reason"]
    assert "Same hazy atmosphere as Grouper." in p["reason"]
    assert "spotify" in p["links"]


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
    assert "Want more in this vein?" in data["message"]["text"]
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
