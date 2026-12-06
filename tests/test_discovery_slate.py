"""Slate builder, mixes and tier boundaries (no network)."""

from src.discovery.engine import (
    ESTABLISHED_MIN_LISTENERS,
    MID_MIN_LISTENERS,
    DiscoveryEngine,
    _tier_for,
    quota_for_mix,
)
from src.discovery.models import DiscoveryCandidate


def _cands(tier: str, n: int) -> list[DiscoveryCandidate]:
    return [DiscoveryCandidate(artist_name=f"{tier}-{i}", tier=tier) for i in range(n)]


def _pool(est=10, mid=10, deep=10, unknown=0):
    return _cands("established", est) + _cands("mid", mid) + _cands("deep_cut", deep) + _cands(
        "unknown", unknown
    )


def _count(slate, tier):
    return sum(1 for c in slate if c.tier == tier)


# -- tiers --------------------------------------------------------------


def test_tier_boundaries():
    assert ESTABLISHED_MIN_LISTENERS == 100_000
    assert MID_MIN_LISTENERS == 20_000
    assert _tier_for(None) == "unknown"
    assert _tier_for(0) == "deep_cut"
    assert _tier_for(19_999) == "deep_cut"
    assert _tier_for(20_000) == "mid"
    assert _tier_for(99_999) == "mid"
    assert _tier_for(100_000) == "established"


# -- quotas -------------------------------------------------------------


def test_quota_for_mix_values_and_fallback():
    assert quota_for_mix("balanced") == {"established": 2, "mid": 3, "deep_cut": 3}
    assert quota_for_mix("deep") == {"established": 0, "mid": 2, "deep_cut": 6}
    assert quota_for_mix("safe") == {"established": 4, "mid": 3, "deep_cut": 1}
    assert quota_for_mix("nonsense") == quota_for_mix("balanced")
    assert quota_for_mix(None) == quota_for_mix("balanced")
    assert quota_for_mix(" DEEP ") == quota_for_mix("deep")


# -- full pools ---------------------------------------------------------


def test_balanced_full_pool():
    slate = DiscoveryEngine._build_slate(_pool(), quota_for_mix("balanced"))
    assert len(slate) == 8
    assert (_count(slate, "established"), _count(slate, "mid"), _count(slate, "deep_cut")) == (2, 3, 3)
    # Interleaved, not famous-first
    assert slate[0].tier == "mid"


def test_default_quota_is_balanced():
    assert [c.artist_name for c in DiscoveryEngine._build_slate(_pool())] == [
        c.artist_name for c in DiscoveryEngine._build_slate(_pool(), quota_for_mix("balanced"))
    ]


def test_deep_full_pool():
    slate = DiscoveryEngine._build_slate(_pool(), quota_for_mix("deep"))
    assert len(slate) == 8
    assert (_count(slate, "established"), _count(slate, "mid"), _count(slate, "deep_cut")) == (0, 2, 6)


def test_safe_full_pool():
    slate = DiscoveryEngine._build_slate(_pool(), quota_for_mix("safe"))
    assert len(slate) == 8
    assert (_count(slate, "established"), _count(slate, "mid"), _count(slate, "deep_cut")) == (4, 3, 1)


def test_picks_strongest_first_within_tier():
    slate = DiscoveryEngine._build_slate(_pool(), quota_for_mix("balanced"))
    mids = [c.artist_name for c in slate if c.tier == "mid"]
    assert mids == ["mid-0", "mid-1", "mid-2"]


# -- shortfalls ---------------------------------------------------------


def test_balanced_shortfall_fills_from_other_tiers():
    # No established artists: their 2 slots go to deep cuts first.
    slate = DiscoveryEngine._build_slate(_pool(est=0), quota_for_mix("balanced"))
    assert len(slate) == 8
    assert _count(slate, "established") == 0
    assert _count(slate, "deep_cut") == 5
    assert _count(slate, "mid") == 3


def test_balanced_shortfall_uses_unknown_before_established():
    pool = _pool(est=5, mid=1, deep=1, unknown=3)
    slate = DiscoveryEngine._build_slate(pool, quota_for_mix("balanced"))
    assert len(slate) == 8
    # 2 est + 1 mid + 1 deep by quota; 4 short -> 3 unknown, then 1 established
    assert _count(slate, "unknown") == 3
    assert _count(slate, "established") == 3


def test_deep_never_uses_established_while_others_remain():
    pool = _pool(est=10, mid=4, deep=3, unknown=2)
    slate = DiscoveryEngine._build_slate(pool, quota_for_mix("deep"))
    assert len(slate) == 8
    assert _count(slate, "established") == 0
    assert _count(slate, "deep_cut") == 3
    assert _count(slate, "mid") == 4  # 2 by quota + 2 filling
    assert _count(slate, "unknown") == 1


def test_deep_uses_established_as_last_resort():
    pool = _pool(est=10, mid=1, deep=2, unknown=0)
    slate = DiscoveryEngine._build_slate(pool, quota_for_mix("deep"))
    assert len(slate) == 8
    assert _count(slate, "established") == 5
    # Fillers come after the quota picks
    assert all(c.tier != "established" for c in slate[:3])


def test_safe_shortfall():
    slate = DiscoveryEngine._build_slate(_pool(est=1), quota_for_mix("safe"))
    assert len(slate) == 8
    assert _count(slate, "established") == 1
    assert _count(slate, "deep_cut") == 4  # 1 by quota + 3 filling
    assert _count(slate, "mid") == 3


def test_small_pool_returns_everything_once():
    pool = _pool(est=1, mid=1, deep=1)
    for mix in ("balanced", "deep", "safe"):
        slate = DiscoveryEngine._build_slate(pool, quota_for_mix(mix))
        assert len(slate) == 3
        assert len({id(c) for c in slate}) == 3


# -- card dict ----------------------------------------------------------


def test_to_dict_hides_card_fields_but_to_card_dict_has_them():
    c = DiscoveryCandidate(
        artist_name="X",
        mbid="abc",
        popularity=1234,
        albums=["One (1990)"],
        cover_url="https://img/x.jpg",
        album_covers={"One (1990)": "https://img/x.jpg"},
    )
    d = c.to_dict()
    for k in ("cover_url", "album_covers", "musicbrainz_url", "deezer_url", "deezer_fans", "mbid"):
        assert k not in d
    assert d["listeners"] == 1234
    card = c.to_card_dict()
    assert card["cover_url"] == "https://img/x.jpg"
    assert card["album_covers"] == {"One (1990)": "https://img/x.jpg"}
    assert card["musicbrainz_url"] == "https://musicbrainz.org/artist/abc"
    assert "deezer_url" not in card
    extra = ("cover_url", "album_covers", "musicbrainz_url")
    assert {k: v for k, v in card.items() if k not in extra} == d


def test_card_dict_without_mbid():
    card = DiscoveryCandidate(artist_name="Y").to_card_dict()
    assert card["musicbrainz_url"] is None
    assert card["album_covers"] == {}
    assert card["cover_url"] is None
