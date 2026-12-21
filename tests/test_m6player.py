"""rune-sync player.py: third-party MP3 player (M6) support. Pure helpers, clean, and a real send into a fake player folder."""
import shutil, subprocess, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import player  # noqa: E402

needs_ff = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


# ---------- pure ----------
def test_fat_safe_strips_illegal_and_caps():
    assert player.fat_safe('AC/DC: "Back in Black"?') == "AC_DC_ _Back in Black__"
    assert player.fat_safe("Song... ") == "Song"
    assert player.fat_safe("") == "_"
    assert len(player.fat_safe("x" * 300)) <= player.NAME_MAX


def test_device_rel_layout_and_collisions():
    t = {"title": "Intro", "artist": "A", "albumartist": "Band", "album": "Rec", "track": 1}
    assert player.device_rel(t, "x.flac") == "Band/Rec/01 Intro.mp3"
    assert player.device_rel({**t, "disc": 2}, "x.flac") == "Band/Rec/2-01 Intro.mp3"
    taken = {"Band/Rec/01 Intro.mp3"}
    assert player.device_rel(t, "x.flac", lambda p: p not in taken) == "Band/Rec/01 Intro (2).mp3"
    assert player.device_rel({}, "dir/My Song.flac") == "Unknown Artist/Unknown Album/My Song.mp3"


def test_m3u_is_backslash_absolute_crlf():
    s = player.m3u_text(["Band/Rec/01 Intro.mp3", "B/C/02 x.mp3"])
    assert s == "\\Band\\Rec\\01 Intro.mp3\r\n\\B\\C\\02 x.mp3\r\n"
    assert "/" not in s and s.count("\r\n") == 2 and "\n" not in s.replace("\r\n", "")


def test_dedupe_twins_keeps_best_source_in_order():
    r = ["A/B/01 x.m4a", "A/B/01 x.flac", "A/B/02 y.mp3", "A/C/01 x.m4a", "A/B/02 y.m4a"]
    assert player.dedupe_twins(r) == ["A/B/01 x.flac", "A/C/01 x.m4a", "A/B/02 y.m4a"]


def test_is_test_file():
    for n in ("T1 codecs", "T5 a root relative.m3u", "01 T4 nested.mp3", "T6 f sub bs dotdot crlf.m3u"):
        assert player.is_test_file(n), n
    for n in ("Test song 1.x.mp3", "Tom Waits", "T7 x.mp3", "MUSIC.LIB", "01 Intro.mp3", "Taylor"):
        assert not player.is_test_file(n), n


# ---------- clean ----------
def fake_player(tmp_path):
    root = tmp_path / "M6"
    root.mkdir()
    for n in ("MUSIC.LIB", "M3U.LIB", "AUDIBLE.LIB", "VIDEO.LIB"):
        (root / n).write_bytes(b"lib")
    (root / "System Volume Information").mkdir()
    (root / "System Volume Information" / "WPSettings.dat").write_bytes(b"x")
    for n in ("Test song 1.See You Again.mp3", "Test song 1.See You Again.lrc", "Test song 3.Shape Of You fr.mp3"):
        (root / n).write_bytes(b"demo")
    for rel in ("T1 codecs/T1 1 mp3.mp3", "T2 tags/T2 1 x.mp3", "T4 folders/Folder Artist/Folder Album/01 T4 nested.mp3",
                "T4 root file.mp3", "T5 a root relative.m3u", "T6 c root.m3u", "Playlists/T5 f sub.m3u", "Playlists/T6 g sub.m3u"):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"t")
    return root


def test_clean_removes_test_pack_and_factory_demos_only(tmp_path):
    root = fake_player(tmp_path)
    (root / "Playlists" / "Kids.m3u").write_bytes(b"mine")              # a real playlist must survive
    (root / "Band" / "Rec").mkdir(parents=True)
    (root / "Band" / "Rec" / "01 Intro.mp3").write_bytes(b"music")      # so must real music
    (root / "T1 codecs" / "notes.txt").write_bytes(b"keep me")          # unknown file inside a test folder: kept, reported
    dry = player.clean(root, apply=False, out=lambda *_: None)
    assert (root / "Test song 1.See You Again.mp3").exists() and not dry["files"] == []
    assert "T1 codecs/notes.txt" in dry["skipped"]
    player.clean(root, apply=True, out=lambda *_: None)
    left = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
    assert left == ["AUDIBLE.LIB", "Band/Rec/01 Intro.mp3", "M3U.LIB", "MUSIC.LIB", "Playlists/Kids.m3u",
                    "System Volume Information/WPSettings.dat", "T1 codecs/notes.txt", "VIDEO.LIB"]
    assert not (root / "T2 tags").exists() and not (root / "T4 folders").exists() and (root / "Playlists").is_dir()


def test_clean_leaves_firmware_files_even_when_named_like_tests(tmp_path):
    root = fake_player(tmp_path)
    player.clean(root, apply=True, out=lambda *_: None)
    assert all((root / n).exists() for n in ("MUSIC.LIB", "M3U.LIB", "System Volume Information/WPSettings.dat"))
    assert not list(root.glob("Test song*"))


# ---------- a real send ----------
def tone(path, **tags):
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = [x for k, v in tags.items() for x in ("-metadata", f"{k}={v}")]
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", *meta, str(path)], check=True)


@pytest.fixture
def lib(tmp_path):
    src = tmp_path / "lib"
    tone(src / "Band/Rec/01 Intro.flac", title="Intro", artist="Band", album="Rec", track="1", genre="Rock;Pop", date="2020")
    tone(src / "Band/Rec/02 Café: Ñandú.flac", title="Café: Ñandú", artist="Band", album="Rec", track="2")
    (src / "Band/Rec/01 Intro.lrc").write_text("[00:00.00]hi\n")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=600x600", "-frames:v", "1",
                    str(src / "Band/Rec/cover.jpg")], check=True)
    (src / "_playlists").mkdir()
    (src / "_playlists/Kids.m3u").write_text("../Band/Rec/02 Café: Ñandú.flac\n../Band/Rec/01 Intro.flac\n../Gone/x.flac\n", encoding="utf-8")
    return src


@needs_ff
def test_send_writes_mp3_tags_cover_lyrics_playlist_and_is_idempotent(lib, tmp_path):
    from mutagen.id3 import ID3
    root = fake_player(tmp_path)
    rels = player.expand(lib, ["Band"])
    assert rels == ["Band/Rec/01 Intro.flac", "Band/Rec/02 Café: Ñandú.flac"]
    pl, missing = player.master_playlist(lib, "Kids")
    assert len(pl) == 2 and missing == ["../Gone/x.flac"]
    log = []
    p = player.send(lib, root, rels, {"Kids": pl}, 128, apply=False, out=log.append)
    assert not (root / "Band").exists() and "dry run" in log[-1]          # dry run writes nothing
    p = player.send(lib, root, rels, {"Kids": pl}, 128, apply=True, out=lambda *_: None)
    assert p["done"] == 2 and not p["errors"]
    a, b = root / "Band/Rec/01 Intro.mp3", root / "Band/Rec/02 Café_ Ñandú.mp3"
    assert a.exists() and b.exists() and not list(root.rglob("*.part"))
    t = ID3(str(a))
    assert t.version == (2, 3, 0) and str(t["TIT2"]) == "Intro" and str(t["TCON"]) == "Rock" and t.getall("APIC")
    assert len(t.getall("APIC")[0].data) < 60_000 and t.getall("APIC")[0].mime == "image/jpeg"
    assert str(ID3(str(b))["TIT2"]) == "Café: Ñandú"                      # the tag keeps the real title; only the filename is FAT-safe
    assert (root / "Band/Rec/01 Intro.lrc").read_text() == "[00:00.00]hi\n"
    m3u = (root / "Playlists/Kids.m3u").read_bytes()
    assert m3u == "\\Band\\Rec\\02 Café_ Ñandú.mp3\r\n\\Band\\Rec\\01 Intro.mp3\r\n".encode()
    assert (root / "MUSIC.LIB").read_bytes() == b"lib"                    # firmware files untouched
    # second send: everything is the same, nothing is rewritten
    mt = a.stat().st_mtime_ns
    p2 = player.send(lib, root, rels, {"Kids": pl}, 128, apply=True, out=lambda *_: None)
    assert p2["done"] == 0 and a.stat().st_mtime_ns == mt
    ours, foreign = player.listing(root)
    assert len(ours) == 2 and not any(f.startswith("Band") for f in foreign)
    assert "Test song 1.See You Again.mp3" in foreign                      # the factory demo files are "other"


@needs_ff
def test_send_changed_tags_are_rewritten_and_foreign_files_never_overwritten(lib, tmp_path):
    from mutagen.flac import FLAC
    root = fake_player(tmp_path)
    (root / "Band/Rec").mkdir(parents=True)
    (root / "Band/Rec/01 Intro.mp3").write_bytes(b"someone elses")       # same path, not ours
    rels = ["Band/Rec/01 Intro.flac"]
    player.send(lib, root, rels, {}, 128, apply=True, out=lambda *_: None)
    assert (root / "Band/Rec/01 Intro.mp3").read_bytes() == b"someone elses"
    assert (root / "Band/Rec/01 Intro (2).mp3").stat().st_size > 1000
    f = FLAC(str(lib / rels[0]))
    f["title"] = "Intro (remaster)"
    f.save()
    p = player.send(lib, root, rels, {}, 128, apply=True, out=lambda *_: None)
    assert p["tracks"][0]["state"] == "changed" and p["done"] == 1
    assert (root / "Band/Rec/01 Intro (2).mp3").exists()                  # same device path as before


@needs_ff
def test_send_refuses_when_it_does_not_fit(lib, tmp_path, monkeypatch):
    root = fake_player(tmp_path)
    monkeypatch.setattr(player.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000})())
    with pytest.raises(ValueError, match="does not fit"):
        player.send(lib, root, ["Band/Rec/01 Intro.flac"], {}, 128, apply=True, out=lambda *_: None)
    assert not (root / "Band").exists()


def test_expand_rejects_outside_and_missing(lib):
    with pytest.raises(ValueError, match="outside"):
        player.expand(lib, ["../.."])
    with pytest.raises(ValueError, match="not found"):
        player.expand(lib, ["Nobody"])
