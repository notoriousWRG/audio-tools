"""rune fix covers: confident MusicBrainz matches only, dry run writes nothing, never overwrites, undo."""
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import coverfix  # noqa: E402


def png(w, h):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IEND", b"")


def rel(mbid, title, artist, score=100, rg="rg1"):
    return {"mbid": mbid, "title": title, "artist": artist, "score": score, "rg_mbid": rg, "year": "1999"}


def idx(folder, artist, album):
    return {folder + "/01 a.flac": {"dur": 1, "codec": "flac", "br": 0, "tags": {"title": "a", "artist": artist, "albumartist": artist, "album": album, "track": 1}}}


def test_confident_match_and_fetch():
    got = coverfix.find_cover("Band", "Alb (Deluxe Edition)", lambda *a: [rel("r1", "Alb", "Band")], lambda r: (png(600, 600), "http://x/front"))
    assert got["release"] == "r1" and got["px"] == (600, 600)


def test_skips_wrong_title_artist_low_score_and_no_cover():
    fet = lambda r: (png(600, 600), "u")  # noqa: E731
    assert "skip" in coverfix.find_cover("Band", "Alb", lambda *a: [rel("r", "Other", "Band")], fet)
    assert "skip" in coverfix.find_cover("Band", "Alb", lambda *a: [rel("r", "Alb", "Someone Else")], fet)
    assert "skip" in coverfix.find_cover("Band", "Alb", lambda *a: [rel("r", "Alb", "Band", score=70)], fet)
    assert "skip" in coverfix.find_cover("Band", "Alb", lambda *a: [rel("r", "Alb", "Band")], lambda r: (None, None))
    assert "skip" in coverfix.find_cover("Band", "Alb", lambda *a: [rel("r", "Alb", "Band")], lambda r: (b"<html>", "u"))


def test_lowres_needs_a_bigger_image():
    s, f = (lambda *a: [rel("r", "Alb", "Band")]), (lambda r: (png(400, 400), "u"))
    assert "skip" in coverfix.find_cover("Band", "Alb", s, f, need_over=500)
    assert "data" in coverfix.find_cover("Band", "Alb", s, f, need_over=300)


def test_dry_run_writes_nothing_apply_writes_never_overwrites_and_undo(tmp_path):
    src, journal = tmp_path / "music", tmp_path / "j.jsonl"
    for d in ("Band/Alb", "Band/Has"):
        (src / d).mkdir(parents=True)
    (src / "Band/Has/cover.png").write_bytes(b"mine")
    index = {**idx("Band/Alb", "Band", "Alb")}
    entries = coverfix.plan(index, None, src, searcher=lambda *a: [rel("r1", "Alb", "Band")], fetcher=lambda r: (png(600, 600), "http://x"))
    assert [e["folder"] for e in entries] == ["Band/Alb"] and "data" in entries[0]
    assert not (src / "Band/Alb/cover.png").exists()                     # planning alone writes nothing
    assert "dry run" in coverfix.format_plan(entries)
    res = coverfix.apply(entries, src, journal)
    assert res[0]["status"] == "written" and (src / "Band/Alb/cover.png").read_bytes() == png(600, 600)
    assert coverfix.apply(entries, src, journal)[0]["status"] == "exists"  # second run does not overwrite
    # now it has a cover: nothing left to fix
    assert coverfix.plan(index, None, src, searcher=lambda *a: [], fetcher=None) == []
    (src / "Band/Has/cover.png").write_bytes(b"mine")
    batch, r = coverfix.undo(src, journal)
    assert r[0]["status"] == "removed" and not (src / "Band/Alb/cover.png").exists()
    assert (src / "Band/Has/cover.png").read_bytes() == b"mine"          # untouched


def test_undo_leaves_a_file_you_changed(tmp_path):
    src, journal = tmp_path / "m", tmp_path / "j.jsonl"
    (src / "A/B").mkdir(parents=True)
    e = [{"folder": "A/B", "kind": "missing", "data": png(10, 10), "release": "r", "url": "u"}]
    coverfix.apply(e, src, journal)
    (src / "A/B/cover.png").write_bytes(b"edited")
    assert coverfix.undo(src, journal)[1][0]["status"].startswith("changed")
    assert (src / "A/B/cover.png").read_bytes() == b"edited"
