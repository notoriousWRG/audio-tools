"""The MP3 player (M6) as a device in the Devices tab: list entry, plan, send, playlist, remove, clean, actions."""
import shutil, subprocess, sys, time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import devices  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def make(path, title, track):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-metadata", f"title={title}", "-metadata", "artist=A", "-metadata", "album=B", "-metadata", f"track={track}",
                    str(path)], check=True)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    import runesync as rs
    src, m6 = tmp_path / "src", tmp_path / "M6"
    m6.mkdir()
    (m6 / "MUSIC.LIB").write_bytes(b"lib")
    make(src / "A/B/01 one.flac", "one", 1)
    make(src / "A/B/02 two.flac", "two", 2)
    (src / "_playlists").mkdir()
    (src / "_playlists/Kids.m3u").write_text("../A/B/02 two.flac\n../A/B/01 one.flac\n")
    monkeypatch.setattr(rs, "CACHE", tmp_path / "index.json")
    monkeypatch.setattr(rs, "LASTSEND", tmp_path / "last.json")
    monkeypatch.setattr(devices, "SENT", tmp_path / "sent.json")
    monkeypatch.setattr(rs, "player_root", lambda: m6)
    rs.cfg.clear()
    rs.cfg.update(src=str(src), dest=str(tmp_path / "card"), dest0=str(tmp_path / "card"), auto=False, bitrate=64)
    rs.build_index()
    rs.pl = rs.playlists.Playlists(rs.cfg, rs.index, rs.card_path, lambda: {}, None, lambda r: rs.canon.get(r, r))
    rs.job.update(state="idle")
    return rs, src, m6


def wait(rs):
    for _ in range(300):
        if rs.job["state"] != "running":
            return
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def test_player_is_listed_with_its_own_kind_and_capacity(rig):
    rs, src, m6 = rig
    d = next(x for x in rs.device_list() if x["id"] == "player")
    assert d["kind"] == "player" and d["label"] == "M6" and d["can_send"] and d["capacity"]["free"] > 0 and d["tracks"] == 0


def test_not_listed_when_not_mounted(rig, monkeypatch):
    rs, *_ = rig
    monkeypatch.setattr(rs, "player_root", lambda: None)
    assert not [x for x in rs.device_list() if x["id"] == "player"]
    assert rs.start_player_send(sorted(rs.index))[0] == 400


def test_plan_send_again_and_detail(rig):
    from mutagen.id3 import ID3
    rs, src, m6 = rig
    ids = sorted(rs.index)
    p = rs.player_plan(ids)
    assert len(p["new"]) == 2 and not p["same"] and p["fits"] and p["bytes"] > 0
    code, body = rs.start_player_send(ids)
    assert code == 200 and body["new"] == 2
    wait(rs)
    assert rs.job["device"] == "player" and rs.job["encoded"] == 2 and not rs.job["failed"]
    assert (m6 / "A/B/01 one.mp3").exists() and str(ID3(str(m6 / "A/B/01 one.mp3"))["TIT2"]) == "one"
    p = rs.player_plan(ids)
    assert not p["new"] and len(p["same"]) == 2 and p["bytes"] == 0
    d = rs.device_detail("player")
    assert d["tracks"] == 2 and sorted(d["on"]) == ids and {c["p"] for c in d["contents"]} == {"A/B/01 one.mp3", "A/B/02 two.mp3"}
    assert d["hearts"] == 0 and d["drift"]["n"] == 0 and d["clean"] == 0 and d["last_send"]


def test_playlist_state_send_and_remove(rig):
    rs, src, m6 = rig
    assert rs.player_playlist_states()["Kids"] == {"state": "none", "missing": 2}
    code, _ = rs.start_player_send(rs.pl.tracks_of("Kids"), {"Kids": rs.pl.tracks_of("Kids")})
    assert code == 200
    wait(rs)
    assert (m6 / "Playlists/Kids.m3u").read_bytes() == b"\\A\\B\\02 two.mp3\r\n\\A\\B\\01 one.mp3\r\n"
    assert rs.player_playlist_states()["Kids"] == {"state": "current", "missing": 0}
    code, _ = rs.start_player_remove(["A/B/01 one.mp3"])
    wait(rs)
    assert rs.job["removed"] == 1 and not (m6 / "A/B/01 one.mp3").exists() and (m6 / "A/B/02 two.mp3").exists()
    assert rs.player_playlist_states()["Kids"] == {"state": "stale", "missing": 1}
    rs.m6player.remove_playlist(m6, "Kids")
    assert not (m6 / "Playlists/Kids.m3u").exists()


def test_remove_only_touches_files_rune_wrote(rig):
    rs, src, m6 = rig
    (m6 / "other.mp3").write_bytes(b"x")
    rs.start_player_remove(["other.mp3", "../outside.mp3", "MUSIC.LIB"])
    wait(rs)
    assert (m6 / "other.mp3").exists() and (m6 / "MUSIC.LIB").exists() and rs.job["removed"] == 0


def test_clean_action_and_too_big(rig, monkeypatch):
    rs, src, m6 = rig
    (m6 / "Test song 1.x.mp3").write_bytes(b"demo")
    assert rs.device_detail("player")["clean"] == 1
    assert rs.device_action("player", "clean") == {"removed": 1}
    assert not (m6 / "Test song 1.x.mp3").exists() and (m6 / "MUSIC.LIB").exists()
    monkeypatch.setattr(rs.m6player.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000, "total": 5000})())
    code, body = rs.start_player_send(sorted(rs.index))
    assert code == 400 and "not enough room" in body["error"] and not (m6 / "A").exists()


def test_unknown_action_is_an_error(rig):
    rs, *_ = rig
    with pytest.raises(ValueError):
        rs.device_action("player", "hearts")
