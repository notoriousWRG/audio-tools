"""rune-sync auto import of a playlist (#112): the checklist, the high-confidence gate, needs-you / failed / retry / cancel / resume / undo, the CLI.
yt-dlp, YouTube search and MusicBrainz are stubbed (fixtures only, no network); imports go into a scratch library."""
import json, shutil, sys, threading, time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import wanted, ytauto, ytfetch, ytweb  # noqa: E402
from test_ytweb import URL, PL, fetcher, mk, net, wait  # noqa: E402,F401  (fixtures + helpers of the web-glue tests)

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg to make test audio")
OK = {"ok": True, "problems": [], "hint": ""}


# ---------- the checklist ----------
def song(title, status="missing", pls=("Mix",), pos=1, uri=None):
    return {"id": "t:" + title, "uri": uri if uri is not None else "spotify:" + title, "title": title, "status": status, "rel": None, "dur": 200,
            "playlists": list(pls), "placement": {p: pos for p in pls}, "manual": []}


def album(artist, name, songs, owned=0, va=False):
    return {"id": f"al:{artist}|{name}", "artist": artist, "album": name, "year": "1997", "songs": songs, "owned_album": owned}


def report(*groups):
    return {"artists": [{"artist": a[0]["artist"], "va": va, "albums": a} for a, va in groups], "playlist_list": [{"name": "Mix", "songs": 9}]}


def test_two_songs_of_one_release_become_one_album_item_the_rest_are_songs():
    rep = report(([album("Radiohead", "OK Computer", [song("Karma Police", pos=5), song("Paranoid Android", pos=2), song("Other", pls=("Else",))], owned=3),
                   album("Radiohead", "Kid A", [song("Idioteque", pos=9)])], False),
                 ([album("Various Artists", "Hits", [song("Hit", pos=1)])], True),
                 ([album("Beck", "Odelay", [song("Devils Haircut", status="youtube"), song("Where It's At", pos=3)])], False))
    p = ytauto.plan_items(rep, "Mix")
    assert [(i["kind"], i.get("title") or i["album"]) for i in p["items"]] == [("album", "OK Computer"), ("song", "Where It's At"), ("song", "Idioteque")]
    ok = p["items"][0]
    assert ok["tracks"] == ["Karma Police", "Paranoid Android"] and ok["owned_on_album"] == 3 and ok["pos"] == 2 and ok["checked"]
    assert p["left_out"] == {"youtube": 1, "compilation": 1}                    # a YouTube copy is not re-imported; compilations are picked by hand
    assert "ALBUM  Radiohead — OK Computer" in ytauto.format_plan(p) and "[x]" in ytauto.format_plan(p)
    assert ytauto.plan_items(rep, "Nothing")["items"] == []


def test_cli_dry_run_prints_the_checklist_and_never_builds_an_importer(monkeypatch, capsys):
    rep = report(([album("Radiohead", "OK Computer", [song("Karma Police"), song("Airbag")])], False))
    monkeypatch.setattr(wanted, "report", lambda *a, **k: rep)
    monkeypatch.setattr(ytweb, "Web", lambda *a, **k: pytest.fail("a dry run must not set up an import"))
    args = type("A", (), {"yt_auto": "mix", "dry_run": True, "yes": True})
    assert ytauto.cli({}, {}, "/nonexistent", args) == 0
    out = capsys.readouterr().out
    assert "1 item(s)" in out and "OK Computer" in out and "dry run" in out
    assert ytauto.cli({}, {}, "/nonexistent", type("A", (), {"yt_auto": "nope", "dry_run": True, "yes": True})) == 1


# ---------- the run ----------
SONG = {"kind": "song", "id": "s:1", "artist": "Radiohead", "title": "Karma Police", "album": "OK Computer", "year": "1997", "pos": 1, "checked": True}
ALB = {"kind": "album", "id": "al:r|okc", "artist": "Radiohead", "album": "OK Computer", "year": "1997", "pos": 2, "checked": True, "tracks": ["a", "b"], "owned_on_album": 0}


def cand(conf, url=URL, kind="video", **kw):
    return {"kind": kind, "url": url, "id": url[-6:], "title": "t", "uploader": "Radiohead - Topic", "duration": 206, "score": 90, "confidence": conf,
            "reasons": [f"{conf} reasons"], "importable": True, **kw}


def finder(*cands, calls=None):
    def find(target, n=4):
        if calls is not None:
            calls.append(target)
        return {"kind": target["kind"], "candidates": list(cands), "fallback": None if cands and cands[0]["confidence"] != "low" else {"reason": "the best match is only a guess"}, "queries": [], "errors": []}
    return find


@pytest.fixture
def mkauto(mk, tmp_path):
    def make(path=None, **kw):
        kw.setdefault("finder", finder(cand("high")))
        kw.setdefault("lengther", lambda a, t: 206.0)
        a = ytauto.Auto(kw.pop("web", None) or mk(), tmp_path / "auto.json" if path is None else path, pause=0, deps=lambda: OK, **kw)
        return a
    return make


def finish(a, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if not a.active():
            return a.status()
        time.sleep(0.02)
    raise AssertionError("auto run did not finish: " + json.dumps(a.status())[:400])


def test_high_confidence_song_is_imported_and_the_whole_run_can_be_undone(mkauto, tmp_path):
    a = mkauto()
    a.start("Mix", [SONG])
    s = finish(a)
    it = s["items"][0]
    assert s["state"] == "done" and it["state"] == "imported" and it["imported"] == 1 and s["counts"]["imported"] == 1
    f = tmp_path / "lib/Radiohead/OK Computer/06 Karma Police.m4a"
    assert f.is_file() and a.web.status() == {"state": "idle"}                  # the task is cleared for the next item / the import panel
    s = a.undo()
    assert not f.exists() and s["items"][0]["state"] == "undone" and "removed 1 file" in s["message"] and a.web.changes == [1, 1]


@pytest.mark.parametrize("conf", ["medium", "low"])
def test_a_link_below_high_is_never_downloaded_it_is_reported_with_its_links(mkauto, tmp_path, conf):
    f = fetcher(tmp_path)
    a = mkauto(web=None, finder=finder(cand(conf), cand("low", url=URL + "9")))
    a.web.fetch_fn = f
    a.start("Mix", [SONG])
    s = finish(a)
    it = s["items"][0]
    assert it["state"] == "needs_you" and f.got == [] and not (tmp_path / "lib").exists()
    assert conf in it["reason"] and [l["url"] for l in it["links"]] == [URL, URL + "9"] and it["reasons"]


def test_no_candidate_at_all_is_needs_you_with_the_fallback_reason(mkauto):
    a = mkauto(finder=finder())
    a.start("Mix", [SONG])
    it = finish(a)["items"][0]
    assert it["state"] == "needs_you" and it["links"] == [] and it["reason"]


def test_unknown_musicbrainz_length_means_the_real_ranker_cannot_say_high(mkauto, monkeypatch):
    import ytsearch                                                              # the real ranker: no length -> at most medium -> never auto
    vid = {"id": "abc123", "url": URL, "title": "Karma Police", "uploader": "Radiohead - Topic", "duration": 261}
    res = ytsearch.find_links(ytsearch.recording("Radiohead", "Karma Police", None, ""), video_search=lambda q, n=8: [vid], playlist_search=lambda q, n=6: [])
    assert res["candidates"][0]["confidence"] != "high"


def test_high_link_but_download_does_not_fit_is_not_filed_and_staging_is_cleaned(mkauto, tmp_path):
    a = mkauto(web=None)
    a.web.fetch_fn = fetcher(tmp_path, durs={"abc123": 540})                    # the "official audio" is really a 9 minute live cut
    a.start("Mix", [SONG])
    it = finish(a)["items"][0]
    assert it["state"] == "needs_you" and "not filed" in it["reason"] and "duration mismatch" in it["reasons"][0] and it["links"][0]["url"] == URL
    assert not (tmp_path / "lib").exists() and not list((tmp_path / "staging").rglob("*.m4a"))


def test_album_item_runs_the_album_import_with_a_high_playlist(mkauto, tmp_path):
    a = mkauto(finder=finder(cand("high", url=PL, kind="playlist")))
    a.start("Mix", [ALB])
    it = finish(a)["items"][0]
    assert it["state"] == "imported" and it["imported"] == 12 and it["release"] == "rel-okc" and len(list((tmp_path / "lib").rglob("*.m4a"))) == 12
    a.undo()
    assert not list((tmp_path / "lib").rglob("*.m4a"))


@pytest.mark.parametrize("c", [cand("high", kind="album-video", importable=False), cand("medium", url=PL, kind="playlist")])
def test_album_needs_an_importable_high_playlist(mkauto, c):
    a = mkauto(finder=finder(c))
    a.start("Mix", [ALB])
    assert finish(a)["items"][0]["state"] == "needs_you"


def test_album_without_a_musicbrainz_release_is_needs_you(mkauto):
    a = mkauto(releaser=lambda artist, album: (None, []))
    a.start("Mix", [ALB])
    assert "no release" in finish(a)["items"][0]["reason"]


def test_failed_item_is_retried_alone_needs_you_stays(mkauto, tmp_path):
    f = fetcher(tmp_path, fail={"abc123"})
    a = mkauto(web=None)
    a.web.fetch_fn = f
    low = {**SONG, "id": "s:2", "title": "Airbag"}
    seq = iter([cand("high"), cand("medium")])
    a.finder = lambda target, n=4: finder(next(seq))(target, n)
    a.start("Mix", [SONG, low])
    s = finish(a)
    assert [i["state"] for i in s["items"]] == ["failed", "needs_you"] and s["items"][0]["error"] and s["state"] == "done"
    a.web.fetch_fn = fetcher(tmp_path)
    calls = []
    a.finder = finder(cand("high"), calls=calls)
    a.retry_failed()
    s = finish(a)
    assert [i["state"] for i in s["items"]] == ["imported", "needs_you"] and len(calls) == 1
    with pytest.raises(RuntimeError):
        a.retry_failed()                                                          # nothing failed any more


def test_cancel_stops_after_the_current_item_and_resume_does_the_rest(mkauto, tmp_path):
    gate, started = threading.Event(), threading.Event()
    inner = finder(cand("high"))

    def slow(target, n=4):
        started.set()
        gate.wait(10)
        return inner(target, n)
    a = mkauto(finder=slow)
    a.start("Mix", [SONG, {**SONG, "id": "s:2", "title": "Airbag"}])
    assert started.wait(5)
    assert "stopping" in a.cancel()["message"]
    gate.set()
    s = finish(a)
    assert s["state"] == "cancelled" and s["items"][0]["state"] in ("imported", "needs_you", "failed") and s["items"][1]["state"] == "pending"
    a.finder = finder(cand("low"))
    a.resume()
    s = finish(a)
    assert s["state"] == "done" and s["items"][1]["state"] == "needs_you"


def test_restart_shows_an_interrupted_run_and_resume_redoes_the_item_in_flight(mkauto, tmp_path):
    p = tmp_path / "auto.json"
    p.write_text(json.dumps({"id": "x", "playlist": "Mix", "state": "running", "message": "", "items": [
        {**SONG, "state": "imported", "batches": [], "imported": 1}, {**ALB, "state": "working", "phase": "downloading"}]}))
    a = mkauto(path=p, finder=finder(cand("low")))
    s = a.status()
    assert s["state"] == "interrupted" and [i["state"] for i in s["items"]] == ["imported", "pending"] and not a.active()
    a.resume()
    assert finish(a)["items"][1]["state"] == "needs_you"


def test_missing_tools_stop_the_run_before_anything_happens(mkauto):
    a = mkauto()
    a.deps_fn = lambda: {"ok": False, "problems": ["ffmpeg is not installed"], "hint": "Install ffmpeg"}
    with pytest.raises(ytauto.AutoError, match="ffmpeg is not installed"):
        a.start("Mix", [SONG])
    assert a.status() == {"state": "idle"}


def test_three_failures_in_a_row_stop_the_run_with_a_message(mkauto):
    def boom(target, n=4):
        raise RuntimeError("search exploded")
    a = mkauto(finder=boom)
    a.start("Mix", [{**SONG, "id": f"s:{n}"} for n in range(5)])
    s = finish(a)
    assert s["state"] == "stopped" and "in a row" in s["message"] and s["counts"]["failed"] == 3 and s["counts"]["pending"] == 2


def test_only_ticked_ids_run_and_a_second_run_cannot_start_on_top(mkauto):
    gate = threading.Event()
    inner = finder(cand("low"))
    a = mkauto(finder=lambda t, n=4: (gate.wait(10), inner(t, n))[1])
    a.start("Mix", [SONG, {**SONG, "id": "s:2"}], chosen=["s:2"])
    assert [i["id"] for i in a.status()["items"]] == ["s:2"]
    with pytest.raises(RuntimeError):
        a.start("Mix", [SONG])
    with pytest.raises(RuntimeError):
        a.undo()
    gate.set()
    finish(a)
    with pytest.raises(ytauto.AutoError):
        a.start("Mix", [SONG], chosen=[])                                          # nothing ticked
    assert a.dismiss() == {"state": "idle"} and not a.path.exists()


def test_the_politeness_pause_runs_between_search_and_download_and_between_items(mkauto, monkeypatch):
    a = mkauto()
    waits = []
    monkeypatch.setattr(a, "_wait", lambda s: waits.append(s) or True)
    monkeypatch.setattr(a, "_nap", lambda s: waits.append(s))
    a.pause = 3.5
    a.start("Mix", [SONG, {**SONG, "id": "s:2", "title": "Airbag"}])
    finish(a)
    assert waits == [3.5, 3.5, 3.5, 3.5]                                           # (search -> download, item end) x 2


# ---------- the HTTP endpoints ----------
@pytest.fixture
def server(mkauto, monkeypatch, tmp_path):
    import urllib.request, urllib.error
    from http.server import ThreadingHTTPServer
    import runesync as rs
    a = mkauto()
    monkeypatch.setattr(rs, "auto", a)
    monkeypatch.setattr(rs, "web", a.web)
    monkeypatch.setattr(rs, "tracker", type("T", (), {"dir": tmp_path / "spotify"})())
    rep = report(([album("Radiohead", "OK Computer", [song("Karma Police"), song("Airbag")]), album("Radiohead", "Kid A", [song("Idioteque")])], False))
    monkeypatch.setattr(wanted, "report", lambda *x, **k: rep)
    monkeypatch.setattr(ytfetch, "check_deps", lambda today=None: OK)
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
    yield a, call
    srv.shutdown()


def test_http_plan_is_read_only_and_start_takes_only_ids_from_the_page(server):
    a, call = server
    code, p = call("/api/yt/auto/plan", {"playlist": "Mix"})
    assert code == 200 and [i["kind"] for i in p["items"]] == ["album", "song"] and p["deps"]["ok"] and a.status() == {"state": "idle"}
    assert call("/api/yt/auto/plan", {"playlist": "Nope"})[0] == 404
    a.finder = finder(cand("low"))
    code, s = call("/api/yt/auto/start", {"playlist": "Mix", "ids": [p["items"][1]["id"], "al:made-up|item"]})
    assert code == 200 and [i["title"] for i in s["items"]] == ["Idioteque"]       # an id the checklist never showed adds nothing
    finish(a)
    code, s = call("/api/yt/auto/status")
    assert code == 200 and s["state"] == "done" and s["counts"]["needs_you"] == 1
    assert call("/api/yt/auto/retry", {})[0] == 409
    assert call("/api/yt/auto/dismiss", {})[1] == {"state": "idle"}


def test_http_manual_import_is_refused_while_an_auto_run_is_going(server):
    a, call = server
    gate = threading.Event()
    inner = finder(cand("low"))
    a.finder = lambda t, n=4: (gate.wait(10), inner(t, n))[1]
    assert call("/api/yt/auto/start", {"playlist": "Mix", "ids": [call("/api/yt/auto/plan", {"playlist": "Mix"})[1]["items"][1]["id"]]})[0] == 200
    code, r = call("/api/yt/import/song", {"url": URL, "artist": "Radiohead", "title": "Karma Police"})
    assert code == 409 and "auto import" in r["error"]
    gate.set()
    finish(a)
