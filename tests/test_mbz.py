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


# ---------------------------------------------------------------- artists and discographies (#108)

@pytest.fixture
def net2(net, monkeypatch):
    """`net` plus the artist / release-group browse routes (paged by offset) and Nirvana's Nevermind pressings."""
    routes = {"artist": "search-artist-nirvana.json", "release/rel-nm-us": "release-nevermind.json"}
    pages = {"0": "browse-rg-nirvana-p1.json", "4": "browse-rg-nirvana-p2.json", "8": "browse-rg-nirvana-p3.json"}
    base = mbz._http

    def http(url, accept="application/json", timeout=30):
        u = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qs(u.query)
        path = u.path.split("/ws/2/")[-1]
        net.calls.append(url)
        if path == "artist":
            name = "none.json" if "Nobody" in q["query"][0] else routes["artist"]
            return (FX / ("search-artist-none.json" if name == "none.json" else name)).read_bytes()
        if path == "release-group" and q.get("artist") == ["art-nirvana-us"]:
            return (FX / pages[q["offset"][0]]).read_bytes()
        if path == "release" and q.get("release-group") == ["rg-nevermind"]:
            return (FX / "browse-releases-nevermind.json").read_bytes()
        if path == "release" and q.get("release-group") == ["rg-promo"]:
            return (FX / "browse-releases-promo.json").read_bytes()
        if path == "release" and q.get("release-group") == ["rg-empty"]:
            return json.dumps({"release-count": 0, "releases": []}).encode()
        if path in routes:
            return (FX / routes[path]).read_bytes()
        net.calls.pop()
        return base(url, accept, timeout)
    monkeypatch.setattr(mbz, "_http", http)
    monkeypatch.setattr(mbz, "PAGE", 4)                 # the fixtures page by 4, like a small PAGE would
    return net


def test_search_artists_ranks_and_disambiguates(net2):
    r = mbz.search_artists("Nirvana", limit=5)
    assert [a["mbid"] for a in r] == ["art-nirvana-us", "art-nirvana-uk", "art-nirvana-cover"]       # by score, not the server's order
    us, uk = r[0], r[1]
    assert us["name"] == uk["name"] == "Nirvana"
    assert (us["disambiguation"], us["country"], us["begin"], us["end"], us["ended"], us["score"], us["type"]) == ("90s US grunge band", "US", "1987", "1994", True, 100, "Group")
    assert (uk["disambiguation"], uk["country"], uk["area"], uk["end"], uk["ended"]) == ("60s UK psychedelic band", "GB", "United Kingdom", "", False)
    assert us["sort_name"] == "Nirvana"
    q = urllib.parse.parse_qs(urllib.parse.urlparse(net2.calls[0]).query)
    assert q["query"][0].startswith('artist:"Nirvana"') and q["limit"] == ["5"]


def test_search_artists_empty(net2):
    assert mbz.search_artists("  ") == [] and net2.calls == []
    assert mbz.search_artists("Nobody At All") == []


def test_type_label():
    t = mbz.type_label
    assert (t("Album", []), t("Single", []), t("EP", []), t("Album", ["Live"]), t("Album", ["Compilation"]), t("Album", ["Soundtrack"])) == \
        ("album", "single", "ep", "live", "compilation", "soundtrack")
    assert (t("Album", ["Demo"]), t("Broadcast", []), t(None, []), t("Album", ["Compilation", "Live"])) == ("other", "other", "other", "compilation")


def test_discography_pages_sorts_and_normalizes(net2):
    d = mbz.discography("art-nirvana-us")
    assert len([c for c in net2.calls if "release-group" in c]) == 3                       # 9 groups, 4 per page
    assert [g["mbid"] for g in d] == ["rg-bleach", "rg-bcut", "rg-teen", "rg-nevermind", "rg-incesticide", "rg-hormoaning", "rg-hits", "rg-live", "rg-undated"]
    g = {x["mbid"]: x for x in d}
    assert (g["rg-nevermind"]["title"], g["rg-nevermind"]["year"], g["rg-nevermind"]["type"], g["rg-nevermind"]["primary_type"]) == ("Nevermind", "1991", "album", "Album")
    assert g["rg-live"]["type"] == "live" and g["rg-live"]["secondary_types"] == ["Live"] and g["rg-incesticide"]["type"] == "compilation"
    assert g["rg-hormoaning"]["year"] == "1992" and g["rg-teen"]["type"] == "single"
    assert g["rg-undated"]["year"] == "" and g["rg-undated"]["type"] == "other" and d[-1]["mbid"] == "rg-undated"      # undated last
    assert all(t in mbz.TYPES for t in (x["type"] for x in d))


def test_discography_rate_limited_and_cached(net2):
    mbz.discography("art-nirvana-us")
    assert all(s >= 0.99 for s in net2.sleeps) and len(net2.sleeps) == 2                  # 3 requests, 1 s apart
    n = len(net2.calls)
    mbz.discography("art-nirvana-us", types=["album"])
    assert len(net2.calls) == n                                                             # filtering is local: no new requests


def test_discography_filters_by_type(net2):
    assert [g["mbid"] for g in mbz.discography("art-nirvana-us", types=["album"])] == ["rg-bleach", "rg-nevermind"]
    assert [g["mbid"] for g in mbz.discography("art-nirvana-us", types={"EP", "single"})] == ["rg-bcut", "rg-teen", "rg-hormoaning"]
    with pytest.raises(mbz.MbzError):
        mbz.discography("art-nirvana-us", types=["albums"])


def test_group_releases_orders_official_earliest_first(net2):
    rels = mbz.group_releases("rg-nevermind")
    assert [r["mbid"] for r in rels] == ["rel-nm-us", "rel-nm-us-bonus", "rel-nm-jp", "rel-nm-year", "rel-nm-30th", "rel-nm-bootleg"]
    assert [r["default"] for r in rels] == [True] + [False] * 5
    assert (rels[0]["tracks"], rels[0]["country"], rels[0]["status"], rels[0]["format"], rels[0]["year"]) == (12, "US", "Official", "CD", "1991")


def test_group_releases_without_official_falls_back_to_earliest(net2):
    assert [r["mbid"] for r in mbz.group_releases("rg-promo")] == ["rel-pr-a", "rel-pr-b"]


def test_default_release_and_override(net2):
    rel = mbz.default_release("rg-nevermind")
    assert rel["mbid"] == "rel-nm-us" and rel["track_total"] == 4 and rel["tracks"][1]["title"] == "In Bloom" and rel["artist"] == "Nirvana"
    assert "release/rel-nm-us" in net2.calls[-1]
    n = len(net2.calls)
    assert mbz.default_release("rg-nevermind", release="rel-okc")["title"] == "OK Computer"       # override: just the lookup
    assert len(net2.calls) == n + 1
    assert mbz.default_release("rg-empty") is None


def test_requests_carry_no_personal_details(net2):
    mbz.search_artists("Nirvana")
    mbz.discography("art-nirvana-us")
    assert "@" not in mbz.USER_AGENT and not any("@" in c for c in net2.calls)
