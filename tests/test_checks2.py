"""Library checks, second batch: cover art (#68), loudness (#73), file integrity (#74), playlist orphans (#75)."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import cleanup, covers, integrity, loudness, orphans, scans, scanutil as su  # noqa: E402

ff = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


@pytest.fixture(autouse=True)
def cache_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(su, "CACHE_DIR", tmp_path / "cache")


def ffm(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def song(src, rel, freq=440, secs=3, vol=1.0):
    p = src / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    ffm("-f", "lavfi", "-i", f"sine=frequency={freq}:duration={secs}", "-af", f"volume={vol}", str(p))
    return rel


def info(src, rel, **tags):
    p = src / rel
    st = p.stat()
    return {"dur": 3.0, "codec": "flac", "br": 0, "size": st.st_size, "mtime": int(st.st_mtime),
            "tags": {"title": Path(rel).stem, "artist": "A", "albumartist": "A", "album": Path(rel).parent.name, "track": 1, **tags}}


# ---------- #75 orphans ----------
def test_orphans_dead_entries_and_stale_matches(tmp_path):
    index = {"A/Alb/01 One.flac": {"tags": {"title": "One", "artist": "A", "album": "Alb"}},
             "A/Alb/02 Two.flac": {"tags": {"title": "Two", "artist": "A", "album": "Alb"}},
             "B/Other/01 Solo.flac": {"tags": {"title": "Solo", "artist": "B", "album": "Other"}}}
    (tmp_path / "_playlists").mkdir()
    (tmp_path / "_playlists" / "Mix.m3u").write_text("../A/Alb/01 One.flac\n../Old/Moved/02 Two.flac\n../Gone/x/99 Nothing.flac\n")
    rep = orphans.report(index, {}, src=tmp_path, manual={"spotify:track:1": "A/Alb/01 One.flac", "spotify:track:2": "Missing/Path.flac"})
    by = {i["kind"]: i for i in rep["items"]}
    assert rep["counts"]["dead"] == 2 and rep["counts"]["stale-match"] == 1
    near = next(i for i in rep["items"] if "02 Two" in i["what"])
    assert "A/Alb/02 Two.flac" in near["suggest"]                       # same name found at its real home
    assert "remove the line" in next(i for i in rep["items"] if "Nothing" in i["what"])["suggest"]
    assert "Missing/Path.flac" in by["stale-match"]["what"]
    assert "unlisted" not in rep and rep["playlists"] == 1                              # songs in no playlist are not a finding
    assert orphans.format_text(rep)


# ---------- #68 covers ----------
@ff
def test_image_size_and_cover_report(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, "art_file", lambda d: None)
    for name, (w, h) in {"big.jpg": (800, 800), "small.png": (300, 300), "wide.jpg": (900, 600)}.items():
        ffm("-f", "lavfi", "-i", f"color=c=red:s={w}x{h}", "-frames:v", "1", str(tmp_path / name))
        assert covers.file_size_px(tmp_path / name) == (w, h)
    index = {}
    for d, img in (("Good", "big.jpg"), ("Low", "small.png"), ("Wide", "wide.jpg"), ("None", None)):
        rel = f"A/{d}/01 s.flac"
        index[rel] = {"dur": 3, "tags": {"title": "s", "artist": "A", "albumartist": "A", "album": d}}
        (tmp_path / "A" / d).mkdir(parents=True, exist_ok=True)
        if img:
            shutil.copy(tmp_path / img, tmp_path / "A" / d / ("cover" + Path(img).suffix))
    rep = covers.report(index, {}, src=tmp_path)
    got = {i["where"]: i["kind"] for i in rep["items"]}
    assert got == {"A/Low": "lowres", "A/Wide": "nonsquare", "A/None": "missing"}      # Good is fine


# ---------- #74 integrity ----------
@ff
def test_integrity_quick_and_deep(tmp_path):
    good = song(tmp_path, "A/Alb/01 good.flac", secs=3)
    cut = song(tmp_path, "A/Alb/02 cut.flac", secs=3)
    Path(tmp_path / cut).write_bytes(Path(tmp_path / cut).read_bytes()[:3000])          # truncated: header still claims the full length
    zero = "A/Alb/03 zero.flac"
    (tmp_path / zero).write_bytes(b"")
    junk = "A/Alb/04 junk.flac"
    (tmp_path / junk).write_bytes(b"not audio at all" * 50)
    stub = "A/Alb/05 stub.flac"
    index = {r: info(tmp_path, r) for r in (good, cut, zero, junk)}
    index[stub] = {**info(tmp_path, good), "dur": 0.2}
    rep = integrity.report(index, {}, src=tmp_path)                                   # quick: only what the index shows
    assert {i["where"]: i["kind"] for i in rep["items"]} == {zero: "empty", stub: "short"}
    assert "deep check" in rep["notes"][0]
    rep = integrity.report(index, {}, src=tmp_path, deep=True, jobs=2)
    kinds = {i["where"]: i["kind"] for i in rep["items"]}
    assert kinds[zero] == "empty" and kinds[junk] == "corrupt" and kinds[cut] in ("truncated", "corrupt") and good not in kinds
    again = integrity.report(index, {}, src=tmp_path)                                  # cached: shown without --deep, nothing re-decoded
    assert {i["where"] for i in again["items"]} == {i["where"] for i in rep["items"]} and not again["notes"]


# ---------- #73 loudness ----------
@ff
def test_loudness_scan_table_and_library_fields(tmp_path):
    loud = song(tmp_path, "A/Alb/01 loud.flac", vol=0.8)
    quiet = song(tmp_path, "A/Alb/02 quiet.flac", freq=330, vol=0.05)
    index = {r: info(tmp_path, r) for r in (loud, quiet)}
    assert loudness.scan(index, {}, tmp_path, jobs=2) == (2, 2)
    assert loudness.scan(index, {}, tmp_path) == (0, 0)                                # cached by size + mtime
    t = loudness.table(index, {})
    assert t[quiet]["gain"] > t[loud]["gain"] + 15                                    # the quiet one is lifted far more
    assert t[loud]["album_gain"] == t[quiet]["album_gain"]                            # one gain for the album as a whole
    assert abs(t[loud]["lufs"] + t[loud]["gain"] - loudness.REF) < 0.15
    rep = loudness.report(index, {}, src=tmp_path)
    assert any(i["kind"] == "mismatch" for i in rep["items"]) is False                # only 2 tracks: too few to call one an outlier
    assert rep["measured"] == 2 and "2 of 2" in rep["notes"][0]


def test_loudness_table_math_and_twins():
    cache = {"A/Alb/1.flac": {"stamp": [1, 1], "lufs": -12.0, "peak": -0.5}, "A/Alb/2.flac": {"stamp": [1, 1], "lufs": -12.0, "peak": -0.2},
             "A/Alb/3.flac": {"stamp": [1, 1], "lufs": -24.0, "peak": -6.0}}
    index = {r: {"dur": 100, "tags": {"album": "Alb", "artist": "A"}} for r in cache}
    index["A/Alb/1.m4a"] = {"dur": 100, "tags": {"album": "Alb", "artist": "A"}}
    t = loudness.table(index, {"A/Alb/1.m4a": "A/Alb/1.flac"}, cache)
    assert t["A/Alb/1.flac"]["gain"] == -6.0 and t["A/Alb/3.flac"]["gain"] == 6.0
    assert t["A/Alb/1.m4a"] == t["A/Alb/1.flac"]                                      # a twin shares its canonical copy's numbers
    assert -4.6 < t["A/Alb/1.flac"]["album_gain"] < -4.2                              # energy mean of -12, -12, -24 LUFS is about -13.6, so about -4.4 dB
    rep = loudness.report(index, {}, src=None, cache=cache)
    assert [(i["kind"], i["where"]) for i in rep["items"]] == [("mismatch", "A/Alb/3.flac")]      # the -24 LUFS track is 10 dB off its album


# ---------- wanted: playlist songs missing from the library ----------
def test_wanted_groups_missing_songs_by_artist_and_album(tmp_path):
    import csv
    import spotify
    hdr = ["Track URI", "Track Name", "Artist URI(s)", "Artist Name(s)", "Album URI", "Album Name", "Album Artist URI(s)", "Album Artist Name(s)",
           "Album Release Date", "Album Image URL", "Disc Number", "Track Number", "Track Duration (ms)"]

    def row(uri, title, artist, album, aa=None, year="2010"):
        return {"Track URI": uri, "Track Name": title, "Artist Name(s)": artist, "Album Name": album, "Album Artist Name(s)": aa or artist,
                "Album Release Date": year, "Track Duration (ms)": "200000"}
    data = tmp_path / "spotify"
    data.mkdir()
    for name, rows in {"mix_one": [row("u1", "Own It", "Band", "Record"), row("u2", "Want One", "Band", "Record"), row("u3", "Want Two", "Band", "Record"),
                                    row("u4", "Soundtrack Song", "Some Singer", "The Movie", aa="Various Artists")],
                       "mix_two": [row("u2", "Want One", "Band", "Record"), row("u5", "Lone Song", "New Artist", "Debut")]}.items():
        with open(data / f"{name}.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=hdr, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
    index = {"Band/Record/01 Own It.flac": {"dur": 200, "tags": {"title": "Own It", "artist": "Band", "albumartist": "Band", "album": "Record"}},
             "Band/Record/09 Other.flac": {"dur": 200, "tags": {"title": "Other", "artist": "Band", "albumartist": "Band", "album": "Record"}}}
    tr = spotify.Tracker(data, index)
    tr.status = {n: {"total": 0, "rows": [{"title": r["Track Name"], "artist": r["Artist Name(s)"], "album": r["Album Name"], "uri": r["Track URI"], "dur": 200,
                                          "rel": "Band/Record/01 Own It.flac" if r["Track Name"] == "Own It" else None} for r in spotify.read_csv(data / f"{n}.csv")]} for n in ("mix_one", "mix_two")}
    tr.manual = {}
    import wanted
    rep = wanted.report(index, {}, tracker=tr, data_dir=data)
    assert rep["missing_songs"] == 4                                             # Own It is in the library; Want One counted once
    by = {a["album"]: a for g in rep["artists"] for a in g["albums"]}
    assert by["Record"]["tracks"] == ["Want One", "Want Two"] and by["Record"]["playlists"] == ["mix_one", "mix_two"] and by["Record"]["owned_album"] == 2
    assert by["Debut"]["owned_artist"] == 0 and "new" in wanted.format_text(rep).lower() or "not in the library yet" in wanted.format_text(rep)
    assert [g["artist"] for g in rep["artists"]][-1] == "Various Artists"           # soundtracks and compilations come last
    assert rep["artists"][0]["artist"] == "Band" and rep["artists"][0]["missing"] == 2


def test_registry_has_all_twelve():
    assert set(scans.KINDS) >= {"covers", "integrity", "loudness", "orphans", "wanted", "titles", "names"} and len(scans.KINDS) == 12
