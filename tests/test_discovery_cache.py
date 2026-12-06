"""TTL cache, client caching rules, Discogs limiter, shared engine (no network)."""

import asyncio
import time

import httpx

from src.discovery.cache import MISS, NEGATIVE_TTL, POSITIVE_TTL, TTLCache
from src.discovery.discogs import SlidingWindowLimiter
from src.discovery import listenbrainz as lbmod
from src.discovery.listenbrainz import ListenBrainzClient, SimilarArtist


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# -- TTLCache -----------------------------------------------------------


def test_cache_hit_and_expiry():
    clock = FakeClock()
    c = TTLCache(clock=clock)
    assert c.get("k") is MISS
    c.set("k", "v", ttl=10)
    assert c.get("k") == "v"
    clock.now += 9.9
    assert c.get("k") == "v"
    clock.now += 0.2
    assert c.get("k") is MISS
    assert len(c) == 0  # expired entry removed on read


def test_cache_stores_none_distinctly_from_miss():
    c = TTLCache()
    c.set("absent", None)
    assert c.get("absent") is None
    assert c.get("absent") is not MISS


def test_cache_negative_ttl_is_shorter():
    clock = FakeClock()
    c = TTLCache(clock=clock)
    c.set("found", "x", ttl=POSITIVE_TTL)
    c.set("not_found", None, ttl=NEGATIVE_TTL)
    clock.now += NEGATIVE_TTL + 1
    assert c.get("not_found") is MISS
    assert c.get("found") == "x"
    clock.now += POSITIVE_TTL
    assert c.get("found") is MISS


def test_cache_evicts_oldest():
    c = TTLCache(max_entries=3)
    for k in "abcd":
        c.set(k, k)
    assert len(c) == 3
    assert c.get("a") is MISS
    assert [c.get(k) for k in "bcd"] == ["b", "c", "d"]
    # Re-setting a key makes it newest
    c.set("b", "B")
    c.set("e", "e")
    assert c.get("c") is MISS
    assert c.get("b") == "B"


def test_cache_default_bound_is_5000():
    assert TTLCache().max_entries == 5_000


# -- client caching rules ----------------------------------------------


def _lb(token=None):
    return ListenBrainzClient(token=token or "")


def test_find_mbid_cached_including_not_found_and_failures_not_cached():
    async def run():
        lb = _lb()
        replies = [
            {"artists": [{"id": "m-duster", "name": "Duster"}]},
            {"artists": [{"id": "x", "name": "Someone Else Entirely"}]},
            httpx.ConnectError("boom"),
            {"artists": [{"id": "m-low", "name": "Low"}]},
        ]
        calls = []

        async def fake_mb_get(path, params):
            calls.append(params["query"])
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        lb._mb_get = fake_mb_get
        assert await lb.find_mbid("Duster") == "m-duster"
        assert await lb.find_mbid(" duster") == "m-duster"
        assert len(calls) == 1
        assert await lb.find_mbid("Nobody") is None  # not found -> cached
        assert await lb.find_mbid("Nobody") is None
        assert len(calls) == 2
        assert await lb.find_mbid_safe("Low") is None  # network error -> not cached
        assert await lb.find_mbid("Low") == "m-low"
        assert len(calls) == 4
        await lb.close()

    asyncio.run(run())


def test_listenbrainz_mbid_failure_not_cached():
    async def run():
        lb = _lb()
        calls = []

        async def flaky(name):
            calls.append(name)
            raise httpx.ConnectError("down")

        lb.find_mbid = flaky
        assert await lb.similar_artists("Duster") == []
        assert await lb.similar_artists("Duster") == []
        assert len(calls) == 2  # not cached
        await lb.close()

    asyncio.run(run())


def test_listenbrainz_similar_cached_and_limited():
    async def run():
        lb = _lb()
        rows = [SimilarArtist("Low", "m-low", 10), SimilarArtist("Codeine", "m-codeine", 5)]
        lb.cache.set(("similar", "duster"), rows)
        assert await lb.similar_artists("Duster", limit=1) == rows[:1]
        assert [r.mbid for r in await lb.similar_artists("DUSTER")] == ["m-low", "m-codeine"]
        await lb.close()

    asyncio.run(run())


# -- popularity batching ------------------------------------------------


def _fake_popularity(lb, counts, fail_batches=()):
    batches = []

    async def fake_post(mbids):
        batches.append(list(mbids))
        if len(batches) - 1 in fail_batches:
            raise httpx.ConnectError("down")
        return [
            {"artist_mbid": m, "total_listen_count": None, "total_user_count": counts.get(m)}
            for m in mbids
        ]

    lb._post_popularity = fake_post
    return batches


def test_popularity_chunks_dedupes_and_caches(monkeypatch):
    monkeypatch.setattr(lbmod, "POPULARITY_BATCH_SIZE", 3)

    async def run():
        lb = _lb()
        mbids = [f"m{i}" for i in range(7)]
        counts = {m: i * 1000 for i, m in enumerate(mbids)}
        counts.pop("m6")  # ListenBrainz has no data for this one
        batches = _fake_popularity(lb, counts)
        out = await lb.popularity(mbids + ["m0", None, ""])
        assert [len(b) for b in batches] == [3, 3, 1]
        assert out["m2"] == 2000 and out["m6"] is None
        assert set(out) == set(mbids)
        # Everything cached now: no new batch
        again = await lb.popularity(mbids)
        assert again == out
        assert len(batches) == 3
        await lb.close()

    asyncio.run(run())


def test_popularity_failed_batch_not_cached(monkeypatch):
    monkeypatch.setattr(lbmod, "POPULARITY_BATCH_SIZE", 2)

    async def run():
        lb = _lb()
        counts = {"a": 1, "b": 2, "c": 3, "d": 4}
        batches = _fake_popularity(lb, counts, fail_batches={0})
        out = await lb.popularity(["a", "b", "c", "d"])
        assert out == {"c": 3, "d": 4}  # first batch failed: left out
        out = await lb.popularity(["a", "b", "c", "d"])
        assert out == counts  # retried just the failed MBIDs
        assert batches[-1] == ["a", "b"]
        await lb.close()

    asyncio.run(run())


def test_popularity_default_batch_size_under_api_max():
    assert 0 < lbmod.POPULARITY_BATCH_SIZE <= 1000


# -- albums: source choice and caching -----------------------------------


def test_albums_use_musicbrainz_without_token_and_cache():
    async def run():
        lb = _lb()
        calls = []

        async def fake_mb_get(path, params):
            calls.append(path)
            return {"release-groups": [{"id": "rg1", "title": "Stratosphere",
                                        "first-release-date": "1998-03-24",
                                        "primary-type": "Album", "secondary-types": []}]}

        lb._mb_get = fake_mb_get
        albums = await lb.top_albums("m-duster")
        assert [a.label() for a in albums] == ["Stratosphere (1998)"]
        assert albums[0].cover_url == "https://coverartarchive.org/release-group/rg1/front-500"
        await lb.top_albums("m-duster")
        assert calls == ["/release-group"]
        await lb.close()

    asyncio.run(run())


def test_albums_use_listenbrainz_with_token():
    async def run():
        lb = _lb(token="secret")
        assert lb.token == "secret"
        used = []

        async def fake_lb(mbid):
            used.append(mbid)
            return []

        async def no_mb(*a, **k):
            raise AssertionError("MusicBrainz must not be used when a token is set")

        lb._albums_from_listenbrainz = fake_lb
        lb._mb_get = no_mb
        assert await lb.top_albums("m1") == []
        assert used == ["m1"]
        await lb.close()

    asyncio.run(run())


def test_album_failure_not_cached():
    async def run():
        lb = _lb()
        calls = []

        async def failing(path, params):
            calls.append(path)
            raise httpx.ConnectError("down")

        lb._mb_get = failing
        assert await lb.top_albums("m1") == []
        assert await lb.top_albums("m1") == []
        assert len(calls) == 2
        await lb.close()

    asyncio.run(run())


# -- Discogs limiter ----------------------------------------------------


def test_sliding_window_limiter_blocks_past_limit():
    async def run():
        lim = SlidingWindowLimiter(max_calls=3, period=0.3)
        t0 = time.monotonic()
        await asyncio.gather(*[lim.acquire() for _ in range(3)])
        assert time.monotonic() - t0 < 0.1
        await asyncio.gather(*[lim.acquire() for _ in range(3)])
        assert time.monotonic() - t0 >= 0.3

    asyncio.run(run())


def test_discogs_limiter_is_global_55_per_minute():
    from src.discovery import discogs

    assert discogs.DISCOGS_LIMITER.max_calls == 55
    assert discogs.DISCOGS_LIMITER.period == 60.0


# -- shared engine ------------------------------------------------------


def test_get_shared_engine_returns_same_object():
    from src.discovery import shared

    async def run():
        e1 = shared.get_shared_engine()
        e2 = shared.get_shared_engine()
        assert e1 is e2
        assert e1.listenbrainz is e2.listenbrainz and e1.discogs is e2.discogs
        assert not hasattr(e1, "deezer")
        await shared.close_shared_engine()
        e3 = shared.get_shared_engine()
        assert e3 is not e1
        assert shared.get_shared_engine() is e3
        await shared.close_shared_engine()

    asyncio.run(run())


# -- engine popularity enrichment with a fake client --------------------


class _FakeLB:
    def __init__(self):
        self.lookups = []
        self.pop_calls = []

    async def find_mbid_safe(self, name):
        self.lookups.append(name)
        return f"mb-{name}"

    async def popularity(self, mbids):
        self.pop_calls.append(list(mbids))
        return {m: 25_000 for m in mbids}


def test_engine_popularity_resolves_top_10_then_one_batch():
    from src.discovery.engine import DiscoveryEngine
    from src.discovery.models import DiscoveryCandidate

    async def run():
        fake = _FakeLB()
        engine = DiscoveryEngine(bandcamp=None, discogs=None, listenbrainz=fake)
        cands = [DiscoveryCandidate(artist_name=f"s{i}", mbid=f"m{i}") for i in range(5)]
        cands += [DiscoveryCandidate(artist_name=f"d{i}") for i in range(15)]
        await engine._enrich_popularity(cands)
        assert fake.lookups == [f"d{i}" for i in range(10)]
        assert len(fake.pop_calls) == 1
        assert len(fake.pop_calls[0]) == 15
        assert all(c.popularity == 25_000 for c in cands[:15])
        assert all(c.popularity is None for c in cands[15:])

    asyncio.run(run())
