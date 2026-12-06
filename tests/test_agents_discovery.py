"""discover_artists / mark_artist_known handlers with a fake engine (no network)."""

from __future__ import annotations

import asyncio
import json
import random

import pytest

from src.agents import orchestrator
from src.agents.orchestrator import WEEKLY_PICKS_MESSAGE, DiscoverySession, pick_profile_seeds
from src.models.taste_profile import ArtistProfile, TasteProfile
from src.storage.file_storage import FileStorage


class FakeCandidate:
    def __init__(self, name: str) -> None:
        self.artist_name = name

    def to_dict(self) -> dict:
        return {"artist_name": self.artist_name}

    def to_card_dict(self) -> dict:
        return {"artist_name": self.artist_name, "cover_url": "c", "deezer_url": "d"}


class FakeEngine:
    def __init__(self, n: int = 10) -> None:
        self.calls: list[dict] = []
        self.n = n

    async def discover(self, tags, styles=None, known_artist_names=None,
                       seed_bandcamp_urls=None, seed_artists=None, mix="balanced"):
        self.calls.append(dict(tags=tags, styles=styles, known_artist_names=known_artist_names,
                               seed_artists=seed_artists, mix=mix))
        return [FakeCandidate(f"New {i}") for i in range(self.n)]


@pytest.fixture
def session(tmp_path, monkeypatch):
    s = DiscoverySession(user_id="u1")
    s._storage = FileStorage(tmp_path)
    s._discovery = FakeEngine()
    monkeypatch.setattr(DiscoverySession, "_load_past_recommendations", lambda self: ["Old Rec"])
    return s


def _profile(**kw) -> TasteProfile:
    known = [ArtistProfile(name=f"Known {i}") for i in range(10)]
    return TasteProfile(user_id="u1", known_artists=known, **kw)


def test_pick_seeds_half_liked():
    p = _profile(liked_artists=[f"Liked {i}" for i in range(5)])
    for seed in range(30):
        seeds = pick_profile_seeds(p, rng=random.Random(seed))
        assert len(seeds) == 4
        assert sum(s.startswith("Liked") for s in seeds) == 2
        assert len({s.lower() for s in seeds}) == 4


def test_pick_seeds_no_liked_uses_known():
    seeds = pick_profile_seeds(_profile(), rng=random.Random(1))
    assert len(seeds) == 4 and all(s.startswith("Known") for s in seeds)


def test_pick_seeds_fills_from_liked_when_known_short():
    p = TasteProfile(user_id="u1", known_artists=[ArtistProfile(name="K")],
                     liked_artists=["L1", "L2", "L3", "L4"], disliked_artists=["L4"])
    seeds = pick_profile_seeds(p, rng=random.Random(0))
    assert set(seeds) == {"K", "L1", "L2", "L3"}


def test_open_request_filter_mix_and_slate(session):
    asyncio.run(session._storage.save_profile(_profile(
        liked_artists=["Liked A", "Liked B"], disliked_artists=["Bad C"], mix_preference="deep")))
    out = asyncio.run(session._handle_discover_artists({"tags": ["noise"], "known_artist_names": ["X"]}))
    call = session._discovery.calls[-1]
    seeds = call["seed_artists"]
    assert len(seeds) == 4
    assert sum(s in ("Liked A", "Liked B") for s in seeds) == 2
    known = {k.lower() for k in call["known_artist_names"]}
    assert {"x", "liked a", "liked b", "bad c", "old rec", "known 0", "known 9"} <= known
    assert {s.lower() for s in seeds} <= known
    assert call["mix"] == "deep"  # from profile
    # model still gets to_dict, capped at 8
    sent = json.loads(out)
    assert len(sent) == 8 and sent[0] == {"artist_name": "New 0"}
    assert set(session.last_slate) == {f"new {i}" for i in range(8)}
    assert session.last_slate["new 0"]["cover_url"] == "c"


def test_explicit_seeds_and_mix_arg_win(session):
    asyncio.run(session._storage.save_profile(_profile(liked_artists=["Liked A"], mix_preference="deep")))
    asyncio.run(session._handle_discover_artists(
        {"tags": ["rap"], "seed_artists": ["billy woods"], "mix": "safe"}))
    call = session._discovery.calls[-1]
    assert call["seed_artists"] == ["billy woods"]
    assert call["mix"] == "safe"
    assert "billy woods" in call["known_artist_names"]


def test_no_profile_defaults_balanced(session):
    asyncio.run(session._handle_discover_artists({"tags": ["rap"], "mix": "bogus"}))
    call = session._discovery.calls[-1]
    assert call["mix"] == "balanced"
    assert call["seed_artists"] == []


def test_slate_replaced_on_empty_result(session):
    session.last_slate = {"stale": {}}
    session._discovery = FakeEngine(n=0)
    out = asyncio.run(session._handle_discover_artists({"tags": ["rap"]}))
    assert out.startswith("No candidates")
    assert session.last_slate == {}


def test_mark_artist_known_persists(session):
    msg = asyncio.run(session._handle_mark_artist_known({"artist_names": ["Ka", "ka", " Duster "]}))
    assert "Ka" in msg
    p = asyncio.run(session._storage.load_profile("u1"))
    assert [a.name for a in p.known_artists] == ["Ka", "Duster"]
    assert "mark_artist_known" in session._build_handlers()


def test_registry_and_weekly_message():
    from src.tools.registry import TOOL_DEFINITIONS
    defs = {d["name"]: d for d in TOOL_DEFINITIONS}
    assert defs["discover_artists"]["input_schema"]["properties"]["mix"]["enum"] == ["balanced", "deep", "safe"]
    assert "artist_names" in defs["mark_artist_known"]["input_schema"]["required"]
    assert WEEKLY_PICKS_MESSAGE.startswith("[SYSTEM]") and "3" in WEEKLY_PICKS_MESSAGE


def test_close_does_not_close_shared_engine(session):
    engine = session._discovery
    engine.close = lambda: (_ for _ in ()).throw(AssertionError("closed shared engine"))
    asyncio.run(session.close())
    assert session._discovery is None


def test_start_uses_shared_engine(monkeypatch):
    import sys, types
    fake = FakeEngine()
    mod = types.ModuleType("src.discovery.shared")
    mod.get_shared_engine = lambda: fake
    async def _close():
        return None
    mod.close_shared_engine = _close
    monkeypatch.setitem(sys.modules, "src.discovery.shared", mod)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-real")
    s = DiscoverySession(user_id="u9")
    asyncio.run(s.start())
    assert s._discovery is fake
    assert "mark_artist_known" in s._engine.tool_handlers
