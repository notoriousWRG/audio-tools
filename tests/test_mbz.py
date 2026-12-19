"""rune-sync MusicBrainz module (#101): search, release lookup, cover art, ranking, rate limit, cache. Fixtures only; no network."""
import json
import sys
import urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import mbz  # noqa: E402

FX = Path(__file__).resolve().parent / "fixtures" / "mbz"


def fx(name):
    return json.loads((FX / name).read_text())


@pytest.fixture
def net(tmp_path, monkeypatch):
    """Serve fixtures for MusicBrainz URLs; record every request; fake clock so the rate limiter is observable."""
    calls, sleeps = [], []
    clock = [100.0]
    monkeypatch.setattr(mbz, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(mbz, "_now", lambda: clock[0])
    monkeypatch.setattr(mbz, "_sleep", lambda s: (sleeps.append(s), clock.__setitem__(0, clock[0] + s)))
    monkeypatch.setattr(mbz, "_last", [0.0])
    routes = {"recording": "search-recording-karma-police.json", "release/rel-okc": "release-okc.json",
              "release/rel-single": "release-single.json", "release/rel-best": "release-best.json", "release": "search-release-okc.json"}

    def http(url, accept="application/json", timeout=30):
        calls.append(url)
        if url.startswith(mbz.CAA):
            return b"JPEGDATA" if "/release/rel-okc/" in url or "/release-group/rg-single/" in url else None
        path = urllib.parse.urlparse(url).path.split("/ws/2/")[1]
        return (FX / routes[path]).read_bytes() if path in routes else None
    monkeypatch.setattr(mbz, "_http", http)
    http.calls, http.sleeps = calls, sleeps
    return http


def test_user_agent_is_generic():
    assert "@" not in mbz.USER_AGENT and mbz.USER_AGENT.startswith("rune-sync/")


def test_search_recordings(net):
    r = mbz.search_recordings("Radiohead", "Karma Police")
    assert r[0]["mbid"] == "rec-karma-police" and r[0]["artist"] == "Radiohead" and len(r[0]["releases"]) == 5
    q = urllib.parse.parse_qs(urllib.parse.urlparse(net.calls[0]).query)["query"][0]
    assert q == 'recording:"Karma Police" AND artist:"Radiohead"'


def test_lookup_release(net):
    rel = mbz.lookup_release("rel-okc")
    assert (rel["title"], rel["artist"], rel["year"], rel["disc_total"], rel["track_total"]) == ("OK Computer", "Radiohead", "1997", 1, 12)
    t = rel["tracks"][5]
    assert (t["disc"], t["number"], t["title"], t["recording_mbid"]) == (1, 6, "Karma Police", "rec-karma-police") and t["length_ms"]
    assert rel["artist_mbids"] == ["a74b1b7f-71a5-4011-9441-d0b5e4122711"]
    assert mbz.lookup_release("nope") is None


def test_multi_disc(net):
    rel = mbz.lookup_release("rel-best")
    assert rel["disc_total"] == 2 and [(t["disc"], t["number"]) for t in rel["tracks"]] == [(1, 1), (1, 2), (2, 1)]


def test_cover_release_then_group_fallback(net):
    okc, single = mbz.lookup_release("rel-okc"), mbz.lookup_release("rel-single")
    assert okc["cover"].endswith("/release/rel-okc/front") and okc["cover_kind"] == "release"
    assert single["cover"].endswith("/release-group/rg-kp/front") and single["cover_kind"] == "release-group"
    assert mbz.fetch_cover(okc) == (b"JPEGDATA", f"{mbz.CAA}/release/rel-okc/front")
    best = mbz.lookup_release("rel-best")
    assert mbz.fetch_cover(best) == (None, None)
    n = len(net.calls)
    assert mbz.fetch_cover(best) == (None, None) and len(net.calls) == n        # miss remembered


def test_resolve_default_is_csv_album(net):
    c = mbz.resolve("Radiohead", "Karma Police", "OK Computer")
    assert c[0]["title"] == "OK Computer" and c[0]["default"] and c[0]["album_match"]
    assert c[0]["track"]["number"] == 6 and c[0]["track_total"] == 12 and c[0]["cover"]
    assert [x["default"] for x in c] == [True] + [False] * (len(c) - 1)
    titles = [x["title"] for x in c]
    assert "Karma Police" in titles and "The Best of Radiohead" in titles          # alternatives offered
    assert len([t for t in titles if t == "OK Computer"]) == 1                    # pressings of one release group deduped
    assert "Karma Police (live)" not in titles or titles.index("Karma Police (live)") > 1


def test_resolve_other_album_named_ranks_it_first(net):
    c = mbz.resolve("Radiohead", "Karma Police", "The Best of Radiohead")
    assert c[0]["title"] == "The Best of Radiohead" and c[0]["album_match"]


def test_resolve_no_album_prefers_album_over_single_and_compilation(net):
    c = mbz.resolve("Radiohead", "Karma Police")
    assert c[0]["title"] == "OK Computer" and not c[0]["album_match"]
    assert [x["title"] for x in c].index("Karma Police") < [x["title"] for x in c].index("The Best of Radiohead")


def test_resolve_multi_artist_cell_and_decorated_album(net):
    c = mbz.resolve("Radiohead, Someone", "Karma Police", "OK Computer (Remastered 2009)")
    assert c[0]["title"] == "OK Computer" and c[0]["album_match"]


def test_resolve_no_match(net, monkeypatch):
    monkeypatch.setattr(mbz, "search_recordings", lambda *a, **k: [])
    assert mbz.resolve("Nobody", "Nothing", "Void") == []


def test_cover_version_not_taken(net):
    c = mbz.resolve("Radiohead", "Karma Police", "Covers")
    assert all(x["title"] != "Covers" for x in c)


def test_rate_limit_and_cache(net):
    mbz.search_recordings("Radiohead", "Karma Police")
    mbz.lookup_release("rel-okc")
    assert len(net.calls) == 2 and net.sleeps and abs(sum(net.sleeps) - 1.0) < 1e-6      # second request waited out the interval
    mbz.lookup_release("rel-okc")
    mbz.search_recordings("Radiohead", "Karma Police")
    assert len(net.calls) == 2                                                              # both served from cache


def test_norm():
    assert mbz.norm("Sigur Rós – Ágatis byrjun (Deluxe Edition)") == "sigur ros agatis byrjun"
    assert mbz.norm("The Bends - Remastered 2009") == "bends"
    assert mbz.norm("Simon & Garfunkel") == "simon and garfunkel"


def test_busy_server_is_retried_patiently(net, monkeypatch):
    good = net
    state = {"n": 0}

    def flaky(url, accept="application/json", timeout=30):
        state["n"] += 1
        if state["n"] <= 4:
            raise mbz.MbzError("HTTP 503")
        return good(url, accept, timeout)
    monkeypatch.setattr(mbz, "_http", flaky)
    assert mbz.search_recordings("Radiohead", "Karma Police")
    assert state["n"] == 5                                   # four 503s, then success on the fifth try
    state["n"] = -100
    monkeypatch.setattr(mbz, "_http", lambda *a, **k: (_ for _ in ()).throw(mbz.MbzError("HTTP 503")))
    with pytest.raises(mbz.MbzError):
        mbz.search_recordings("Other", "Song")               # still gives up after the last attempt
