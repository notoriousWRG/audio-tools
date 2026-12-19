"""rune-sync web UI glue for YouTube import (#105): ytweb.Web and the /api/yt|find endpoints. yt-dlp and MusicBrainz are stubbed; no network."""
import json, shutil, subprocess, sys, threading, time, urllib.parse, urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import importer, mbz, tagwrite, ytfetch, ytweb  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg to make test audio")
FX = Path(__file__).resolve().parent / "fixtures" / "mbz"
URL = "https://www.youtube.com/watch?v=abc123"
PL = "https://www.youtube.com/playlist?list=PLokc"
LEN = {i: 199 + i for i in range(1, 13)}
BASE = {}


@pytest.fixture
def net(tmp_path, monkeypatch):
    monkeypatch.setattr(mbz, "CACHE_DIR", tmp_path / "mbzcache")
    monkeypatch.setattr(mbz, "_sleep", lambda s: None)
    monkeypatch.setattr(mbz, "PAGE", 4)
    routes = {"recording": "search-recording-karma-police.json", "release/rel-okc": "release-okc.json", "release/rel-single": "release-single.json",
              "release/rel-best": "release-best.json", "release/rel-nm-us": "release-nevermind.json", "artist": "search-artist-nirvana.json"}
    pages = {"0": "browse-rg-nirvana-p1.json", "4": "browse-rg-nirvana-p2.json", "8": "browse-rg-nirvana-p3.json"}

    def http(url, accept="application/json", timeout=30):
        if url.startswith(mbz.CAA):
            return b"\xff\xd8JPEGDATA" if "/release/rel-okc/" in url else None
        u = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qs(u.query)
        path = u.path.split("/ws/2/")[1]
        if path == "release-group" and q.get("artist") == ["art-nirvana-us"]:
            return (FX / pages[q["offset"][0]]).read_bytes()
        if path == "release" and q.get("release-group") == ["rg-nevermind"]:
            return (FX / "browse-releases-nevermind.json").read_bytes()
        if path == "release":
            return (FX / "search-release-okc.json").read_bytes()
        return (FX / routes[path]).read_bytes() if path in routes else None
    monkeypatch.setattr(mbz, "_http", http)


def audio(tmp_path):
    if "m4a" not in BASE:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3", "-c:a", "aac", str(tmp_path / "base.m4a")], check=True)
        BASE["m4a"] = (tmp_path / "base.m4a").read_bytes()
    return BASE["m4a"]


def fetcher(tmp_path, durs=None, fail=(), gate=None):
    """One tiny m4a per video id; `durs` {id: seconds}; ids in `fail` raise like a removed video; `gate` (Event) holds every download."""
    got = []

    def fetch(url, root=None):
        vid = url.rsplit("=", 1)[1]
        got.append(vid)
        if gate:
            gate.wait(10)
        if vid in fail:
            raise ytfetch.FetchError("removed", "Video unavailable")
        d = tmp_path / "staging" / vid
        d.mkdir(parents=True, exist_ok=True)
        p = d / (vid + ".m4a")
        p.write_bytes(audio(tmp_path))
        dur = (durs or {}).get(vid, 206 if vid == "abc123" else LEN.get(int(vid[1:]) if vid[1:].isdigit() else 0))
        return [ytfetch.Staged(str(p), {"id": vid, "title": "VIDEO TITLE (Official Video)", "uploader": "Radiohead", "duration": dur, "webpage_url": url})]
    fetch.got = got
    return fetch


def vid(n, dur=None):
    return {"id": f"v{n:02d}", "url": f"https://www.youtube.com/watch?v=v{n:02d}", "title": f"VIDEO {n} (Official Audio) HD", "index": n,
            "duration": LEN[n] if dur is None else dur, "uploader": "Radiohead"}


def lister(entries):
    return lambda url: {"title": "playlist", "entries": [dict(e) for e in entries]}


@pytest.fixture
def mk(tmp_path, net):
    changes = []

    def make(**kw):
        kw.setdefault("fetcher", fetcher(tmp_path))
        kw.setdefault("lister", lister([vid(n) for n in range(1, 13)]))
        w = ytweb.Web(tmp_path / "lib", {}, {}, on_change=lambda: changes.append(1), journal=tmp_path / "ij.jsonl", tag_journal=tmp_path / "tj.jsonl",
                      staging=tmp_path / "staging", **kw)
        w.changes = changes
        return w
    return make


def wait(w, *states, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        s = w.status()
        if s["state"] in states:
            return s
        time.sleep(0.02)
    raise AssertionError(f"still {w.status()['state']} / {w.status().get('phase')}, wanted {states}")


# ---------- song ----------
def test_resolve_song_lists_releases_with_the_csv_album_first(mk):
    r = mk().resolve_song("Radiohead", "Karma Police", "OK Computer")
    assert r["release"] == r["candidates"][0]["mbid"] == "rel-okc" and r["candidates"][0]["album_match"]
    assert {c["mbid"] for c in r["candidates"]} >= {"rel-okc", "rel-best"}
    with pytest.raises(ytweb.YtImportError):
        mk().resolve_song("", "x")


def test_clean_song_goes_straight_in_and_undo_takes_it_out(mk, tmp_path):
    w = mk()
    assert w.status() == {"state": "idle"}
    w.start_song(URL, "Radiohead", "Karma Police", "OK Computer")
    s = wait(w, "done")
    rel = "Radiohead/OK Computer/06 Karma Police.m4a"
    assert s["plan"]["dest"] == rel and s["result"]["done"] == 1 and s["batches"] == [s["result"]["batch"]]
    assert (tmp_path / "lib" / rel).is_file() and w.changes == [1]
    assert tagwrite.read_extra(tmp_path / "lib" / rel, "SOURCE") == ["youtube"]
    assert "VIDEO TITLE" not in json.dumps(tagwrite.read_tags(tmp_path / "lib" / rel))
    s = w.undo()
    assert s["state"] == "undone" and not (tmp_path / "lib" / rel).exists() and w.changes == [1, 1]


def test_song_review_then_change_release_and_confirm(mk, tmp_path):
    w = mk(fetcher=fetcher(tmp_path, durs={"abc123": 540}))
    w.start_song(URL, "Radiohead", "Karma Police", "OK Computer")
    s = wait(w, "review")
    assert s["plan"]["confidence"] == "review" and "duration mismatch" in s["plan"]["reasons"][0] and not (tmp_path / "lib").exists()
    assert s["plan"]["video"]["duration"] == 540 and s["plan"]["editable"]
    f = w._fetch.__self__.fetch_fn
    s = w.replan(release="rel-best", edits={"year": "1999"})
    s = wait(w, "review")
    assert s["plan"]["release"] == "rel-best" and s["plan"]["tags"]["year"] == "1999" and s["plan"]["dest"].startswith("Radiohead/The Best of Radiohead/")
    assert f.got == ["abc123"]                                   # re-planned from the staged file: not downloaded again
    w.confirm()
    s = wait(w, "done")
    assert (tmp_path / "lib" / s["plan"]["dest"]).is_file()


def test_song_download_failure_is_shown_and_retry_runs_again(mk, tmp_path):
    f = fetcher(tmp_path, fail={"abc123"})
    w = mk(fetcher=f)
    w.start_song(URL, "Radiohead", "Karma Police", "OK Computer")
    s = wait(w, "failed")
    assert "Video unavailable" in s["error"]
    f2 = fetcher(tmp_path)
    w.fetch_fn = f2
    w.retry()
    assert wait(w, "done")["result"]["done"] == 1


def test_one_task_at_a_time_and_cancel(mk, tmp_path):
    gate = threading.Event()
    w = mk(fetcher=fetcher(tmp_path, gate=gate))
    w.start_song(URL, "Radiohead", "Karma Police", "OK Computer")
    with pytest.raises(RuntimeError):
        w.start_song(URL, "Radiohead", "Karma Police")
    w.cancel()
    gate.set()
    wait(w, "cancelled", "done")
    assert w.dismiss() == {"state": "idle"}


# ---------- album ----------
def test_clean_album_goes_straight_in(mk, tmp_path):
    w = mk()
    w.start_album([PL], "Radiohead", "OK Computer")
    s = wait(w, "done")
    assert s["result"]["done"] == 12 and not s["plan"]["failed"] and s["plan"]["confidence"] == "high"
    assert (tmp_path / "lib/Radiohead/OK Computer/06 Karma Police.m4a").is_file() and w.changes == [1]
    assert w.undo()["state"] == "undone" and not list((tmp_path / "lib").rglob("*.m4a"))


def test_album_review_correct_mapping_without_downloading_then_confirm(mk, tmp_path):
    f = fetcher(tmp_path)
    ents = [{"id": "intro", "url": "https://www.youtube.com/watch?v=v00", "title": "intro", "index": 0, "duration": 30, "uploader": "Radiohead"}] + [vid(n) for n in range(1, 13)]
    w = mk(fetcher=f, lister=lister(ents))
    w.start_album([PL], "Radiohead", "OK Computer")
    s = wait(w, "review")
    assert f.got == [] and any("extra video" in r for r in s["plan"]["reasons"]) and len(s["plan"]["videos"]) == 13
    assert s["plan"]["tracks"][0]["video"]["id"] == "v01"
    w.replan(mapping={"1": "skip"})
    s = wait(w, "review")
    assert f.got == [] and s["plan"]["confidence"] == "high" and s["plan"]["extras"][0]["left_out"]       # re-planned: still nothing downloaded
    w.confirm()
    s = wait(w, "done")
    assert s["result"]["done"] == 12 and len(f.got) == 12


def test_album_failed_track_is_listed_and_retry_gets_only_that_one(mk, tmp_path):
    f = fetcher(tmp_path, fail={"v03"})
    w = mk(fetcher=f)
    w.start_album([PL], "Radiohead", "OK Computer")
    s = wait(w, "done")
    assert s["result"]["done"] == 11 and [x["title"] for x in s["plan"]["failed"]] == ["Subterranean Homesick Alien"] and s["plan"]["failed"][0]["kind"] == "removed"
    n = len(f.got)
    w.fetch_fn = f2 = fetcher(tmp_path)
    w.retry()
    s = wait(w, "done")
    assert s["plan"]["failed"] == [] and f2.got == ["v03"] and len(s["batches"]) == 2 and n == 12
    assert (tmp_path / "lib/Radiohead/OK Computer/03 Subterranean Homesick Alien.m4a").is_file()
    w.undo()
    assert not list((tmp_path / "lib").rglob("*.m4a"))               # one undo takes out both batches


def test_album_without_release_cannot_be_confirmed(mk):
    w = mk()
    w.start_album([PL], "Nobody", "Nothing At All")
    s = wait(w, "review")
    assert not s["plan"]["matched"] and s["plan"]["reasons"]
    with pytest.raises(ytweb.YtImportError):
        w.confirm()


def test_resolve_album_candidates(mk):
    r = mk().resolve_album("Radiohead", "OK Computer")
    assert r["release"] == "rel-okc" and len(r["tracks"]) == 12 and r["candidates"][0]["tracks"] == 12


# ---------- find music: artist -> albums -> tracks with ownership ----------
def lib_index():
    def info(t, src=""):
        return {"dur": 200, "codec": "aac", "tags": {"title": t, "artist": "Nirvana", "albumartist": "Nirvana", "album": "Nevermind", "source": src}}
    return {"Nirvana/Nevermind/01 In Bloom.m4a": info("In Bloom", "youtube"), "Nirvana/Nevermind/02 Breed.flac": info("Breed")}


def test_find_artist_discography_and_release_tracks_with_ownership(mk):
    w = mk()
    w.index = lib_index()
    a = w.artists("Nirvana")["artists"]
    assert a and a[0]["mbid"] == "art-nirvana-us"
    d = w.discography("art-nirvana-us", "Nirvana", ["album"])["albums"]
    nm = next(x for x in d if x["title"] == "Nevermind")
    assert nm["ownership"]["status"] in ("owned", "partial") and all(x["type"] == "album" for x in d)
    r = w.release_tracks(nm["mbid"])
    assert r["pressings"][0]["default"] and r["release"]["tracks"]
    st = {t["title"]: t["status"] for t in r["release"]["tracks"]}
    assert st["In Bloom"] == "youtube" and st["Breed"] == "owned" and st["Come as You Are"] == "none"
    assert r["release"]["ownership"]["status"] == "partial"


# ---------- the HTTP endpoints ----------
@pytest.fixture
def server(mk, monkeypatch):
    import runesync as rs
    monkeypatch.setattr(rs, "web", mk())
    monkeypatch.setattr(ytfetch, "check_deps", lambda today=None: {"ok": True, "problems": [], "hint": ""})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), rs.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(path, body=None):
        req = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, {"Content-Type": "application/json"})
        try:
            r = urllib.request.urlopen(req)
            return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)
    yield rs, call
    srv.shutdown()


def test_http_song_import_end_to_end(server, tmp_path):
    rs, call = server
    assert call("/api/yt/task") == (200, {"state": "idle"})
    code, r = call("/api/yt/resolve", {"artist": "Radiohead", "title": "Karma Police", "album": "OK Computer"})
    assert code == 200 and r["release"] == "rel-okc"
    assert call("/api/yt/import/song", {"url": "nope", "artist": "Radiohead", "title": "Karma Police"})[0] == 400
    code, s = call("/api/yt/import/song", {"url": URL, "artist": "Radiohead", "title": "Karma Police", "album": "OK Computer", "release": r["release"]})
    assert code == 200
    wait(rs.web, "done")
    code, s = call("/api/yt/task")
    assert s["state"] == "done" and s["result"]["done"] == 1
    code, s = call("/api/yt/import/undo", {})
    assert code == 200 and s["state"] == "undone"
    assert call("/api/yt/import/retry", {})[0] == 409                     # nothing to retry after an undo
    assert call("/api/yt/import/dismiss", {})[1] == {"state": "idle"}
    assert call("/api/yt/import/bogus", {})[0] == 404


def test_http_album_review_replan_confirm_and_busy(server, tmp_path):
    rs, call = server
    rs.web.lister = lister([vid(n) for n in range(1, 12)])                   # one video short: a review
    assert call("/api/yt/import/album", {"urls": [PL], "artist": "Radiohead", "album": "OK Computer"})[0] == 200
    s = wait(rs.web, "review")
    assert any("no video" in r for r in s["plan"]["reasons"])
    code, s = call("/api/yt/import/replan", {"mapping": {"1": "2"}})
    assert code == 200
    wait(rs.web, "review")
    assert call("/api/yt/import/confirm", {})[0] == 200
    s = wait(rs.web, "done")
    assert s["result"]["done"] == 11 and call("/api/yt/import/confirm", {})[0] == 409


def test_http_find_endpoints(server):
    rs, call = server
    rs.web.index = lib_index()
    code, a = call("/api/find/artists?q=Nirvana")
    assert code == 200 and a["artists"][0]["mbid"] == "art-nirvana-us"
    code, d = call("/api/find/discography?mbid=art-nirvana-us&name=Nirvana&types=album")
    assert code == 200 and d["albums"] and "ownership" in d["albums"][0]
    nm = next(x for x in d["albums"] if x["title"] == "Nevermind")
    code, r = call("/api/find/release?rg=" + nm["mbid"])
    assert code == 200 and r["release"]["ownership"]["total"] == len(r["release"]["tracks"])
    assert call("/api/find/discography?mbid=x&name=y&types=bogus")[0] == 502


def test_http_refuses_import_when_deps_are_missing(server, monkeypatch):
    rs, call = server
    monkeypatch.setattr(ytfetch, "check_deps", lambda today=None: {"ok": False, "problems": ["no JavaScript runtime (deno) found"], "hint": "Install deno"})
    code, body = call("/api/yt/import/song", {"url": URL, "artist": "Radiohead", "title": "Karma Police"})
    assert code == 400 and "deno" in body["error"] and body["hint"] == "Install deno"
