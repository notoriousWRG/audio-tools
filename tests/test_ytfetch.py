"""rune-sync YouTube fetch (#102): staging, per-track failure, retry of only the failed, resume after restart.
yt-dlp is replaced by a stub script, so no network is used."""
import json, stat, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import ytfetch  # noqa: E402

STUB = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
state = os.environ["STUB_DIR"]
log = open(os.path.join(state, "calls.log"), "a")
log.write(" ".join(a) + "\n"); log.close()
url = a[-1]
def fails(vid):
    fl = os.path.join(state, "flaky-" + vid)       # "<n>\n<message>": fail the first n tries, then work
    if os.path.exists(fl):
        n, msg = open(fl).read().split("\n", 1)
        if int(n) > 0:
            open(fl, "w").write(str(int(n) - 1) + "\n" + msg)
            return msg.strip()
    p = os.path.join(state, "fail-" + vid)
    return open(p).read().strip() if os.path.exists(p) else ""
if "--flat-playlist" in a:
    if os.path.exists(os.path.join(state, "fail-list")):
        sys.stderr.write("ERROR: [youtube] x: " + open(os.path.join(state, "fail-list")).read() + "\n"); sys.exit(1)
    if "list=PL" in url:
        print(json.dumps({"_type": "playlist", "title": "My Album", "entries": [
            {"id": v, "url": "https://www.youtube.com/watch?v=" + v, "title": "Song " + v} for v in ("aaa", "bbb", "ccc")]}))
    else:
        print(json.dumps({"id": "solo", "title": "Solo", "webpage_url": url}))
    sys.exit(0)
vid = url.split("v=")[-1]
f = fails(vid)
if f:
    sys.stderr.write("ERROR: [youtube] %s: %s\n" % (vid, f)); sys.exit(1)
out = a[a.index("-o") + 1].replace("%(ext)s", "m4a")
open(out, "wb").write(b"audio")
print("PROG 5 10")
print(json.dumps({"id": vid, "title": "Song " + vid, "uploader": "Chan", "duration": 200,
                  "webpage_url": url, "requested_downloads": [{"filepath": out, "acodec": "mp4a.40.2"}]}))
'''


@pytest.fixture
def stub(tmp_path, monkeypatch):
    p = tmp_path / "bin" / "yt-dlp"
    p.parent.mkdir()
    p.write_text(STUB)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(ytfetch, "YTDLP", str(p))
    monkeypatch.setenv("STUB_DIR", str(tmp_path))
    monkeypatch.setattr(ytfetch, "BACKOFF", (0.0, 0.0))
    return tmp_path


def downloads(stub):
    return [l for l in (stub / "calls.log").read_text().splitlines() if "--flat-playlist" not in l]


PL = "https://www.youtube.com/playlist?list=PL123"


def test_single_video_keeps_native_stream(stub):
    (st,) = list(ytfetch.fetch("https://www.youtube.com/watch?v=solo", root=stub / "st"))
    assert Path(st.path).exists() and st.path.endswith(".m4a")
    assert st.info["title"] == "Song solo" and st.info["uploader"] == "Chan" and st.info["duration"] == 200
    call = downloads(stub)[0]
    assert "-x" not in call.split() and "--audio-format" not in call and "flac" not in call.lower()


def test_playlist_success_one_at_a_time(stub):
    out = list(ytfetch.fetch(PL, root=stub / "st"))
    assert [s.info["playlist_index"] for s in out] == [1, 2, 3]
    assert all(s.info["playlist_title"] == "My Album" for s in out)
    assert len(downloads(stub)) == 3


def test_failed_track_recorded_and_retry_redoes_only_it(stub):
    (stub / "fail-bbb").write_text("Sign in to confirm your age")
    f = ytfetch.Fetcher(stub / "st")
    f.start(PL); f.wait(30)
    s = f.status()
    assert (s["state"], s["done"], s["total"]) == ("done", 2, 3)
    (bad,) = s["failed"]
    assert bad["id"] == "bbb" and bad["kind"] == "age-gate" and "age" in bad["error"]
    assert s["hint"] == ""                                   # age gate is not a yt-dlp breakage
    before = len(downloads(stub))
    (stub / "fail-bbb").unlink()
    f.retry(); f.wait(30)
    s = f.status()
    assert s["done"] == 3 and not s["failed"]
    assert len(downloads(stub)) == before + 1               # only bbb was downloaded again
    assert "watch?v=bbb" in downloads(stub)[-1]


def test_extractor_failure_suggests_update(stub):
    (stub / "fail-solo").write_text("Unable to extract uploader id")
    f = ytfetch.Fetcher(stub / "st")
    f.start("https://www.youtube.com/watch?v=solo"); f.wait(30)
    s = f.status()
    assert s["failed"][0]["kind"] == "extractor" and "update" in s["hint"].lower()


def test_resume_after_restart(stub):
    root = stub / "st"
    job = ytfetch.Job.create(root, PL)
    gen = job.run()
    next(gen)                                               # first track finished, then "crash"
    # simulate the process dying mid-second-track: state on disk says running/downloading
    job.data["tracks"][1]["state"] = "downloading"
    job.data["state"] = "running"
    job.save()
    n = len(downloads(stub))
    f = ytfetch.Fetcher(root)                               # fresh process
    assert f.status()["state"] == "interrupted"
    f.resume(); f.wait(30)
    s = f.status()
    assert s["done"] == 3 and s["state"] == "done"
    assert len(downloads(stub)) == n + 2                    # aaa not re-downloaded
    assert f.status()["tracks"][0]["state"] == "done"


def test_listing_failure_is_reported(stub):
    (stub / "fail-list").write_text("Video unavailable")
    f = ytfetch.Fetcher(stub / "st")
    f.start("https://www.youtube.com/watch?v=gone"); f.wait(30)
    s = f.status()
    assert s["state"] == "done" and s["total"] == 0 and "removed" in s["error"]


def test_check_deps_old_ytdlp(stub, monkeypatch):
    from datetime import date
    v = stub / "bin" / "yt-dlp"
    monkeypatch.setattr(ytfetch, "_version", lambda cmd, args: "2020.01.01" if "yt" in cmd or cmd == str(v) else "ffmpeg 6")
    monkeypatch.setattr(ytfetch.shutil, "which", lambda c: "/usr/bin/" + Path(c).name)
    d = ytfetch.check_deps(today=date(2026, 12, 19))
    assert d["ytdlp"]["old"] and "update" in d["hint"].lower() and d["ok"]
    monkeypatch.setattr(ytfetch.shutil, "which", lambda c: None)
    assert not ytfetch.check_deps()["ok"]


# ---------- server endpoints (runesync.yt_api and the real HTTP handler) ----------
def test_yt_api_start_status_retry_cancel(stub, monkeypatch):
    import runesync as rs
    monkeypatch.setattr(rs, "yt", ytfetch.Fetcher(stub / "st"))
    monkeypatch.setattr(ytfetch, "check_deps", lambda today=None: {"ok": True, "problems": [], "hint": ""})
    assert rs.yt_api("GET", "/api/yt/status")[1]["state"] == "idle"
    assert rs.yt_api("POST", "/api/yt/start", {"url": "not a url"})[0] == 400
    (stub / "fail-bbb").write_text("Video unavailable")
    code, body = rs.yt_api("POST", "/api/yt/start", {"url": PL})
    assert code == 200 and body["id"]
    rs.yt.wait(30)
    code, s = rs.yt_api("GET", "/api/yt/status")
    assert (s["done"], s["total"], s["failed"][0]["kind"]) == (2, 3, "removed")
    (stub / "fail-bbb").unlink()
    code, s = rs.yt_api("POST", "/api/yt/retry")
    rs.yt.wait(30)
    assert rs.yt_api("GET", "/api/yt/status")[1]["done"] == 3
    assert rs.yt_api("POST", "/api/yt/cancel")[0] == 200
    assert rs.yt_api("GET", "/api/yt/nope")[0] == 404


def test_yt_api_refuses_when_busy_or_missing_deps(stub, monkeypatch):
    import runesync as rs
    f = ytfetch.Fetcher(stub / "st")
    monkeypatch.setattr(rs, "yt", f)
    monkeypatch.setattr(ytfetch, "check_deps", lambda today=None: {"ok": False, "problems": ["ffmpeg is not installed"], "hint": "Install ffmpeg"})
    code, body = rs.yt_api("POST", "/api/yt/start", {"url": PL})
    assert code == 400 and "ffmpeg" in body["error"] and body["hint"]
    monkeypatch.setattr(ytfetch, "check_deps", lambda today=None: {"ok": True, "problems": [], "hint": ""})
    monkeypatch.setattr(f, "busy", lambda: True)
    assert rs.yt_api("POST", "/api/yt/start", {"url": PL})[0] == 409
    assert rs.yt_api("POST", "/api/yt/retry")[0] == 409


def test_yt_http_routes(stub, monkeypatch):
    import threading, urllib.request
    from http.server import ThreadingHTTPServer
    import runesync as rs
    monkeypatch.setattr(rs, "yt", ytfetch.Fetcher(stub / "st"))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), rs.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        req = urllib.request.Request(base + "/api/yt/start", json.dumps({"url": "https://www.youtube.com/watch?v=solo"}).encode(),
                                     {"Content-Type": "application/json"})
        assert json.load(urllib.request.urlopen(req))["id"]
        rs.yt.wait(30)
        s = json.load(urllib.request.urlopen(base + "/api/yt/status"))
        assert s["state"] == "done" and s["done"] == 1
        assert "ytdlp" in json.load(urllib.request.urlopen(base + "/api/yt/deps"))
    finally:
        srv.shutdown()


def test_check_deps_flags_missing_js_runtime(stub, monkeypatch):
    real = ytfetch.shutil.which
    monkeypatch.setattr(ytfetch, "_version", lambda cmd, args: "2026.12.12")
    monkeypatch.setattr(ytfetch.shutil, "which", lambda c: None if c == ytfetch.JSRUNTIME else "/usr/bin/" + Path(c).name)
    d = ytfetch.check_deps()
    assert not d["ok"] and not d["jsruntime"]["path"]
    assert any("JavaScript" in p for p in d["problems"]) and "deno" in d["hint"]
    monkeypatch.setattr(ytfetch.shutil, "which", lambda c: "/usr/bin/" + Path(c).name)
    d = ytfetch.check_deps()
    assert d["ok"] and d["jsruntime"]["path"]


def tries(stub, vid):
    return sum(f"v={vid}" in l for l in downloads(stub))


def test_transient_403_retried_then_succeeds(stub):
    (stub / "flaky-aaa").write_text("2\nunable: HTTP Error 403: Forbidden")
    j = ytfetch.Job.create(stub / "st", "https://www.youtube.com/watch?v=aaa")
    seen = []
    orig = j.save
    j.save = lambda: (seen.append((j.data["tracks"] or [{}])[0].get("state")), orig())[1]
    got = list(j.run())
    assert len(got) == 1 and tries(stub, "aaa") == 3
    assert "retrying" in seen
    t = j.status()["tracks"][0]
    assert t["state"] == "done"


def test_retrying_state_reports_attempt(stub, monkeypatch):
    (stub / "flaky-aaa").write_text("1\nHTTP Error 403: Forbidden")
    j = ytfetch.Job.create(stub / "st", "https://www.youtube.com/watch?v=aaa")
    snaps = []
    j.cancel = type("C", (), {"is_set": lambda self: False, "wait": lambda self, t=None: (snaps.append(dict(j.status()["tracks"][0])), False)[1]})()
    list(j.run())
    assert snaps[0]["state"] == "retrying" and (snaps[0]["attempt"], snaps[0]["attempts"]) == (2, 3)


def test_403_gives_up_after_three_attempts(stub):
    (stub / "fail-bbb").write_text("HTTP Error 403: Forbidden")
    f = ytfetch.Fetcher(stub / "st")
    f.start(PL); f.wait(30)
    s = f.status()
    assert (s["done"], len(s["failed"])) == (2, 1)
    assert s["failed"][0]["id"] == "bbb" and s["failed"][0]["kind"] == "extractor"
    assert tries(stub, "bbb") == 3 and tries(stub, "aaa") == 1 and tries(stub, "ccc") == 1   # only the failing track was re-fetched


def test_network_error_retried(stub):
    (stub / "flaky-aaa").write_text("1\nUnable to download webpage: <urlopen error [Errno -3] Temporary failure in name resolution>")
    got = list(ytfetch.Job.create(stub / "st", "https://www.youtube.com/watch?v=aaa").run())
    assert len(got) == 1 and tries(stub, "aaa") == 2


@pytest.mark.parametrize("msg", ["Video unavailable", "Private video", "Sign in to confirm your age", "Unable to extract uploader id",
                                 "The uploader has not made this video available in your country"])
def test_permanent_failures_not_retried(stub, msg):
    (stub / "fail-aaa").write_text(msg)
    j = ytfetch.Job.create(stub / "st", "https://www.youtube.com/watch?v=aaa")
    assert list(j.run()) == [] and tries(stub, "aaa") == 1
    assert j.status()["failed"][0]["state"] == "failed"


def test_cancel_during_backoff_stops_retrying(stub, monkeypatch):
    (stub / "fail-aaa").write_text("HTTP Error 403: Forbidden")
    j = ytfetch.Job.create(stub / "st", "https://www.youtube.com/watch?v=aaa")
    monkeypatch.setattr(ytfetch, "BACKOFF", (30.0, 30.0))
    orig = j.cancel.wait
    j.cancel.wait = lambda t=None: (j.cancel.set(), orig(t))[1]
    assert list(j.run()) == [] and tries(stub, "aaa") == 1
