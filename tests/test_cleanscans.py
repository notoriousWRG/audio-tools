"""Read-only cleanup scans: duplicate tracks (#69), duplicate/split albums (#70), album artists (#71)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import albumartists, albumcheck, dupecheck, library, scans, scanutil as su  # noqa: E402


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


def test_edition_split_and_mixed_folder():
    rows = [t(f"A/Al/0{i} x{i}.mp3", f"x{i}", "A", "Al" if i < 3 else "Al (Deluxe)", track=i) for i in range(1, 5)]
    rows += [t(f"Col/Refugia/0{i} y{i}.flac", f"y{i}", a, alb, track=i, codec="flac", br=0) for i, (a, alb) in
             enumerate([("N", "Refugia"), ("C", "Plains"), ("C", "Plains"), ("H", "Gereg")], 1)]
    rows += [t(f"N/Refugia/01 z.mp3", "z", "N", "Refugia")]
    rows += [t(f"D/Disc/Disc 1/01 d.mp3", "d", "D", "Disc"), t(f"D/Disc/Disc 2/01 e.mp3", "e", "D", "Disc")]
    rep = albumcheck.report(idx(*rows))
    assert [e["variants"][0]["album"] for e in rep["editions"]] == ["Al"] and rep["editions"][0]["kind"] == "edition"
    assert [m["folder"] for m in rep["mixed"]] == ["Col/Refugia"]
    assert {g["album"] for g in rep["mixed"][0]["groups"]} == {"Refugia", "Plains", "Gereg"}
    assert [s["album"] for s in rep["split"]] == ["Refugia"]      # Disc 1 / Disc 2 sub-folders are NOT a split
    assert "Col/Refugia" in albumcheck.format_text(rep)


def test_album_artists():
    comp = [t(f"V/Comp/0{i}.mp3", f"s{i}", f"Artist{i}", "Comp", aa="", track=i) for i in range(1, 6)]
    feat = [t("M/Alb/01.mp3", "a", "Main", "Alb", aa=""), t("M/Alb/02.mp3", "b", "Main feat. Guest", "Alb", aa=""),
            t("M/Alb/03.mp3", "c", "Main", "Alb", aa="")]
    va = [t("W/Va/01.mp3", "a", "P", "Va", aa="Various"), t("W/Va/02.mp3", "b", "Q", "Va", aa="Various")]
    ok = [t("O/Ok/01.mp3", "a", "O", "Ok"), t("O/Ok/02.mp3", "b", "O", "Ok")]
    rep = albumartists.report(idx(*comp, *feat, *va, *ok))
    by = {a["album"]: a for a in rep["albums"]}
    assert set(by) == {"Comp", "Alb", "Va"}
    assert by["Comp"]["suggested"] == "Various Artists" and by["Va"]["suggested"] == "Various Artists"
    assert by["Alb"]["suggested"] == "Main" and by["Alb"]["kind"] == "features"
    assert by["Alb"]["fix"].startswith("bin/rune tags") and "--albumartist" in by["Alb"]["fix"]


def test_cli_json_and_no_mutation():
    index = idx(t("A/X/01.mp3", "s", "A", "X"))
    before = json.dumps(index, sort_keys=True)
    for k in scans.KINDS:
        assert json.loads(scans.cli(k, index, {}, as_json=True))["total"] == 1
        scans.cli(k, index, {})
    assert json.dumps(index, sort_keys=True) == before


def test_multidisc_tags_are_not_editions():
    rows = [t("D/Rec/01.mp3", "a", "D", "Rec (1)"), t("D/Rec/02.mp3", "b", "D", "Rec (2)"),
            t("W/B/01.mp3", "a", "W", "Blue (Disc 1)"), t("W/B/02.mp3", "b", "W", "Blue (Disc 2)")]
    rep = albumcheck.report(idx(*rows))
    assert rep["editions"] == [] and rep["mixed"] == []
