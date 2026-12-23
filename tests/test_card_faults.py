"""A phone whose file-transfer service stops answering must not be made worse by the send (Dec 2026 failures)."""
import errno, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import playlists  # noqa: E402
from test_devices import make, rig, pytestmark_engine  # noqa: E402,F401  (rig is a fixture)


def eio(*_a, **_k):
    raise OSError(errno.EIO, "Input/output error")


def test_write_direct_keeps_the_old_file_when_the_card_refuses_a_write(tmp_path, monkeypatch):
    f = tmp_path / "library.json"
    f.write_text("old")
    real = Path.write_bytes

    def refuse(self, data):
        if self.name.endswith(".new"):
            raise OSError(errno.EIO, "Input/output error")
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", refuse)
    with pytest.raises(OSError):
        playlists.write_direct(f, b"new")
    assert f.read_text() == "old" and not (tmp_path / "library.json.new").exists()


def test_write_direct_replaces_and_cleans_up(tmp_path):
    f = tmp_path / "library.json"
    f.write_text("old")
    playlists.write_direct(f, b"new")
    assert f.read_text() == "new" and not (tmp_path / "library.json.new").exists()


@pytestmark_engine
def test_send_stops_after_repeated_io_errors_and_leaves_the_card_alone(rig, monkeypatch):
    rs, src, dest = rig
    for i in range(1, 9):
        make(src / f"A/B/{i:02d} t{i}.flac", f"t{i}")
    rs.build_index()
    ids = sorted(rs.index)
    calls = []
    monkeypatch.setattr(rs, "convert_one", lambda rel, force=False: calls.append(rel) or eio())
    touched = []
    monkeypatch.setattr(rs, "copy_covers", lambda f: touched.append("covers"))
    monkeypatch.setattr(rs, "write_card_library", lambda: touched.append("library"))
    rs.run_job(rs.pick_files(ids), (), lambda: touched.append("after"), (), False, 0)
    assert rs.job["state"] == "done" and rs.job["aborted"] and rs.job["safe"] is False
    assert len(calls) < len(ids)                                  # it stopped trying
    assert sorted(rs.job["failed"]) == sorted(rs.pick_files(ids))   # everything is left for a retry
    assert "stopped answering" in rs.job["errors"][0]
    assert touched == []                                          # no covers, library.json or playlists written


@pytestmark_engine
def test_one_bad_file_does_not_stop_the_send(rig, monkeypatch):
    rs, src, dest = rig
    for i in range(1, 7):
        make(src / f"A/B/{i:02d} t{i}.flac", f"t{i}")
    rs.build_index()
    ids = sorted(rs.index)
    real = rs.convert_one
    bad = ids[0]

    def flaky(rel, force=False):
        if rel == bad:
            raise RuntimeError("ffmpeg failed")
        return real(rel, force)

    monkeypatch.setattr(rs, "convert_one", flaky)
    rs.run_job(rs.pick_files(ids), (), None, (), False, 0)
    assert not rs.job["aborted"] and rs.job["failed"] == [bad]
    assert rs.job["copied"] + rs.job["encoded"] == len(ids) - 1


@pytestmark_engine
def test_device_poll_does_not_ask_the_phone_while_sending(rig, monkeypatch):
    rs, src, dest = rig
    monkeypatch.setattr(rs, "fs_info", lambda: pytest.fail("asked the phone for free space mid-send"))
    monkeypatch.setitem(rs.job, "state", "running")
    assert rs.card_device()["id"] == "card"
