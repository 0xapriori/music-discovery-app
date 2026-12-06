"""The model sometimes sends the mix value wrapped in extra quotes."""
import asyncio
import json
import sys
import types

from src.agents.orchestrator import DiscoverySession


class _Cand:
    def __init__(self, name):
        self.artist_name = name

    def to_dict(self):
        return {"artist_name": self.artist_name}

    def to_card_dict(self):
        return {"artist_name": self.artist_name, "cover_url": None, "deezer_url": None}


class _Engine:
    def __init__(self):
        self.calls = []

    async def discover(self, **kwargs):
        self.calls.append(kwargs)
        return [_Cand("Someone")]


def _run(mix_value, tmp_path, monkeypatch):
    import src.storage.file_storage as fs
    monkeypatch.setattr(fs, "PROFILES_DIR", tmp_path)
    session = DiscoverySession(user_id="42")
    session._discovery = _Engine()
    monkeypatch.setattr(session, "_load_past_recommendations", lambda: [])
    out = asyncio.run(session._handle_discover_artists({"tags": ["drone"], "mix": mix_value}))
    assert json.loads(out)[0]["artist_name"] == "Someone"
    return session._discovery.calls[0]["mix"]


def test_quoted_mix_is_normalised(tmp_path, monkeypatch):
    assert _run('"deep"', tmp_path, monkeypatch) == "deep"
    assert _run(" Deep ", tmp_path, monkeypatch) == "deep"
    assert _run("'safe'", tmp_path, monkeypatch) == "safe"


def test_invalid_mix_falls_back_to_balanced(tmp_path, monkeypatch):
    assert _run("loud", tmp_path, monkeypatch) == "balanced"
    assert _run(None, tmp_path, monkeypatch) == "balanced"
