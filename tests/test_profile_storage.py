"""FileStorage feedback helpers and TasteProfile backwards compatibility."""

from __future__ import annotations

import asyncio
import json

import pytest

from src.models.taste_profile import ArtistProfile, TasteProfile
from src.storage.file_storage import FileStorage


def run(coro):
    return asyncio.run(coro)


def test_old_profile_json_without_new_fields_loads(tmp_path):
    old = {
        "user_id": "u1",
        "known_artists": [{"name": "billy woods", "genres": ["hip-hop"], "reasons_liked": []}],
        "dimensions": [{"name": "lyrical_density", "score": 9, "description": ""}],
        "summary": "dense rap",
        "anti_preferences": ["autotune"],
    }
    (tmp_path / "u1.json").write_text(json.dumps(old))
    p = run(FileStorage(tmp_path).load_profile("u1"))
    assert p.known_artists[0].name == "billy woods"
    assert p.liked_artists == [] and p.disliked_artists == []
    assert p.mix_preference == "balanced"
    assert p.weekly_picks is False


def test_add_known_artist_creates_profile_and_dedupes(tmp_path):
    st = FileStorage(tmp_path)
    p = run(st.add_known_artist("u2", "Ka"))
    assert [a.name for a in p.known_artists] == ["Ka"]
    p = run(st.add_known_artist("u2", "ka"))
    assert [a.name for a in p.known_artists] == ["Ka"]
    reloaded = run(st.load_profile("u2"))
    assert [a.name for a in reloaded.known_artists] == ["Ka"]


def test_record_feedback_love_dislike_known(tmp_path):
    st = FileStorage(tmp_path)
    run(st.save_profile(TasteProfile(user_id="u3", known_artists=[ArtistProfile(name="Grouper")])))

    p = run(st.record_feedback("u3", "Duster", "love"))
    assert p.liked_artists == ["Duster"]
    p = run(st.record_feedback("u3", "duster", "love"))
    assert p.liked_artists == ["Duster"]

    p = run(st.record_feedback("u3", "DUSTER", "dislike"))
    assert p.liked_artists == [] and p.disliked_artists == ["DUSTER"]

    p = run(st.record_feedback("u3", "Duster", "love"))
    assert p.disliked_artists == [] and p.liked_artists == ["Duster"]

    p = run(st.record_feedback("u3", "grouper", "known"))
    assert [a.name for a in p.known_artists] == ["Grouper"]
    p = run(st.record_feedback("u3", "Have a Nice Life", "known"))
    assert [a.name for a in p.known_artists] == ["Grouper", "Have a Nice Life"]

    reloaded = run(st.load_profile("u3"))
    assert reloaded.liked_artists == ["Duster"]
    assert len(reloaded.known_artists) == 2

    with pytest.raises(ValueError):
        run(st.record_feedback("u3", "Duster", "meh"))


def test_mix_and_weekly(tmp_path):
    st = FileStorage(tmp_path)
    assert run(st.set_mix_preference("u4", "deep")).mix_preference == "deep"
    with pytest.raises(ValueError):
        run(st.set_mix_preference("u4", "obscure"))
    assert run(st.load_profile("u4")).mix_preference == "deep"
    assert run(st.set_weekly_picks("u4", True)).weekly_picks is True
    assert run(st.load_profile("u4")).weekly_picks is True
    assert run(st.set_weekly_picks("u4", False)).weekly_picks is False


def test_atomic_write_leaves_no_temp_files_and_concurrent_updates_survive(tmp_path):
    st = FileStorage(tmp_path)

    async def many():
        await asyncio.gather(*(st.record_feedback("u5", f"Artist {i}", "love") for i in range(20)))

    run(many())
    p = run(st.load_profile("u5"))
    assert len(p.liked_artists) == 20
    assert sorted(f.name for f in tmp_path.iterdir()) == ["u5.json"]


def test_feedback_verdicts_are_exclusive(tmp_path):
    import asyncio
    from src.storage.file_storage import FileStorage

    async def run():
        st = FileStorage(tmp_path)
        for v in ("love", "known", "dislike", "known", "love"):
            p = await st.record_feedback("u1", "Yves Tumor", v)
            lists = {
                "love": [a.lower() for a in p.liked_artists],
                "known": list(p.known_artist_names),
                "dislike": [a.lower() for a in p.disliked_artists],
            }
            assert [k for k, names in lists.items() if "yves tumor" in names] == [v]
    asyncio.run(run())
