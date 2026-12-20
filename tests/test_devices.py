"""rune-sync devices + send (#88): planner, fingerprints, drive state, and a real send through the engine."""
import shutil, subprocess, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import devices  # noqa: E402


# ---------- pure parts ----------
def test_fingerprint_follows_tags_and_cover():
    a = devices.fingerprint({"title": "x", "genre": "rock"}, "cover.jpg:10")
    assert a == devices.fingerprint({"genre": "rock", "title": "x"}, "cover.jpg:10")     # key order is irrelevant
    assert a != devices.fingerprint({"title": "x", "genre": "pop"}, "cover.jpg:10")
    assert a != devices.fingerprint({"title": "x", "genre": "rock"}, "cover.jpg:11")


def planner(rels, on, old, now):
    return devices.plan_send(rels, lambda r: r.replace(".flac", ".opus"), on, lambda r: now.get(r, "f"), old, lambda r: 100)


def test_plan_sorts_new_changed_same():
    p = planner(["a.flac", "b.flac", "c.flac"], {"b.opus": 60, "c.opus": 60}, {"b.opus": "f", "c.opus": "old"}, {})
    assert (p["new"], p["changed"], p["same"]) == (["a.flac"], ["c.flac"], ["b.flac"])
    assert p["rewrite"] == ["c.opus"]
    assert p["bytes"] == 100 + 40        # all of the new one, only the growth of the changed one


def test_plan_unknown_fingerprint_is_not_resent():
    p = planner(["a.flac"], {"a.opus": 5}, {}, {})
    assert p["same"] == ["a.flac"] and not p["changed"] and p["bytes"] == 0


def test_plan_twins_count_once():
    p = devices.plan_send(["a.flac", "a.m4a"], lambda r: "a.opus", {}, lambda r: "f", {}, lambda r: 100)
    assert p["new"] == ["a.flac"] and p["bytes"] == 100


def test_plan_twice_is_idempotent():
    on = {"a.opus": 1}
    assert planner(["a.flac"], on, {"a.opus": "f"}, {})["same"] == ["a.flac"]


def test_sent_store_roundtrip(tmp_path):
    f = tmp_path / "sent.json"
    devices.record_sent({"a": "1", "b": "2"}, path=f)
    devices.record_sent({"a": "3"}, drop=["b"], path=f)
    assert devices.load_sent(f) == {"a": "3"}
    assert devices.load_sent(tmp_path / "missing.json") == {}


def test_optical_states():
    P = devices.parse_optical
    assert P({})["state"] == "no disc"
    assert P({"ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_STATE": "blank"}) == {"state": "blank", "audio_tracks": 0, "writable": True}
    assert P({"ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_STATE": "complete", "ID_CDROM_MEDIA_TRACK_COUNT_AUDIO": "12"})["state"] == "audio cd"
    assert P({"ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_STATE": "complete", "ID_CDROM_MEDIA_TRACK_COUNT_DATA": "1"})["state"] == "data disc"


def test_optical_drives_from_commands():
    class R:
        def __init__(self, out): self.stdout = out
    def run(cmd, **kw):
        if cmd[0] == "lsblk":
            return R("sda disk\nsr0 rom\n")
        return R("ID_MODEL=DVD_RAM\nID_CDROM_MEDIA=1\nID_CDROM_MEDIA_STATE=blank\n")
    d = devices.optical_drives(run)
    assert [x["id"] for x in d] == ["disc:sr0"] and d[0]["state"] == "blank" and not d[0]["can_send"]


def test_toc_summary_and_library_match():
    toc = devices._cdtext().parse_toc((Path(__file__).parent / "fixtures" / "action-bible-disc1.toc").read_text(encoding="latin-1"))
    info = devices.toc_summary(toc)
    assert info["tracks"] and info["total"] == pytest.approx(sum(t["secs"] for t in info["tracks"]))
    secs = [t["secs"] for t in info["tracks"]]
    albums = [{"artist": "x", "album": "same", "durs": [s + 1 for s in secs]},
              {"artist": "x", "album": "short", "durs": secs[:-1]},
              {"artist": "x", "album": "off", "durs": [s + 30 for s in secs]}]
    assert [a["album"] for a in devices.match_albums(secs, albums)] == ["same"]


# ---------- the real engine ----------
pytestmark_engine = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def make(path, title):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-metadata", f"title={title}", "-metadata", "artist=A", "-metadata", "album=B", str(path)], check=True)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    import runesync as rs
    src, dest = tmp_path / "src", tmp_path / "card"
    dest.mkdir()
    make(src / "A/B/01 one.flac", "one")
    make(src / "A/B/02 two.flac", "two")
    monkeypatch.setattr(rs, "CACHE", tmp_path / "index.json")
    monkeypatch.setattr(rs, "LASTSEND", tmp_path / "last.json")
    monkeypatch.setattr(devices, "SENT", tmp_path / "sent.json")
    monkeypatch.setattr(rs, "COVERCACHE", tmp_path / "covers.json")
    import autosync
    monkeypatch.setattr(autosync, "HISTORY", tmp_path / "history.jsonl")
    monkeypatch.setattr(autosync, "UNDO_DIR", tmp_path / "undo")
    monkeypatch.setattr(rs.plays, "LIB_CACHE", tmp_path / "libcache.json", raising=False)
    monkeypatch.setattr(rs, "card_cache", {"t": 0.0, "files": {}})
    rs.cfg.clear()
    rs.cfg.update(src=str(src), dest=str(dest), dest0=str(dest), auto=False, bitrate=64)
    rs.build_index()
    return rs, src, dest


@pytestmark_engine
def test_send_twice_skips_then_notices_a_tag_change(rig):
    rs, src, dest = rig
    ids = sorted(rs.index)
    p = rs.send_plan(ids)
    assert len(p["new"]) == 2 and not p["same"] and p["fits"]
    rs.run_job(rs.pick_files(ids), (), None, p["rewrite"], False, 0)
    assert rs.job["encoded"] + rs.job["copied"] == 2 and not rs.job["failed"]
    assert (dest / "A/B/01 one.opus").exists()

    p = rs.send_plan(ids)                                   # same selection again: nothing to do
    assert not p["new"] and not p["changed"] and len(p["same"]) == 2 and p["bytes"] == 0

    make(src / "A/B/01 one.flac", "one (remastered)")      # tags changed at the source
    rs.build_index()
    p = rs.send_plan(ids)
    assert [Path(r).name for r in p["changed"]] == ["01 one.flac"] and len(p["same"]) == 1
    rs.run_job(rs.pick_files(ids), (), None, p["rewrite"], False, 0)
    assert rs.job["updated"] == 1 and not rs.job["failed"]
    assert not rs.send_plan(ids)["changed"]


@pytestmark_engine
def test_bad_file_does_not_stop_the_batch(rig):
    rs, src, dest = rig
    (src / "A/B/01 one.flac").write_bytes(b"not audio")      # unreadable source; the index still lists it
    rs.index["A/B/01 one.flac"] = {**rs.index["A/B/02 two.flac"], "size": 9}
    ids = sorted(rs.index)
    rs.run_job(rs.pick_files(ids), (), None, (), False, 0)
    assert rs.job["failed"] == ["A/B/01 one.flac"] and len(rs.job["errors"]) >= 1
    assert (dest / "A/B/02 two.opus").exists() and not (dest / "A/B/01 one.opus").exists()
    assert rs.job["state"] == "done"


@pytestmark_engine
def test_remove_from_device_only_touches_the_card(rig):
    rs, src, dest = rig
    ids = sorted(rs.index)
    rs.run_job(rs.pick_files(ids), (), None, (), False, 0)
    rs.run_job([], ["A/B/01 one.opus"], None, (), False, 0)
    assert not (dest / "A/B/01 one.opus").exists() and (dest / "A/B/02 two.opus").exists()
    assert (src / "A/B/01 one.flac").exists()
    assert "A/B/01 one.opus" not in devices.load_sent()


@pytestmark_engine
def test_too_big_is_refused_before_anything_is_copied(rig, monkeypatch):
    rs, src, dest = rig
    monkeypatch.setattr(rs, "free_space", lambda: 10)
    code, body = rs.start_send(sorted(rs.index))
    assert code == 400 and "room" in body["error"] and not list(dest.rglob("*.opus"))


@pytestmark_engine
def test_verify_after_copy_flags_a_damaged_card_file(rig):
    rs, src, dest = rig
    ids = sorted(rs.index)
    rs.run_job(rs.pick_files(ids), (), None, (), False, 0)
    assert rs.job["safe"] is True and rs.job["verify"] == {"checked": 2, "bad": []}
    assert rs.verify_written(deep=True)["bad"] == []
    f = dest / "A/B/02 two.opus"
    f.write_bytes(f.read_bytes()[:50])                      # card pulled mid-copy: truncated under its real name
    bad = rs.verify_written()["bad"]
    assert [b["path"] for b in bad] == ["A/B/02 two.opus"] and "expected" in bad[0]["why"]
    f.unlink()
    assert "missing" in rs.verify_written()["bad"][0]["why"]


@pytestmark_engine
def test_auto_run_follows_tags_and_playlists_without_deleting(rig, tmp_path):
    import playlists
    import autosync
    rs, src, dest = rig
    rs.pl = playlists.Playlists(rs.cfg, rs.index, rs.card_path, rs.card_files, None, lambda r: rs.canon.get(r, r))
    rs.pl.create("Mix")
    rs.pl.add("Mix", ["A/B/01 one.flac"])
    rs.run_job(rs.pick_files(["A/B/01 one.flac"]), (), lambda: rs.pl.write_card("Mix"), (), False, 0)
    assert (dest / "Playlists/Mix.m3u").read_text().count("01 one.opus") == 1
    assert rs.auto_run(dry=True)["plan"]["empty"]                       # nothing changed yet: nothing to do

    make(src / "A/B/01 one.flac", "one (remastered)")                   # tags change at the source
    rs.pl.add("Mix", ["A/B/02 two.flac"])                               # and a song joins the loaded playlist
    rs.build_index()
    p = rs.auto_run(dry=True)["plan"]
    assert [Path(r).name for r in p["changed"]] == ["01 one.flac"] and [Path(r).name for r in p["new"]] == ["02 two.flac"]
    assert p["playlists"] == ["Mix"] and not (dest / "A/B/02 two.opus").exists()      # a dry run writes nothing

    r = rs.auto_run()
    assert r["job"]["safe"] is True and not r["job"]["errors"]
    assert (dest / "A/B/02 two.opus").exists()
    assert (dest / "Playlists/Mix.m3u").read_text().count(".opus") == 2
    assert rs.auto_run(dry=True)["plan"]["empty"]                       # and a second run has nothing left to do
    assert (src / "A/B/01 one.flac").exists()
    assert autosync.history()[-1]["summary"] == r["summary"]


@pytestmark_engine
def test_undo_puts_back_playlists_and_library_json_but_not_songs(rig):
    import playlists
    rs, src, dest = rig
    rs.pl = playlists.Playlists(rs.cfg, rs.index, rs.card_path, rs.card_files, None, lambda r: rs.canon.get(r, r))
    rs.pl.create("Mix")
    rs.pl.add("Mix", ["A/B/01 one.flac"])
    rs.run_job(rs.pick_files(["A/B/01 one.flac"]), (), lambda: rs.pl.write_card("Mix"), (), False, 0)
    before_pl = (dest / "Playlists/Mix.m3u").read_text()
    before_lib = (dest / "library.json").read_text()
    with pytest.raises(RuntimeError, match="nothing to undo"):
        rs.auto_undo()

    rs.pl.add("Mix", ["A/B/02 two.flac"])
    rs.auto_run()
    assert (dest / "Playlists/Mix.m3u").read_text() != before_pl
    rs.auto_undo()
    assert (dest / "Playlists/Mix.m3u").read_text() == before_pl
    assert (dest / "library.json").read_text() == before_lib
    assert (dest / "A/B/02 two.opus").exists()                       # audio is never undone
    with pytest.raises(RuntimeError, match="nothing to undo"):       # one step: the same snapshot is not used twice
        rs.auto_undo()
