"""/v1 HTTP API with a fake engine and a fake pick writer. Offline: no network, no model."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from server import auth
from server.api_v1 import ApiV1Deps, get_deps
from server.main import create_app
from src.services.picks_service import PicksService, RefreshRateLimiter
from src.storage.file_storage import FileStorage
from src.storage.accounts import FileAccountStore
from src.storage.picks import FilePicksStore

A = {"Authorization": "Bearer tok-a"}
B = {"Authorization": "Bearer tok-b"}


class FakeCandidate:
    def __init__(self, i: int) -> None:
        self.artist_name = f"Artist {i}"
        self.mbid = f"mbid-{i}" if i % 2 == 0 else None
        self.i = i

    def to_dict(self) -> dict:
        return {
            "artist_name": self.artist_name,
            "tier": ["established", "mid", "deep_cut", "unknown"][self.i % 4],
            "listeners": 1000 * self.i,
            "similar_to": ["Duster"],
            "albums": [f"First {self.i} (1999)", f"Second {self.i} (2003)"],
            "tags": ["slowcore"],
        }

    def to_card_dict(self) -> dict:
        d = self.to_dict()
        d["cover_url"] = f"https://img/default-{self.i}.jpg"
        d["album_covers"] = {f"Second {self.i} (2003)": f"https://img/second-{self.i}.jpg"}
        d["musicbrainz_url"] = f"https://musicbrainz.org/artist/{self.mbid}" if self.mbid else None
        return d


class FakeEngine:
    """Returns the first candidates whose names are not excluded."""

    def __init__(self, pool: int = 40, delay: float = 0.0) -> None:
        self.calls: list[dict] = []
        self.pool = pool
        self.delay = delay

    async def discover(self, tags, styles=None, known_artist_names=None,
                       seed_bandcamp_urls=None, seed_artists=None, mix="balanced"):
        self.calls.append(dict(known_artist_names=list(known_artist_names or []),
                               seed_artists=seed_artists, mix=mix))
        if self.delay:
            await asyncio.sleep(self.delay)
        excluded = {n.lower() for n in known_artist_names or []}
        return [FakeCandidate(i) for i in range(self.pool) if f"artist {i}" not in excluded]


class FakeWriter:
    """mode: ok | bad_album | title_only | raise | partial"""

    def __init__(self) -> None:
        self.mode = "ok"
        self.calls = 0

    async def write(self, profile, picks):
        self.calls += 1
        if self.mode == "raise":
            raise RuntimeError("model down")
        out = []
        for n, p in enumerate(picks):
            if self.mode == "partial" and n % 2:
                continue
            start = {
                "ok": p["albums"][1] if p["albums"] else "",
                "bad_album": "An Album That Does Not Exist",
                "title_only": p["albums"][1].split(" (")[0],
                "partial": p["albums"][1],
            }[self.mode]
            out.append({"id": p["id"], "headline": f"Hook for {p['artist_name']}",
                        "reason": "Two sentences. Of reasons.", "start_with": start})
        return out


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("API_DEV_TOKENS", "tok-a:alice, tok-b:bob")
    monkeypatch.delenv("API_OPEN_REGISTRATION", raising=False)
    accounts = FileAccountStore(tmp_path / "api" / "accounts.json")
    monkeypatch.setattr(auth, "_account_store", accounts)
    storage = FileStorage(tmp_path / "profiles")
    store = FilePicksStore(tmp_path / "api", history_dir=tmp_path / "recs")
    engine, writer = FakeEngine(), FakeWriter()
    now = [datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)]
    service = PicksService(
        storage, store, lambda: engine, writer,
        discovery_timeout=2.0,
        limiter=RefreshRateLimiter(limit=10, window_seconds=3600),
        now=lambda: now[0],
    )
    deps = ApiV1Deps(storage, store, service)
    test_app = create_app(static_dir=None)
    test_app.dependency_overrides[get_deps] = lambda: deps
    # One TestClient context = one event loop, so background builds survive between requests
    with TestClient(test_app) as client:
        yield SimpleNamespace(client=client, engine=engine, writer=writer, now=now, deps=deps,
                              service=service, store=store, storage=storage, tmp=tmp_path,
                              accounts=accounts)


def onboard(api, headers=A, artists=("Duster", "Slowdive", "Grouper"), mix=None):
    body = {"loved_artists": list(artists)}
    if mix:
        body["mix"] = mix
    r = api.client.post("/v1/onboarding", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# --- auth -----------------------------------------------------------------


def test_health_needs_no_auth(api, monkeypatch):
    monkeypatch.delenv("API_DEV_TOKENS")
    r = api.client.get("/v1/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"},
                                     {"Authorization": "tok-a"}, {"Authorization": "Basic tok-a"}])
def test_missing_or_bad_token_is_401(api, headers):
    for method, path, body in [("get", "/v1/profile", None), ("post", "/v1/picks", {}),
                               ("get", "/v1/saved", None), ("delete", "/v1/saved/x", None),
                               ("post", "/v1/feedback", {"artist_name": "X", "verdict": "love"}),
                               ("post", "/v1/onboarding", {"loved_artists": ["X"]})]:
        r = api.client.request(method, path, json=body, headers=headers)
        assert r.status_code == 401, (method, path, r.text)
        assert r.headers.get("www-authenticate") == "Bearer"


def test_unconfigured_auth_is_503_never_open(api, monkeypatch):
    monkeypatch.delenv("API_DEV_TOKENS")
    for path in ("/v1/profile", "/v1/saved"):
        r = api.client.get(path, headers=A)
        assert r.status_code == 503
        assert "not configured" in r.json()["detail"]
    monkeypatch.setenv("API_DEV_TOKENS", "  ,  ")
    assert api.client.get("/v1/profile", headers=A).status_code == 503


def test_users_are_isolated(api):
    onboard(api, A, artists=["Duster"])
    onboard(api, B, artists=["Ka", "Artist 0"])  # bob's slate cannot contain Artist 0
    assert api.client.get("/v1/profile", headers=A).json()["liked_artists"] == ["Duster"]
    assert api.client.get("/v1/profile", headers=B).json()["liked_artists"] == ["Ka", "Artist 0"]
    pick_id = api.client.post("/v1/picks", json={}, headers=A).json()["picks"][0]["id"]
    assert pick_id == "mbid-0"
    # bob cannot save alice's pick (not in his slate) and sees none of her saved picks
    assert api.client.post("/v1/saved", json={"pick_id": pick_id}, headers=B).status_code == 404
    assert api.client.post("/v1/saved", json={"pick_id": pick_id}, headers=A).status_code == 201
    assert api.client.get("/v1/saved", headers=B).json() == {"picks": []}
    assert api.client.delete(f"/v1/saved/{pick_id}", headers=B).status_code == 404
    assert len(api.client.get("/v1/saved", headers=A).json()["picks"]) == 1


def test_user_id_in_body_is_rejected(api):
    r = api.client.post("/v1/onboarding", json={"loved_artists": ["X"], "user_id": "bob"}, headers=A)
    assert r.status_code == 422


# --- onboarding / profile -------------------------------------------------


def test_onboarding_then_profile(api):
    empty = api.client.get("/v1/profile", headers=A).json()
    assert empty["onboarded"] is False and empty["counts"]["liked"] == 0
    s = onboard(api, mix="deep", artists=[" Duster ", "Slowdive", "duster", "Grouper"])
    assert s["liked_artists"] == ["Duster", "Slowdive", "Grouper"]
    assert s["mix_preference"] == "deep" and s["onboarded"] is True
    # second call merges and keeps mix when not given
    s2 = onboard(api, artists=["Low"])
    assert s2["liked_artists"] == ["Duster", "Slowdive", "Grouper", "Low"]
    assert s2["mix_preference"] == "deep"
    assert api.client.get("/v1/profile", headers=A).json() == s2


@pytest.mark.parametrize("body", [{"loved_artists": []}, {"loved_artists": ["a"] * 16},
                                  {"loved_artists": ["  "]}, {"loved_artists": ["a"], "mix": "loud"}, {}])
def test_onboarding_validation(api, body):
    assert api.client.post("/v1/onboarding", json=body, headers=A).status_code == 422


# --- picks ----------------------------------------------------------------


def test_picks_require_onboarding(api):
    r = api.client.post("/v1/picks", json={}, headers=A)
    assert r.status_code == 409


def test_picks_shape_and_start_with(api):
    onboard(api)
    r = api.client.post("/v1/picks", json={}, headers=A)
    assert r.status_code == 200, r.text
    body = r.json()
    # built in the background right after onboarding, so this call reuses it
    assert body["reused"] is True and body["mix"] == "balanced"
    assert len(api.engine.calls) == 1
    picks = body["picks"]
    assert len(picks) == 8
    assert len({p["id"] for p in picks}) == 8
    p0, p1 = picks[0], picks[1]
    assert set(p0) == {"id", "artist_name", "tier", "listeners", "similar_to", "albums", "start_with",
                       "cover_url", "headline", "reason", "links"}
    assert p0["id"] == "mbid-0" and p1["id"] == "artist-1"  # MBID, else slug
    assert p0["start_with"] == "Second 0 (2003)"
    assert p0["cover_url"] == "https://img/second-0.jpg"  # cover of start_with
    assert p0["headline"] == "Hook for Artist 0"
    assert p0["links"]["musicbrainz_url"] == "https://musicbrainz.org/artist/mbid-0"
    assert p1["links"]["musicbrainz_url"] is None
    assert p0["links"]["bandcamp"] == "https://bandcamp.com/search?q=Artist%200%20Second%200&item_type=a"
    assert p0["links"]["apple_music"] == "https://music.apple.com/search?term=Artist%200%20Second%200"
    # engine got the profile seeds and the user's artists as exclusions
    call = api.engine.calls[-1]
    assert {"duster", "slowdive", "grouper"} <= {n.lower() for n in call["known_artist_names"]}
    assert set(call["seed_artists"]) == {"Duster", "Slowdive", "Grouper"}


def test_count_and_mix_override(api):
    onboard(api, mix="deep")
    body = api.client.post("/v1/picks", json={"count": 3}, headers=A).json()
    assert len(body["picks"]) == 3 and body["mix"] == "deep"
    body = api.client.post("/v1/picks", json={"refresh": True, "mix": "safe"}, headers=A).json()
    assert body["mix"] == "safe" and api.engine.calls[-1]["mix"] == "safe"
    for bad in ({"count": 0}, {"count": 9}, {"mix": "x"}, {"refresh": "maybe"}):
        assert api.client.post("/v1/picks", json=bad, headers=A).status_code == 422


def test_start_with_not_in_albums_is_null(api):
    api.writer.mode = "bad_album"
    onboard(api)
    picks = api.client.post("/v1/picks", json={}, headers=A).json()["picks"]
    assert all(p["start_with"] is None for p in picks)
    assert picks[0]["cover_url"] == "https://img/default-0.jpg"
    assert picks[0]["headline"] == "Hook for Artist 0"  # copy kept, only start_with dropped
    assert picks[0]["links"]["bandcamp"] == "https://bandcamp.com/search?q=Artist%200&item_type=a"


def test_start_with_title_without_year_maps_to_entry(api):
    api.writer.mode = "title_only"
    onboard(api)
    picks = api.client.post("/v1/picks", json={}, headers=A).json()["picks"]
    assert picks[0]["start_with"] == "Second 0 (2003)"


def test_model_failure_falls_back(api):
    api.writer.mode = "raise"
    onboard(api)
    r = api.client.post("/v1/picks", json={}, headers=A)
    assert r.status_code == 200
    for p in r.json()["picks"]:
        assert p["start_with"] is None
        assert p["headline"] == "For fans of Duster"
        assert "Duster" in p["reason"]


def test_model_partial_output_falls_back_per_pick(api):
    api.writer.mode = "partial"
    onboard(api)
    picks = api.client.post("/v1/picks", json={}, headers=A).json()["picks"]
    assert picks[0]["headline"] == "Hook for Artist 0"
    assert picks[1]["headline"] == "For fans of Duster" and picks[1]["start_with"] is None


def test_daily_reuse_vs_refresh(api):
    onboard(api)
    first = api.client.post("/v1/picks", json={}, headers=A).json()
    again = api.client.post("/v1/picks", json={}, headers=A).json()
    assert again["reused"] is True and again["picks"] == first["picks"]
    assert first["generated_at"] == again["generated_at"]
    assert len(api.engine.calls) == 1 and api.writer.calls == 1
    # 19h later: still today's slate
    api.now[0] += timedelta(hours=19)
    assert api.client.post("/v1/picks", json={}, headers=A).json()["reused"] is True
    # refresh builds a new one
    fresh = api.client.post("/v1/picks", json={"refresh": True}, headers=A).json()
    assert fresh["reused"] is False and len(api.engine.calls) == 2
    # 21h after that one: stale, new slate without refresh
    api.now[0] += timedelta(hours=21)
    assert api.client.post("/v1/picks", json={}, headers=A).json()["reused"] is False
    assert len(api.engine.calls) == 3


def test_served_picks_excluded_from_next_slate(api):
    onboard(api)
    first = {p["artist_name"] for p in api.client.post("/v1/picks", json={}, headers=A).json()["picks"]}
    second_body = api.client.post("/v1/picks", json={"refresh": True}, headers=A).json()
    second = {p["artist_name"] for p in second_body["picks"]}
    assert first and second and not (first & second)
    excluded = {n.lower() for n in api.engine.calls[-1]["known_artist_names"]}
    assert {n.lower() for n in first} <= excluded


def test_served_history_is_the_bots_file(api, monkeypatch):
    """The bot's discover_artists filter reads what the API recorded."""
    from src import config
    from src.agents.orchestrator import DiscoverySession

    monkeypatch.setattr(config, "RECOMMENDATIONS_DIR", api.tmp / "recs")
    onboard(api)
    names = [p["artist_name"] for p in api.client.post("/v1/picks", json={}, headers=A).json()["picks"]]
    assert DiscoverySession(user_id="alice")._load_past_recommendations() == names


def test_discovery_timeout_is_504(api):
    api.engine.delay = 1.0
    api.service.discovery_timeout = 0.05
    onboard(api)  # the background build times out; the waiting request gets 504
    r = api.client.post("/v1/picks", json={}, headers=A)
    assert r.status_code == 504
    assert "too long" in r.json()["detail"]
    assert api.client.get("/v1/picks/status", headers=A).json() == {"state": "none"}


def test_refresh_rate_limit(api):
    onboard(api)
    for _ in range(10):
        assert api.client.post("/v1/picks", json={"refresh": True}, headers=A).status_code == 200
    r = api.client.post("/v1/picks", json={"refresh": True}, headers=A)
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    # non-refresh reads and other users are unaffected
    assert api.client.post("/v1/picks", json={}, headers=A).status_code == 200
    onboard(api, B)
    assert api.client.post("/v1/picks", json={"refresh": True}, headers=B).status_code == 200


def test_empty_slate_not_cached(api):
    api.engine.pool = 0
    onboard(api)
    body = api.client.post("/v1/picks", json={}, headers=A).json()
    assert body["picks"] == []
    api.engine.pool = 5
    assert len(api.client.post("/v1/picks", json={}, headers=A).json()["picks"]) == 5


# --- feedback -------------------------------------------------------------


def test_feedback(api):
    onboard(api, artists=["Duster"])
    r = api.client.post("/v1/feedback", json={"artist_name": "Artist 1", "verdict": "love"}, headers=A)
    assert r.status_code == 200
    assert r.json()["counts"] == {"liked": 2, "known": 0, "disliked": 0, "saved": 0}
    r = api.client.post("/v1/feedback", json={"artist_name": "Artist 1", "verdict": "dislike"}, headers=A)
    assert r.json()["counts"]["liked"] == 1 and r.json()["counts"]["disliked"] == 1
    r = api.client.post("/v1/feedback", json={"artist_name": "Artist 2", "verdict": "known"}, headers=A)
    assert r.json()["counts"]["known"] == 1
    prof = api.client.get("/v1/profile", headers=A).json()
    assert prof["disliked_artists"] == ["Artist 1"] and prof["known_artists"] == ["Artist 2"]
    assert api.client.post("/v1/feedback", json={"artist_name": "X", "verdict": "meh"},
                           headers=A).status_code == 422


# --- saved ----------------------------------------------------------------


def test_saved_add_list_delete(api):
    onboard(api)
    picks = api.client.post("/v1/picks", json={}, headers=A).json()["picks"]
    r = api.client.post("/v1/saved", json={"pick_id": picks[2]["id"]}, headers=A)
    assert r.status_code == 201
    saved = r.json()
    assert {k: v for k, v in saved.items() if k != "saved_at"} == picks[2]
    # idempotent
    assert api.client.post("/v1/saved", json={"pick_id": picks[2]["id"]}, headers=A).json() == saved
    api.client.post("/v1/saved", json={"pick_id": picks[0]["id"]}, headers=A)
    listed = api.client.get("/v1/saved", headers=A).json()["picks"]
    assert [p["id"] for p in listed] == [picks[2]["id"], picks[0]["id"]]
    # saved picks survive a new slate
    api.client.post("/v1/picks", json={"refresh": True}, headers=A)
    assert len(api.client.get("/v1/saved", headers=A).json()["picks"]) == 2
    assert api.client.delete(f"/v1/saved/{picks[2]['id']}", headers=A).status_code == 204
    assert api.client.delete(f"/v1/saved/{picks[2]['id']}", headers=A).status_code == 404
    assert [p["id"] for p in api.client.get("/v1/saved", headers=A).json()["picks"]] == [picks[0]["id"]]
    assert api.client.get("/v1/profile", headers=A).json()["counts"]["saved"] == 1


def test_save_unknown_pick_is_404(api):
    onboard(api)
    assert api.client.post("/v1/saved", json={"pick_id": "nope"}, headers=A).status_code == 404


# --- schema -----------------------------------------------------------------


def test_openapi_describes_v1(api):
    spec = api.client.get("/openapi.json").json()
    for path in ("/v1/health", "/v1/onboarding", "/v1/profile", "/v1/picks", "/v1/feedback",
                 "/v1/saved", "/v1/saved/{pick_id}"):
        assert path in spec["paths"], path
    assert spec["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
    pick = spec["components"]["schemas"]["Pick"]
    assert {"id", "start_with", "cover_url", "headline", "reason", "links"} <= set(pick["properties"])
    picks_op = spec["paths"]["/v1/picks"]["post"]
    assert {"200", "401", "409", "429", "503", "504"} <= set(picks_op["responses"])
    assert "security" not in spec["paths"]["/v1/health"]["get"]
