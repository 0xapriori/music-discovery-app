"""App wiring: SPA serving, reserved paths, removed legacy routes, headers, CORS, logging."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from server.main import configure_api_logging, create_app


@pytest.fixture
def dist(tmp_path):
    root = tmp_path / "web" / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<html>INDEX</html>")
    (root / "assets" / "app.js").write_text("console.log('app')")
    (root / "favicon.ico").write_text("ICON")
    (tmp_path / "web" / "secret.txt").write_text("SECRET")
    (tmp_path / "secret.txt").write_text("SECRET")
    return root


@pytest.fixture
def client(dist, monkeypatch):
    monkeypatch.setenv("API_DEV_TOKENS", "tok:alice")
    monkeypatch.delenv("API_CORS_ORIGINS", raising=False)
    with TestClient(create_app(static_dir=dist)) as c:
        yield c


def test_spa_serves_index_and_files(client):
    assert client.get("/").text == "<html>INDEX</html>"
    assert client.get("/picks").text == "<html>INDEX</html>"
    assert client.get("/saved/123").text == "<html>INDEX</html>"
    assert client.get("/favicon.ico").text == "ICON"
    assert client.get("/assets/app.js").status_code == 200
    assert client.get("/missing.png").status_code == 404
    assert client.head("/").status_code == 200


@pytest.mark.parametrize("path", ["/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt",
                                  "/%2e%2e/%2e%2e/secret.txt", "/assets/../../secret.txt",
                                  "/%2fetc%2fpasswd", "//etc/passwd"])
def test_spa_never_serves_outside_dist(client, path):
    r = client.get(path)
    assert "SECRET" not in r.text and "root:" not in r.text


def test_reserved_paths_not_shadowed(client):
    r = client.get("/v1/nope")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
    assert client.get("/openapi.json").json()["info"]["title"] == "Music Discovery API"
    assert client.get("/v1/health").json() == {"status": "ok"}
    assert client.get("/v1/profile").status_code == 401


def test_legacy_routes_removed(client):
    for path in ("/api/profiles", "/api/profiles/alice", "/api/recommendations/alice", "/api/health"):
        assert client.get(path).status_code == 404, path
    paths = client.get("/openapi.json").json()["paths"]
    assert not [p for p in paths if p.startswith("/api") or p.startswith("/ws")]
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/chat"):
            pass


def test_security_headers(client):
    for path in ("/v1/health", "/", "/v1/profile"):
        r = client.get(path)
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "no-referrer"


def test_cors_same_origin_by_default(client):
    r = client.get("/v1/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers


def test_cors_env_override(dist, monkeypatch):
    monkeypatch.setenv("API_CORS_ORIGINS", "http://localhost:5173, https://app.example")
    with TestClient(create_app(static_dir=dist)) as c:
        r = c.options("/v1/picks", headers={"Origin": "http://localhost:5173",
                                            "Access-Control-Request-Method": "POST",
                                            "Access-Control-Request-Headers": "authorization,content-type"})
        assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
        r = c.get("/v1/health", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in r.headers


def test_no_static_dir(monkeypatch):
    with TestClient(create_app(static_dir=None)) as c:
        assert c.get("/").status_code == 404
        assert c.get("/v1/health").status_code == 200


def test_api_logging_prints_info(capfd):
    configure_api_logging()
    configure_api_logging()  # idempotent: one handler
    assert len([h for h in logging.getLogger("src").handlers if getattr(h, "_api_handler", False)]) == 1
    logging.getLogger("src.services.picks_service").info("Slate timing probe")
    assert "Slate timing probe" in capfd.readouterr().err


def test_lifespan_closes_shared_engine(monkeypatch):
    import src.discovery.shared as shared

    closed = []

    async def fake_close():
        closed.append(True)

    monkeypatch.setattr(shared, "close_shared_engine", fake_close)
    with TestClient(create_app(static_dir=None)):
        pass
    assert closed == [True]
