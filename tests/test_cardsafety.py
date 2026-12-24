"""Card safety: a failing or read-only card must stop a send, and "safe to remove" must mean the data was read back."""
import errno, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import cardsafety as cs  # noqa: E402

MI = """\
36 1 259:2 / / rw,relatime shared:1 - ext4 /dev/mapper/data-root rw
80 36 8:17 / /media/wr/MUSIC rw,nosuid,nodev,relatime shared:50 - exfat /dev/sdb1 rw,uid=1000,errors=remount-ro
81 36 8:33 / /media/wr/RO\\040CARD ro,nosuid,relatime shared:51 - exfat /dev/sdc1 ro,errors=remount-ro
"""


def test_mountinfo_finds_the_card_and_its_readonly_state():
    m = cs.parse_mountinfo(MI)
    ok = cs.find_mount(m, "/media/wr/MUSIC/Artist/Album")
    assert ok["source"] == "/dev/sdb1" and "ro" not in ok["opts"]
    ro = cs.find_mount(m, "/media/wr/RO CARD/x")              # \040 is a space in mountinfo
    assert ro["source"] == "/dev/sdc1" and "ro" in ro["opts"]
    assert cs.find_mount(m, "/home/wr")["mount"] == "/"


def test_mount_problem_says_readonly_missing_and_fine(monkeypatch, tmp_path):
    m = cs.parse_mountinfo(MI)
    monkeypatch.setattr(cs, "mount_of", lambda p: cs.find_mount(m, p))
    d = tmp_path / "x"
    d.mkdir()
    assert "not there" in cs.mount_problem(tmp_path / "gone")
    monkeypatch.setattr(cs, "mount_of", lambda p: {**cs.find_mount(m, "/media/wr/RO CARD"), "mount": "/media/wr/RO CARD"})
    assert "read-only" in cs.mount_problem(d)
    monkeypatch.setattr(cs, "mount_of", lambda p: {**cs.find_mount(m, "/media/wr/MUSIC"), "mount": "/media/wr/MUSIC"})
    assert cs.mount_problem(d) == ""
    monkeypatch.setattr(cs, "mount_of", lambda p: {"mount": "/", "opts": {"rw"}, "fstype": "ext4", "source": "/dev/x"})
    assert cs.mount_problem(d) == ""                          # a plain folder on the computer's own disk is not a card


def test_scan_log_picks_this_cards_errors_only():
    log = ["Dec 23 11:11:50 pop-os kernel: exFAT-fs (sdb1): error, in sector 24041473, dentry 17 should be unused, but 0x97",
           "Dec 23 11:15:19 pop-os kernel: exFAT-fs (sdb1): error, in sector 24041473, dentry 17 should be unused, but 0x97",
           "Dec 23 16:41:22 pop-os kernel: sd 6:0:0:0: [sdb] tag#0 Add. Sense: Incompatible medium installed",
           "Dec 23 16:41:22 pop-os kernel: I/O error, dev sda, sector 5 op 0x1:(WRITE)",       # another disk
           "Dec 23 16:42:00 pop-os kernel: usb 3-3: new high-speed USB device number 9 using xhci_hcd"]
    hits = cs.scan_log(log, cs._devnames("/dev/sdb1"))
    assert len(hits) == 2 and "dentry" in hits[0] and "Incompatible medium" in hits[1]    # duplicate line collapsed
    assert cs.scan_log(log[3:], cs._devnames("/dev/sdb1")) == []


def test_devnames():
    assert cs._devnames("/dev/sdb1") == ["sdb1", "sdb"]
    assert cs._devnames("/dev/mmcblk0p1") == ["mmcblk0p1", "mmcblk0"]


def test_sample_keeps_the_newest_and_spreads_the_rest():
    ps = [f"f{i}" for i in range(500)]
    s = cs.pick_sample(ps, n=40, recent=20)
    assert len(s) == 40 and s[-20:] == ps[-20:] and s[0] == "f0"
    assert cs.pick_sample(ps[:10], n=40) == ps[:10]


def test_readback_catches_changed_and_missing_files(tmp_path):
    (tmp_path / "a.opus").write_bytes(b"hello")
    (tmp_path / "b.opus").write_bytes(b"world")
    exp = {"a.opus": cs.sha_of(tmp_path / "a.opus"), "b.opus": cs.sha_of(tmp_path / "b.opus"), "c.opus": "x"}
    (tmp_path / "b.opus").write_bytes(b"w0rld")                   # the card kept different bytes
    bad = {b["path"]: b["why"] for b in cs.readback(tmp_path, exp, deep=True)}
    assert set(bad) == {"b.opus", "c.opus"} and "different" in bad["b.opus"] and "read back" in bad["c.opus"]


def test_fsync_raises_on_a_missing_file(tmp_path):
    with pytest.raises(OSError):
        cs.fsync_file(tmp_path / "nope")
    f = tmp_path / "ok"
    f.write_bytes(b"x")
    cs.fsync_file(f)
    cs.fsync_dir(tmp_path)


def test_pattern_is_deterministic_and_distinct():
    assert cs.pattern(3) == cs.pattern(3) and cs.pattern(3) != cs.pattern(4) and len(cs.pattern(0)) == 1 << 20


def test_card_test_passes_cleans_up_and_catches_wraparound(tmp_path, monkeypatch):
    monkeypatch.setattr(cs.os, "statvfs", lambda p: type("S", (), {"f_bavail": 400 << 8, "f_frsize": 4096})())   # ~400 MiB free
    r = cs.card_test(tmp_path, mb=8, log=lambda *_: None)
    assert r["problem"] == "" and r["written_mb"] == 8 and not list(tmp_path.iterdir())
    # a bad sector: what is read back differs from what was written
    orig = cs.drop_cache
    monkeypatch.setattr(cs, "drop_cache", lambda f: Path(f).write_bytes(Path(f).read_bytes()[:-5] + b"XXXXX"))   # a bad sector at the end
    r3 = cs.card_test(tmp_path, mb=8, log=lambda *_: None)
    assert "came back wrong" in r3["problem"] and not list(tmp_path.iterdir())
    monkeypatch.setattr(cs, "drop_cache", orig)


def test_card_test_skips_when_there_is_no_room(tmp_path, monkeypatch):
    monkeypatch.setattr(cs.os, "statvfs", lambda p: type("S", (), {"f_bavail": 10, "f_frsize": 4096})())
    assert cs.card_test(tmp_path, mb=8).get("skipped")


def test_flush_reports_a_failed_sync(monkeypatch, tmp_path):
    class R:
        returncode, stdout, stderr = 1, "", "sync: error syncing '/x': Input/output error"
    monkeypatch.setattr(cs.subprocess, "run", lambda *a, **k: R())
    assert "Input/output error" in cs.flush(tmp_path)
    assert cs.flush("/run/user/1000/gvfs/mtp:host=x/MUSIC") == ""


def test_eject_stops_when_the_flush_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(cs, "mount_of", lambda p: {"mount": str(tmp_path), "opts": set(), "fstype": "exfat", "source": "/dev/sdb1"})
    monkeypatch.setattr(cs, "flush", lambda d: "Input/output error")
    r = cs.eject(tmp_path)
    assert not r["ok"] and "Do not unplug" in r["message"]


# ---- the send itself ----
@pytest.fixture
def rs(monkeypatch, tmp_path):
    import runesync
    monkeypatch.setitem(runesync.cfg, "dest", str(tmp_path))
    monkeypatch.setitem(runesync.cfg, "src", str(tmp_path))
    monkeypatch.setattr(runesync, "card_path", lambda rel: rel)
    monkeypatch.setattr(runesync, "fp_of", lambda rel: "f")
    monkeypatch.setattr(runesync.devices, "record_sent", lambda d: None)
    monkeypatch.setattr(runesync.devices, "load_sent", lambda: {})
    monkeypatch.setattr(runesync, "LASTSEND", tmp_path / "last-send.json")
    return runesync


def test_send_refuses_a_card_that_fails_preflight(rs, monkeypatch):
    monkeypatch.setattr(rs.cardsafety, "preflight", lambda *a, **k: "the card is mounted read-only")
    touched = []
    monkeypatch.setattr(rs, "convert_one", lambda *a, **k: touched.append(a))
    rs.run_job(["a.flac", "b.flac"])
    assert not touched and rs.job["safe"] is False and rs.job["failed"] == ["a.flac", "b.flac"]
    assert "Not sending" in rs.job["errors"][0] and "read-only" in rs.job["errors"][0]


def test_send_stops_after_repeated_card_faults_and_writes_nothing_else(rs, monkeypatch):
    monkeypatch.setattr(rs.cardsafety, "preflight", lambda *a, **k: "")
    monkeypatch.setattr(rs, "is_mtp", lambda: False)

    def refuse(rel, force=False):
        raise OSError(errno.EIO, "Input/output error")
    monkeypatch.setattr(rs, "convert_one", refuse)
    extra = []
    monkeypatch.setattr(rs, "copy_covers", lambda f: extra.append("covers"))
    monkeypatch.setattr(rs, "sync_hearts", lambda: extra.append("hearts"))
    monkeypatch.setattr(rs, "write_card_library", lambda: extra.append("library"))
    monkeypatch.setattr(rs.plays, "pull", lambda d: extra.append("plays"))
    files = [f"{i}.flac" for i in range(30)]
    rs.run_job(files)
    assert extra == [] and rs.job["safe"] is False and rs.job["state"] == "done"
    assert rs.job["errors"][0].startswith("The card stopped answering") and "Nothing else was written" in rs.job["errors"][0]
    assert sorted(rs.job["failed"]) == sorted(files)             # every song is reported as unsent, none as done


def test_send_stops_when_the_card_goes_readonly_midway(rs, monkeypatch):
    monkeypatch.setattr(rs.cardsafety, "preflight", lambda *a, **k: "")
    monkeypatch.setattr(rs, "is_mtp", lambda: False)
    sent = []
    monkeypatch.setattr(rs, "convert_one", lambda rel, force=False: sent.append(rel) or "copy")
    state = {"ro": False}
    monkeypatch.setattr(rs.cardsafety, "mount_problem", lambda d: "the card is mounted read-only" if state["ro"] else "")
    monkeypatch.setattr(rs, "ThreadPoolExecutor", lambda n: __import__("concurrent.futures").futures.ThreadPoolExecutor(1))

    def flip(rel, force=False):
        sent.append(rel)
        if len(sent) == 3:
            state["ro"] = True
        return "copy"
    monkeypatch.setattr(rs, "convert_one", flip)
    monkeypatch.setattr(rs, "copy_covers", lambda f: sent.append("COVERS"))
    rs.run_job([f"{i}.flac" for i in range(10)])
    assert sent == ["0.flac", "1.flac", "2.flac"] and rs.job["safe"] is False
    assert len(rs.job["failed"]) == 7 and "read-only" in rs.job["errors"][0]


def test_one_bad_file_does_not_stop_the_send(rs, monkeypatch):
    monkeypatch.setattr(rs.cardsafety, "preflight", lambda *a, **k: "")
    monkeypatch.setattr(rs, "is_mtp", lambda: False)

    def conv(rel, force=False):
        if rel == "bad.flac":
            raise RuntimeError("ffmpeg failed")
        return "copy"
    monkeypatch.setattr(rs, "convert_one", conv)
    for n in ("copy_covers", "sync_hearts", "write_card_library"):
        monkeypatch.setattr(rs, n, lambda *a, **k: None)
    monkeypatch.setattr(rs.plays, "pull", lambda d: None)
    monkeypatch.setattr(rs.cardsafety, "flush", lambda d: "")
    monkeypatch.setattr(rs, "verify_written", lambda deep=False: {"checked": 0, "bad": []})
    rs.run_job(["a.flac", "bad.flac", "c.flac"])
    assert rs.job["failed"] == ["bad.flac"] and rs.job["copied"] == 2 and "stopped answering" not in " ".join(rs.job["errors"])


def test_not_safe_to_remove_when_the_final_flush_fails(rs, monkeypatch):
    monkeypatch.setattr(rs.cardsafety, "preflight", lambda *a, **k: "")
    monkeypatch.setattr(rs, "is_mtp", lambda: False)
    monkeypatch.setattr(rs, "convert_one", lambda rel, force=False: "copy")
    for n in ("copy_covers", "sync_hearts", "write_card_library"):
        monkeypatch.setattr(rs, n, lambda *a, **k: None)
    monkeypatch.setattr(rs.plays, "pull", lambda d: None)
    monkeypatch.setattr(rs.cardsafety, "flush", lambda d: "Input/output error")
    monkeypatch.setattr(rs, "verify_written", lambda deep=False: {"checked": 1, "bad": []})
    rs.run_job(["a.flac"])
    assert rs.job["safe"] is False and "did not save everything" in rs.job["errors"][-1]


def test_verify_reads_the_data_back_from_the_card(rs, monkeypatch, tmp_path):
    monkeypatch.setattr(rs, "is_mtp", lambda: False)
    (tmp_path / "a.opus").write_bytes(b"abcdef")
    rs.written.clear()
    rs.written_sha.clear()
    rs.written["a.opus"] = (6, "enc", "a.flac")
    rs.written_sha["a.opus"] = cs.sha_of(tmp_path / "a.opus")
    assert rs.verify_written()["bad"] == []
    (tmp_path / "a.opus").write_bytes(b"abcdeX")                 # same size, wrong bytes: a size check alone would pass this
    bad = rs.verify_written()["bad"]
    assert bad and bad[0]["path"] == "a.opus"
