"""Studio-album selection from fake MusicBrainz / ListenBrainz JSON (no network)."""

from src.discovery.albums import (
    Album,
    albums_from_release_groups,
    albums_from_top_release_groups,
    base_title,
)


def _rg(title, date, primary="Album", secondary=(), rgid=None):
    return {
        "id": rgid or f"rg-{title}",
        "title": title,
        "first-release-date": date,
        "primary-type": primary,
        "secondary-types": list(secondary),
    }


# -- MusicBrainz release-group browse -----------------------------------


def test_mb_keeps_studio_albums_oldest_first():
    data = {
        "release-groups": [
            _rg("Before and After Science", "1977-12"),
            _rg("Here Come the Warm Jets", "1974-01"),
            _rg("Another Green World", "1975-09"),
            _rg("Instrumentals", "1986", secondary=["Compilation"]),
            _rg("Live at the Roundhouse", "1990", secondary=["Live"]),
            _rg("Apollo OST", "1983", secondary=["Soundtrack"]),
            _rg("Remixes", "2000", secondary=["Remix"]),
            _rg("Early Demos", "1972", secondary=["Demo"]),
            _rg("Some Single", "1975", primary="Single"),
            _rg("An EP", "1976", primary="EP"),
        ]
    }
    out = albums_from_release_groups(data)
    assert [a.label() for a in out] == [
        "Here Come the Warm Jets (1974)",
        "Another Green World (1975)",
        "Before and After Science (1977)",
    ]
    assert out[0].release_group_mbid == "rg-Here Come the Warm Jets"
    assert out[0].cover_url == (
        "https://coverartarchive.org/release-group/rg-Here Come the Warm Jets/front-500"
    )


def test_mb_undated_last_limit_and_dedupe():
    data = {
        "release-groups": [
            _rg("Undated", ""),
            _rg("B", "2001-01-01"),
            _rg("A", "1999"),
            _rg("A (Deluxe Edition)", "2010"),
            _rg("C", "2003"),
            _rg("D", "2004"),
            _rg("E", "2005"),
            _rg("F", "2006"),
            _rg("G", "2007"),
        ]
    }
    out = albums_from_release_groups(data, limit=6)
    assert [a.label() for a in out] == [
        "A (1999)", "B (2001)", "C (2003)", "D (2004)", "E (2005)", "F (2006)"
    ]
    everything = albums_from_release_groups(data, limit=50)
    assert everything[-1].label() == "Undated"
    assert sum(a.title == "A" for a in everything) == 1


def test_mb_title_heuristics_only_when_type_data_missing():
    data = {
        "release-groups": [
            {"id": "1", "title": "Greatest Hits", "first-release-date": "1990"},
            {"id": "2", "title": "Real Record", "first-release-date": "1991"},
            # Typed as a plain album: trust MusicBrainz even if the title looks odd
            _rg("Sessions", "1992"),
        ]
    }
    assert [a.title for a in albums_from_release_groups(data)] == ["Real Record", "Sessions"]


def test_mb_empty_payload():
    assert albums_from_release_groups({}) == []
    assert albums_from_release_groups({"release-groups": []}) == []


# -- ListenBrainz top-release-groups (token endpoint) -------------------


def _top(name, listens, date="2000-01-01", rg_type="Album", rgid=None):
    return {
        "artist": {"name": "X", "artists": []},
        "release": {"name": name, "date": date, "type": rg_type},
        "release_group": {"name": name, "date": date, "type": rg_type, "caa_id": 1},
        "release_group_mbid": rgid or f"rg-{name}",
        "total_listen_count": listens,
        "total_user_count": listens // 10,
    }


def test_lb_popularity_order_and_filters():
    rows = [
        _top("Pavarotti & Friends Together For The Children Of Bosnia", 90000),
        _top("Ambient 1: Music for Airports", 50000, "1978-03"),
        _top("The Very Best of Brian Eno", 45000),
        _top("Another Green World", 40000, "1975-09"),
        _top("Another Green World (2004 Remaster)", 30000, "2004"),
        _top("Live at the Fillmore", 20000),
        _top("By This River", 19000, rg_type="Single"),
        _top("Film Soundtracks", 18000),
        _top("Discreet Music", 10000, "1975-11"),
    ]
    out = albums_from_top_release_groups(rows)
    assert [a.label() for a in out] == [
        "Ambient 1: Music for Airports (1978)",
        "Another Green World (1975)",
        "Discreet Music (1975)",
    ]
    assert out[0].listens == 50000
    assert out[0].cover_url.endswith("/rg-Ambient 1: Music for Airports/front-500")


def test_lb_limit_and_bad_payloads():
    rows = [_top(f"Album {i}", i * 100) for i in range(10)]
    assert [a.title for a in albums_from_top_release_groups(rows, limit=2)] == ["Album 9", "Album 8"]
    assert albums_from_top_release_groups({"code": 401, "error": "auth"}) == []
    assert albums_from_top_release_groups([None, {}, {"release_group": {}}]) == []


# -- helpers ------------------------------------------------------------


def test_base_title_and_album_label():
    assert base_title("Loveless (Remastered 2021)") == ("Loveless", True)
    assert base_title("Here Come The Warm Jets [Expanded Edition]") == ("Here Come The Warm Jets", True)
    assert base_title("Some Album - 25th Anniversary Edition") == ("Some Album", True)
    assert base_title("Live Through This") == ("Live Through This", False)
    assert Album("T", "").label() == "T"
    assert Album("T", "1999").label() == "T (1999)"
    assert Album("T", "1999").cover_url is None


def test_token_path_falls_back_to_musicbrainz_on_browser_check():
    """With a token, a non-JSON (browser-check) reply must fall back, not fail."""
    import asyncio
    from src.discovery.listenbrainz import ListenBrainzClient

    async def run():
        c = ListenBrainzClient(token="t")

        async def boom(mbid):
            raise RuntimeError("non-JSON reply (browser check)")

        async def mb(mbid):
            from src.discovery.albums import Album
            return [Album(title="Kid A", year=2000, release_group_mbid="rg", listens=None)]

        c._albums_from_listenbrainz = boom
        c._albums_from_musicbrainz = mb
        out = await c.top_albums("m")
        await c.close()
        return out

    assert [a.title for a in asyncio.run(run())] == ["Kid A"]


def test_ranked_albums_skip_records_credited_to_someone_else():
    from src.discovery.albums import albums_from_top_release_groups
    def row(title, first, n):
        return {"release_group": {"name": title, "type": "Album", "date": "2015"},
                "release_group_mbid": title, "total_listen_count": n,
                "artist": {"artists": [{"artist_mbid": first}]}}
    rows = [row("Someone Else's Album", "other", 900), row("Own Album", "me", 100)]
    assert [a.title for a in albums_from_top_release_groups(rows, artist_mbid="me")] == ["Own Album"]
