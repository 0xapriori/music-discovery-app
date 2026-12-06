"""Anonymous registration, auth modes, profile editing routes, account deletion, picks status."""

from __future__ import annotations

import time

from test_api_v1 import A, api, onboard  # noqa: F401  (api is a fixture)

from src.storage.accounts import hash_token


def _register(api, ip="203.0.113.5"):
    return api.client.post("/v1/register", headers={"X-Forwarded-For": f"{ip}, 10.0.0.1"})


def test_register_disabled_is_403(api):
    assert api.client.post("/v1/register").status_code == 403


def test_register_and_use_token(api, monkeypatch):
    monkeypatch.setenv("API_OPEN_REGISTRATION", "1")
    r = _register(api)
    assert r.status_code == 201
    body = r.json()
    token, user_id = body["token"], body["user_id"]
    assert len(token) == 43 and user_id.startswith("u_") and len(user_id) == 14
    h = {"Authorization": f"Bearer {token}"}
    assert api.client.get("/v1/profile", headers=h).status_code == 200
    onboard(api, h, artists=["Grouper"])
    assert api.client.get("/v1/profile", headers=h).json()["liked_artists"] == ["Grouper"]
    # only the hash is stored
    raw = (api.tmp / "api" / "accounts.json").read_text()
    assert token not in raw and hash_token(token) in raw
    # users stay isolated: dev user alice does not see it
    assert api.client.get("/v1/profile", headers=A).json()["liked_artists"] == []


def test_register_rate_limit_per_ip(api, monkeypatch):
    monkeypatch.setenv("API_OPEN_REGISTRATION", "1")
    for _ in range(5):
        assert _register(api).status_code == 201
    r = _register(api)
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    assert _register(api, ip="198.51.100.7").status_code == 201


def test_auth_modes(api, monkeypatch):
    # registration on, no dev tokens: registered tokens work, unknown -> 401
    monkeypatch.setenv("API_OPEN_REGISTRATION", "1")
    token = _register(api).json()["token"]
    monkeypatch.delenv("API_DEV_TOKENS")
    assert api.client.get("/v1/profile", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert api.client.get("/v1/profile", headers=A).status_code == 401
    assert api.client.get("/v1/profile").status_code == 401
    # both off -> 503
    monkeypatch.setenv("API_OPEN_REGISTRATION", "0")
    assert api.client.get("/v1/profile", headers={"Authorization": f"Bearer {token}"}).status_code == 503
    # dev tokens on, registration off: registered tokens still accepted
    monkeypatch.setenv("API_DEV_TOKENS", "tok-a:alice")
    assert api.client.get("/v1/profile", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert api.client.get("/v1/profile", headers=A).status_code == 200


def test_profile_artists_and_mix(api):
    r = api.client.post("/v1/profile/artists", json={"loved_artists": ["Low", "low", "Codeine"]}, headers=A)
    assert r.status_code == 200 and r.json()["liked_artists"] == ["Low", "Codeine"]
    r = api.client.post("/v1/profile/artists", json={"loved_artists": ["Duster"]}, headers=A)
    assert r.json()["liked_artists"] == ["Low", "Codeine", "Duster"]
    assert api.engine.calls == []  # adding artists does not start a build
    r = api.client.put("/v1/profile/mix", json={"mix": "deep"}, headers=A)
    assert r.status_code == 200 and r.json()["mix_preference"] == "deep"
    for bad in ({"mix": "loud"}, {}):
        assert api.client.put("/v1/profile/mix", json=bad, headers=A).status_code == 422
    for bad in ({"loved_artists": []}, {"loved_artists": ["x"] * 16}):
        assert api.client.post("/v1/profile/artists", json=bad, headers=A).status_code == 422
    assert api.client.put("/v1/profile/mix", json={"mix": "deep"}).status_code == 401


def test_onboarding_starts_background_build_and_status(api):
    assert api.client.get("/v1/picks/status", headers=A).json() == {"state": "none"}
    api.engine.delay = 0.3
    onboard(api)
    assert api.client.get("/v1/picks/status", headers=A).json() == {"state": "building"}
    r = api.client.post("/v1/picks", json={}, headers=A)  # waits on the same build
    assert r.status_code == 200 and len(r.json()["picks"]) == 8
    assert len(api.engine.calls) == 1
    st = api.client.get("/v1/picks/status", headers=A).json()
    assert st["state"] == "ready" and st["generated_at"] == r.json()["generated_at"]
    # onboarding again while today's slate is fresh does not rebuild
    onboard(api, artists=["Low"])
    assert api.client.get("/v1/picks/status", headers=A).json()["state"] == "ready"
    assert len(api.engine.calls) == 1


def test_concurrent_picks_share_one_build(api):
    import threading

    api.engine.delay = 0.3
    api.client.post("/v1/profile/artists", json={"loved_artists": ["Duster"]}, headers=A)  # no build
    results = []

    def call():
        results.append(api.client.post("/v1/picks", json={}, headers=A).json())

    threads = [threading.Thread(target=call) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(api.engine.calls) == 1
    assert len({r["generated_at"] for r in results}) == 1


def test_delete_account(api, monkeypatch):
    monkeypatch.setenv("API_OPEN_REGISTRATION", "1")
    body = _register(api).json()
    h, uid = {"Authorization": f"Bearer {body['token']}"}, body["user_id"]
    onboard(api, h)
    pick_id = api.client.post("/v1/picks", json={}, headers=h).json()["picks"][0]["id"]
    api.client.post("/v1/saved", json={"pick_id": pick_id}, headers=h)
    files = [api.tmp / "profiles" / f"{uid}.json", api.tmp / "recs" / f"{uid}.json",
             api.tmp / "api" / "slates" / f"{uid}.json", api.tmp / "api" / "saved" / f"{uid}.json"]
    assert all(f.exists() for f in files)
    # alice's data must survive
    onboard(api, A, artists=["Low"])

    assert api.client.delete("/v1/account", headers=h).status_code == 204
    assert not any(f.exists() for f in files)
    assert not list((api.tmp / "recs").glob(f".{uid}*"))
    assert uid not in (api.tmp / "api" / "accounts.json").read_text()
    assert api.client.get("/v1/profile", headers=h).status_code == 401
    assert api.client.get("/v1/profile", headers=A).json()["liked_artists"] == ["Low"]
    assert (api.tmp / "profiles" / "alice.json").exists()


def test_delete_account_cancels_running_build(api):
    api.engine.delay = 5.0
    api.service.discovery_timeout = 10.0
    onboard(api)
    assert api.client.get("/v1/picks/status", headers=A).json()["state"] == "building"
    t0 = time.monotonic()
    assert api.client.delete("/v1/account", headers=A).status_code == 204
    assert time.monotonic() - t0 < 2
    assert api.client.get("/v1/picks/status", headers=A).json() == {"state": "none"}
    assert not (api.tmp / "api" / "slates" / "alice.json").exists()
