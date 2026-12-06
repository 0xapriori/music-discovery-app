"""Unit tests for the services behind /v1. Offline: fakes only."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.services import pick_writer as pw
from src.services.links import music_search_urls
from src.services.picks_service import (
    RefreshRateLimited,
    RefreshRateLimiter,
    apply_copy,
    match_album,
    pick_id_for,
)
from src.storage.picks import append_recommendation_history, load_recommendation_history
from src.tools.recommendations import _save_recommendations_md_impl

REPO = Path(__file__).resolve().parent.parent


def _pick(**kw):
    base = {"id": "p1", "artist_name": "Duster", "tier": "mid", "listeners": 5, "similar_to": ["Low"],
            "albums": ["Stratosphere (1998)"], "default_cover_url": "d", "album_covers": {},
            "musicbrainz_url": None}
    base.update(kw)
    return base


def test_ids():
    assert pick_id_for("Duster", "abc-123") == "abc-123"
    assert pick_id_for("Sigur Rós", None) == "sigur-ros"
    jp = pick_id_for("坂本龍一", None)
    assert jp.startswith("a-") and jp == pick_id_for("坂本龍一", None)


def test_match_album():
    albums = ["Stratosphere (1998)", "Contemporary Movement (2000)"]
    assert match_album("Stratosphere (1998)", albums) == "Stratosphere (1998)"
    assert match_album(" stratosphere ", albums) == "Stratosphere (1998)"
    assert match_album("Strato", albums) is None
    assert match_album("", albums) is None and match_album(None, albums) is None


@pytest.mark.parametrize("items", [None, [], ["junk"], [{"id": 1}], [{"id": "p1", "headline": " ", "reason": "r"}],
                                   [{"id": "other", "headline": "h", "reason": "r", "start_with": ""}]])
def test_apply_copy_falls_back(items):
    out, fallbacks = apply_copy([_pick()], items)
    assert fallbacks == 1
    assert out[0]["headline"] == "For fans of Low" and out[0]["start_with"] is None


def test_apply_copy_no_similar_to_and_deep_cut():
    out, _ = apply_copy([_pick(similar_to=[], tier="deep_cut")], None)
    assert out[0]["headline"] == "A new pick for you"
    assert out[0]["reason"].endswith("This one is a deep cut.")


def test_links_match_bot_helper():
    import telegram_bot as tb

    urls = music_search_urls("Duster", "Stratosphere")
    md = tb._music_links("Duster", "Stratosphere")
    assert f"[Bandcamp]({urls['bandcamp']})" in md and f"[Apple Music]({urls['apple_music']})" in md


def test_rate_limiter_window():
    t = [0.0]
    lim = RefreshRateLimiter(limit=2, window_seconds=100, clock=lambda: t[0])
    lim.hit("u"); lim.hit("u")
    with pytest.raises(RefreshRateLimited) as e:
        lim.hit("u")
    assert 0 < e.value.retry_after <= 101
    lim.hit("v")  # per user
    t[0] = 100.0
    lim.hit("u")  # window passed


def test_bot_tool_and_api_share_history(tmp_path):
    _save_recommendations_md_impl("42", [{"artist_name": "Ka"}], output_dir=tmp_path, open_after_save=False)
    append_recommendation_history("42", [{"artist_name": "Duster", "source": "api"}], tmp_path)
    data = json.loads((tmp_path / "42.json").read_text())
    assert data["user_id"] == "42" and "last_updated" in data
    assert [r["artist_name"] for r in load_recommendation_history("42", tmp_path)] == ["Ka", "Duster"]
    assert all("recommended_date" in r for r in data["recommendations"])
    assert not list(tmp_path.glob(".*.tmp"))


def test_data_dir_env_override(tmp_path):
    env = {**os.environ, "MUSIC_DISCOVERY_DATA_DIR": str(tmp_path / "d")}
    out = subprocess.run(
        [sys.executable, "-c", "from src import config; print(config.DATA_DIR); print(config.RECOMMENDATIONS_DIR)"],
        cwd=REPO, env=env, capture_output=True, text=True, check=True,
    ).stdout.split()
    assert out == [str(tmp_path / "d"), str(tmp_path / "d" / "recommendations")]
    assert (tmp_path / "d" / "profiles").is_dir()


# --- Anthropic writer with a fake client ------------------------------------


class _FakeMessages:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def _response(text="", stop_reason="end_turn"):
    return SimpleNamespace(
        stop_reason=stop_reason, stop_details=None,
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=1, output_tokens=1),
    )


def _writer(response):
    msgs = _FakeMessages(response)
    return pw.AnthropicPickWriter(client=SimpleNamespace(messages=msgs), model="claude-haiku-5-5"), msgs


def test_writer_request_and_parse():
    text = json.dumps({"picks": [{"id": "p1", "headline": "h", "reason": "r", "start_with": "Stratosphere (1998)"}]})
    writer, msgs = _writer(_response(text))
    items = asyncio.run(writer.write(None, [_pick()]))
    assert items == [{"id": "p1", "headline": "h", "reason": "r", "start_with": "Stratosphere (1998)"}]
    kw = msgs.kwargs
    assert kw["model"] == "claude-haiku-5-5"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert kw["output_config"]["effort"] == "low"
    for banned in ("temperature", "top_p", "top_k", "thinking", "tool_choice"):
        assert banned not in kw
    assert "Duster" in kw["messages"][0]["content"]


@pytest.mark.parametrize("resp", [_response("{}", "refusal"), _response("{", "max_tokens"),
                                  _response("not json"), _response('{"picks": [{"id": "p1"}]}')])
def test_writer_bad_output_raises(resp):
    writer, _ = _writer(resp)
    with pytest.raises(pw.PickWriterError):
        asyncio.run(writer.write(None, [_pick()]))


def test_writer_without_key_raises(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(pw.PickWriterError):
        asyncio.run(pw.AnthropicPickWriter(model="claude-haiku-5-5").write(None, [_pick()]))


def test_model_name_selection(monkeypatch):
    monkeypatch.delenv("API_PICKS_MODEL", raising=False)
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")
    assert pw.pick_copy_model_name() == "claude-haiku-5-5"
    monkeypatch.setenv("LLM_MODEL", "claude-sonnet-5-5")
    assert pw.pick_copy_model_name() == "claude-sonnet-5-5"
    monkeypatch.setenv("API_PICKS_MODEL", "claude-opus-5-5")
    assert pw.pick_copy_model_name() == "claude-opus-5-5"
