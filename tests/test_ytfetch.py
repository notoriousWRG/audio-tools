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
