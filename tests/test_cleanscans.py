"""Read-only cleanup scans: duplicate tracks (#69), duplicate/split albums (#70), album artists (#71)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import dupecheck, library, scans, scanutil as su  # noqa: E402


def t(rel, title, artist, album, aa=None, track=1, year=2000, dur=200.0, codec="mp3", br=320000):
    return rel, {"dur": dur, "codec": codec, "br": br, "tags": {"title": title, "artist": artist, "albumartist": artist if aa is None else aa,
                 "album": album, "track": track, "disc": 0, "year": year, "genre": []}}


def idx(*items):
    return dict(items)


def test_normalisers():
    assert su.album_key("Album (Deluxe Edition)") == su.album_key("ALBUM [Explicit]") == su.album_key("Album (Disc 2)") == "album"
    assert su.title_key("Song (feat. X)") == su.title_key("Song - 2011 Remaster") == "song"
    assert su.title_key("Song (Live)") != "song"
    assert su.primary_artist("A feat. B") == su.primary_artist("A; B") == su.primary_artist("A & B") == "a"


def test_duplicates_across_album_and_compilation_and_twins_ignored():
    fl = t("A/Alb/01 s.flac", "Song", "A", "Alb", dur=200, codec="flac", br=0)
    al = t("A/Alb/01 s.m4a", "Song", "A", "Alb", dur=200, codec="alac", br=0)
    cmp_ = t("Various/Hits/05 s.mp3", "Song (feat. Z)", "A", "Greatest Hits", aa="Various Artists", dur=201.5)
    other = t("A/Alb/02 o.flac", "Other", "A", "Alb", dur=100, codec="flac", br=0)
    far = t("B/B/01 s.mp3", "Song", "A", "Else", dur=260)      # same title, different length: not the same recording
    index = idx(fl, al, cmp_, other, far)
    rep = dupecheck.report(index, library.canon_map(index))
    assert rep["counts"] == {"songs_duplicated": 1, "extra_copies": 1}
    g = rep["groups"][0]
    assert [c["suggested"] for c in g["copies"]] == [True, False]
    assert g["copies"][0]["album"] == "Alb"          # original album over the compilation
    assert g["kind"] == "different albums"
    assert "Song" in dupecheck.format_text(rep)
