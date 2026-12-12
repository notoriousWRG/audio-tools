"""Rip logic against a fake cdparanoia (no drive needed)."""
import os
import stat
import sys
import wave
from pathlib import Path

import pytest

from discrip import archive, encode, rip
from discrip.metadata import cdtext
from discrip.metadata.model import DiscInfo, TrackInfo

FAKE = f"""#!{sys.executable}
import os, sys, wave, random
plan = os.environ["FAKE_PLAN"].split(",")          # one entry per call: seed[:warning]
counter = os.environ["FAKE_COUNTER"]
n = int(open(counter).read()) if os.path.exists(counter) else 0
open(counter, "w").write(str(n + 1))
if os.environ.get("FAKE_FAIL_AT") == str(n):
    sys.stderr.write("scsi error: device gone\\n"); sys.exit(1)
if os.environ.get("FAKE_HANG_AT") in (str(n), "all"):
    import time
    sys.stderr.write("##: 0 [read] @ 1\\n"); sys.stderr.flush()
    time.sleep(60)
seed, _, warn = plan[min(n, len(plan) - 1)].partition(":")
random.seed(seed)
with wave.open(sys.argv[-1], "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(44100)
    w.writeframes(bytes(random.randrange(256) for _ in range(4000)))
if warn:
    sys.stderr.write("##: 4 [scratch] @ 100\\n")
sys.stderr.write("##: -2 [wrote] @ 588\\n")
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    exe = bin_ / "cdparanoia"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_COUNTER", str(tmp_path / "count"))
    work = tmp_path / "work"
    work.mkdir()
    return work


def plan(monkeypatch, s):
    monkeypatch.setenv("FAKE_PLAN", s)


def never(n, reads):
    raise AssertionError("should not be asked")


def test_matching_reads_verify(fake, monkeypatch):
    plan(monkeypatch, "1,1")
    r = rip.verify_track("/dev/null", 3, fake, never)
    assert r.status == "verified" and not r.suspect
    assert sorted(p.name for p in fake.iterdir()) == ["03.json", "03.wav"]


def test_majority_after_reread(fake, monkeypatch):
    plan(monkeypatch, "1,2,1")
    r = rip.verify_track("/dev/null", 1, fake, never)
    assert r.status == "majority"
    assert len(r.reads) == 3


def test_never_agree_uses_chooser(fake, monkeypatch):
    plan(monkeypatch, "1,2,3,4,5")
    with pytest.raises(rip.RipAborted):
        rip.verify_track("/dev/null", 1, fake, lambda n, r: "abort")
    Path(os.environ["FAKE_COUNTER"]).unlink()  # replay the plan from the start
    r = rip.verify_track("/dev/null", 1, fake, lambda n, r: "best")
    assert r.status == "best-read" and r.suspect


def test_scratch_warning_flags_suspect(fake, monkeypatch):
    plan(monkeypatch, "1:warn,1:warn")
    r = rip.verify_track("/dev/null", 1, fake, never)
    assert r.status == "verified" and r.suspect and r.reads[0].warnings == {"scratch": 1}


def test_resume_skips_verified_track(fake, monkeypatch, tmp_path):
    plan(monkeypatch, "1,1")
    rip.verify_track("/dev/null", 1, fake, never)
    monkeypatch.setenv("FAKE_FAIL_AT", "2")  # any further cdparanoia call would fail
    r = rip.verify_track("/dev/null", 1, fake, never)
    assert r.status == "verified"
    assert int((tmp_path / "count").read_text()) == 2


def test_cable_pull_is_clean_error_and_resumable(fake, monkeypatch):
    plan(monkeypatch, "1,1,7,7")
    monkeypatch.setenv("FAKE_FAIL_AT", "3")
    rip.verify_track("/dev/null", 1, fake, never)
    from discrip.runner import RunError
    with pytest.raises(RunError, match="device gone"):
        rip.verify_track("/dev/null", 2, fake, never)
    assert not list(fake.glob("*.part.wav"))
    monkeypatch.delenv("FAKE_FAIL_AT")
    assert rip.verify_track("/dev/null", 2, fake, never).status == "verified"


def test_encode_tag_and_md5_roundtrip(fake, monkeypatch, tmp_path):
    import shutil
    if not shutil.which("flac"):
        pytest.skip("flac not installed")
    from datetime import datetime
    from mutagen.flac import FLAC
    plan(monkeypatch, "1,1")
    r = rip.verify_track("/dev/null", 1, fake, never)
    info = DiscInfo(values={"type": "audiobook", "title": "Book", "artist": "Me", "disc": 1, "disc_total": 8})
    tr = TrackInfo(1, "Intro", "CD-Text", 0, 7)
    out = tmp_path / "01 - Intro.flac"
    encode.encode(Path(r.wav), out)
    encode.tag(out, info=info, track=tr, total=1, ids={"freedb": "abc"}, verify="double-read OK", cover=None,
               now=datetime(2026, 11, 20))
    f = FLAC(out)
    assert f.info.md5_signature == int(r.md5, 16)
    assert f["TITLE"] == ["Intro"] and f["GENRE"] == ["Audiobook"] and f["DISCTOTAL"] == ["8"]
    assert f["COMMENT"] == ["Ripped by discrip 2026-11-20; verify=double-read OK"]


def test_cue_sheet():
    toc = cdtext.parse_toc((Path(__file__).parent / "fixtures/action-bible-disc1.toc").read_text())
    info = DiscInfo(values={"title": "Action Bible", "artist": ""},
                    tracks=[TrackInfo(1, "Intro", "x", 0, 659), TrackInfo(2, 'Say "hi"', "x", 659, 1)])
    cue = archive.cue_sheet(toc, info, {1: "01 - Intro.flac", 2: "02 - Say hi.flac"})
    assert 'FILE "01 - Intro.flac" WAVE' in cue and "TRACK 02 AUDIO" in cue and "INDEX 01 00:00:00" in cue
    assert 'TITLE "Say \'hi\'"' in cue


def test_stalled_read_times_out_then_chooser(fake, monkeypatch):
    plan(monkeypatch, "1,1")
    monkeypatch.setenv("FAKE_HANG_AT", "all")
    asked = []
    lim = rip.Limits(total=None, stall=1.5)
    r = rip.verify_track("/dev/null", 4, fake, lambda n, reads: asked.append(len(reads)) or "skip", limits=lim)
    assert r.status == "skipped" and asked == [0]  # two timeouts, no complete read
    assert not list(fake.glob("*.wav")) and not (fake / "04.json").exists()  # retried on rerun
    with pytest.raises(rip.RipAborted, match="timed out"):
        rip.verify_track("/dev/null", 4, fake, lambda n, reads: "abort", limits=lim)


def test_total_timeout_then_good_reads(fake, monkeypatch):
    plan(monkeypatch, "1,1,1")
    monkeypatch.setenv("FAKE_HANG_AT", "0")  # first read hangs, later ones are fine
    r = rip.verify_track("/dev/null", 1, fake, never, limits=rip.Limits(total=1.5))
    assert r.status == "verified" and len(r.reads) == 2


def test_limits_scale_with_track_length():
    cfg = {"read_timeout_factor": 4, "read_timeout_min": 180, "stall_timeout": 90}
    assert rip.Limits.for_track(cfg, 75 * 60).total == 240    
    assert rip.Limits.for_track(cfg, 75 * 10).total == 180      # short track uses the floor
    assert rip.Limits.for_track(cfg, 75 * 10, total=30, stall=5) == rip.Limits(30, 5)
