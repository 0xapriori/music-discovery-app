"""No critic ratings reach a language model or user-facing copy (owner decision 2026-12-06)."""

from __future__ import annotations

import asyncio
import json

import pytest

from src.agents.orchestrator import DiscoverySession
from src.agents.prompts import ORCHESTRATOR_PROMPT, PICK_COPY_PROMPT
from src.discovery.models import DiscoveryCandidate
from src.services.discovery_service import strip_critic_ratings
from src.services.pick_writer import build_model_input
from src.services.picks_service import apply_copy, candidate_to_pick
from src.storage.file_storage import FileStorage

BANNED = ("Fantano", "Scaruffi", "/10")


def _rated_candidates() -> list[DiscoveryCandidate]:
    return [
        DiscoveryCandidate(artist_name="Rated One", bio="Slowcore trio from Duluth. Fantano rated: Album A (8/10), Album B (7/10)",
                           tags=["slowcore"], albums=["Album A (1999)"], similar_to=["Low"], tier="mid", mbid="m1"),
        DiscoveryCandidate(artist_name="Rated Two", bio="Scaruffi rated: Opus (8.5/10). Fantano rated: Opus (9/10)",
                           tags=["drone"], albums=["Opus (1994)"], similar_to=["Grouper"], tier="deep_cut"),
        DiscoveryCandidate(artist_name="Rated Three", bio="x" * 280 + ". Scaruffi rated: Long Album Na",
                           tags=["shoegaze"]),
    ]


class _Engine:
    async def discover(self, **kwargs):
        return _rated_candidates()


def _assert_clean(text: str) -> None:
    for word in BANNED:
        assert word not in text, word


@pytest.mark.parametrize("bio,expected", [
    ("Band. Fantano rated: A (8/10)", "Band"),
    ("Scaruffi rated: A (8/10)", ""),
    ("No ratings here.", "No ratings here."),
    ("Band. Scaruffi rat", "Band"),  # truncated marker
])
def test_strip_critic_ratings(bio, expected):
    assert strip_critic_ratings(bio) == expected


def test_bot_path_sends_no_ratings_to_model(tmp_path, monkeypatch):
    s = DiscoverySession(user_id="u1")
    s._storage = FileStorage(tmp_path)
    s._discovery = _Engine()
    monkeypatch.setattr(s, "_load_past_recommendations", lambda: [])
    out = asyncio.run(s._handle_discover_artists({"tags": ["slowcore"]}))
    _assert_clean(out)
    sent = json.loads(out)
    assert sent[0]["bio"] == "Slowcore trio from Duluth"  # the rest of the bio survives
    assert "bio" not in sent[1]
    _assert_clean(json.dumps(s.last_slate))


def test_api_path_sends_no_ratings_to_model():
    picks = [candidate_to_pick(c) for c in _rated_candidates()]
    _assert_clean(json.dumps(picks))
    _assert_clean(build_model_input(None, picks))


def test_api_flow_writer_input_has_no_ratings(tmp_path, monkeypatch):
    from src.services.picks_service import PicksService
    from src.storage.picks import FilePicksStore
    from src.models.taste_profile import TasteProfile

    seen = []

    class Writer:
        async def write(self, profile, picks):
            seen.append(build_model_input(profile, picks))
            return []

    storage = FileStorage(tmp_path / "p")
    asyncio.run(storage.save_profile(TasteProfile(user_id="u", liked_artists=["Low"])))
    svc = PicksService(storage, FilePicksStore(tmp_path / "a", history_dir=tmp_path / "r"),
                       lambda: _Engine(), Writer())
    slate = asyncio.run(svc.get_picks("u"))
    assert seen and len(slate["picks"]) == 3
    _assert_clean(seen[0])
    _assert_clean(json.dumps(slate))


def test_rating_text_in_model_output_is_removed():
    pick = candidate_to_pick(_rated_candidates()[0])
    items = [{"id": pick["id"], "headline": "Rated 9/10 by the critics",
              "reason": "Dreamy, patient guitars like Low. Fantano gave it an 8/10. Start slow.",
              "start_with": "Album A (1999)"}]
    out, _ = apply_copy([pick], items)
    assert out[0]["headline"] == "For fans of Low"
    assert out[0]["reason"] == "Dreamy, patient guitars like Low. Start slow."
    items[0]["reason"] = "Scaruffi loved it."
    out, _ = apply_copy([pick], items)
    assert out[0]["reason"].startswith("Rated One came up through listeners of Low")


def test_prompts():
    assert "Fantano" not in ORCHESTRATOR_PROMPT and "Scaruffi" not in ORCHESTRATOR_PROMPT
    assert "critic ratings" in PICK_COPY_PROMPT and "years" in PICK_COPY_PROMPT
