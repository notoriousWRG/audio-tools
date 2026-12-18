import io, subprocess, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import burn  # noqa: E402


def test_plan_fits_and_overflows():
    p = burn.plan([{"id": "a", "title": "A", "secs": 60.0}, {"id": "b", "title": "B", "secs": 30.01}])
    assert p["tracks"][0]["sectors"] == 4500 and p["tracks"][1]["sectors"] == 2251 and p["fits"]
    assert not burn.plan([{"id": "a", "title": "A", "secs": 4801}])["fits"]
    assert not burn.plan([])["fits"]


def test_ascii_and_toc():
    assert burn.ascii_text("Café – “Né”") == 'Cafe - "Ne"'
    toc = burn.build_toc("Disc", "", [{"title": 'He said "hi"', "wav": Path("/w/01.wav")}])
    assert 'TITLE "He said \\"hi\\""' in toc and 'PERFORMER " "' in toc and 'FILE "/w/01.wav" 0' in toc and toc.startswith("CD_DA")


def test_parse_progress_and_lines():
    assert burn.parse_progress("Writing track 02 (mode AUDIO/AUDIO)...") == {"track": 2}
    assert burn.parse_progress("Wrote 12 of 45 MB (Buffers 100%  99%).") == {"mb": 12, "of": 45}
    assert list(burn.lines(io.BytesIO(b"a\rb\nc"))) == ["a", "b", "c"]


def test_disk_info_and_readback():
    i = burn.parse_disk_info("CD-RW : no\nCD-R empty : yes\nTotal Capacity : 79:59:74 (359999 blocks, 703 MB)\n")
    assert i == {"blocks": 359999, "empty": True, "rewritable": False}
    assert burn.check_readback([10, 20], [10, 20]) == []
    assert "expected 20" in burn.check_readback([10, 20], [10, 19])[0]
    assert "tracks" in burn.check_readback([10], [10, 20])[0]


class R:
    def __init__(self, rc=0, out="", err=""): self.returncode, self.stdout, self.stderr = rc, out, err


def fake_run(calls, blank="CD-R empty : yes\nTotal Capacity : 79:59:74 (359999 blocks, 703 MB)\n"):
    def run(cmd, **kw):
        calls.append(cmd[:2])
        return R(0, blank if cmd[1] == "disk-info" else "")
    return run


class P:
    def __init__(self, rc=0): self.stdout = io.BytesIO(b"Writing track 01 (mode AUDIO/AUDIO)...\rWrote 3 of 9 MB\n"); self._rc = rc
    def wait(self): return self._rc


def test_simulate_runs_the_burner_and_cleans_up(tmp_path):
    calls, seen = [], {}
    burn.run_burn("/dev/sr0", [{"path": "x.flac", "title": "One", "secs": 10}], "T", "P", True,
                  lambda **k: seen.update(k), run=fake_run(calls), popen=lambda cmd, **kw: (calls.append(cmd[:2]), P())[1], workdir=tmp_path)
    assert ["cdrdao", "simulate"] in calls and ["cdrdao", "write"] not in calls
    assert seen["phase"] == "done" and not list(tmp_path.iterdir())


def test_refuses_a_full_disc_and_a_failed_burner(tmp_path):
    with pytest.raises(RuntimeError, match="not blank"):
        burn.run_burn("/dev/sr0", [{"path": "x", "title": "t", "secs": 1}], "", "", False, lambda **k: None,
                      run=fake_run([], "CD-R empty : no\nTotal Capacity : 1 (359999 blocks, 1 MB)\n"), workdir=tmp_path)
    with pytest.raises(RuntimeError, match="too long"):
        burn.run_burn("/dev/sr0", [{"path": "x", "title": "t", "secs": 5000}], "", "", True, lambda **k: None, run=fake_run([]), workdir=tmp_path)
    with pytest.raises(RuntimeError, match="burner stopped"):
        burn.run_burn("/dev/sr0", [{"path": "x", "title": "t", "secs": 1}], "", "", True, lambda **k: None,
                      run=fake_run([]), popen=lambda cmd, **kw: P(1), workdir=tmp_path)
    assert not list(tmp_path.iterdir())


def test_start_burn_guards(monkeypatch):
    import runesync as rs
    blank = [{"id": "disc:sr0", "state": "blank", "path": "/dev/sr0"}]
    monkeypatch.setattr(rs.devices, "optical_drives", lambda: blank)
    with pytest.raises(ValueError, match="confirmation"):
        rs.start_burn({"id": "disc:sr0", "files": ["a"]})
    with pytest.raises(ValueError, match="no tracks"):
        rs.start_burn({"id": "disc:sr0", "files": ["nope"], "confirm": True})
    monkeypatch.setattr(rs.devices, "optical_drives", lambda: [{**blank[0], "state": "audio cd"}])
    with pytest.raises(ValueError, match="blank CD-R"):
        rs.start_burn({"id": "disc:sr0", "files": ["a"], "confirm": True})
    with pytest.raises(ValueError, match="no such drive"):
        rs.start_burn({"id": "../x", "files": []})
