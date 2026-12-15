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


# ---------- #66 titlecheck, #67 tracknumbers, #72 namecheck, #76 rulecheck ----------
import cleanup, namecheck, rulecheck, titlecheck, tracknumbers  # noqa: E402


def test_titlecheck_junk_feat_prefix_and_lone_casing_outlier():
    alb = [t(f"A/Alb/0{i} s{i}.mp3", f"Song {i}", "A", "Alb", track=i) for i in range(1, 5)]
    alb += [t("A/Alb/05 x.mp3", "Rat (Official Video)", "A", "Alb", track=5), t("A/Alb/06 y.mp3", "Pink feat. Z", "A", "Alb", track=6),
            t("A/Alb/07 z.mp3", "Blue (Ft. Q) - 2011 Remaster", "A", "Alb", track=7), t("A/Alb/08 w.mp3", "LOUD AND PROUD", "A", "Alb", track=8),
            t("A/Alb/09 v.mp3", "09 - Numbered", "A", "Alb [Explicit]", track=9), t("A/Alb/10 u.mp3", "Gold (Album Version (Explicit))", "A", "Alb [Explicit]", track=10)]
    rep = titlecheck.report(idx(*alb))
    by = {i["what"]: i for i in rep["items"]}
    assert by["title 'Rat (Official Video)'"]["suggest"] == "'Rat'"
    assert by["title 'Pink feat. Z'"]["suggest"] == "'Pink (feat. Z)'"
    assert by["title 'Blue (Ft. Q) - 2011 Remaster'"]["suggest"] == "'Blue (feat. Q)'"
    assert by["title 'LOUD AND PROUD'"]["reasons"] == ["casing"] and by["title 'LOUD AND PROUD'"]["suggest"] == "'Loud and Proud'"
    assert by["title '09 - Numbered'"]["reasons"] == ["numprefix"] and by["title 'Gold (Album Version (Explicit))'"]["suggest"] == "'Gold'"
    assert any(i["what"].startswith("album 'Alb [Explicit]'") and i["suggest"] == "'Alb'" for i in rep["items"])
    assert all("Song" not in i["what"] for i in rep["items"])                      # clean titles are left alone
    assert "bin/rune tags" in by["title 'Rat (Official Video)'"]["fix"] and titlecheck.format_text(rep)


def test_titlecheck_leaves_a_whole_album_in_one_style_and_leetspeak_alone():
    shout = [t(f"B/Loud/0{i} s.mp3", f"SONG NUMBER {i}", "B", "Loud", track=i) for i in range(1, 6)]
    mixed = [t(f"C/Q/0{i} s.mp3", f"Song {i}", "C", "Q", track=i) for i in range(1, 6)] + [t("C/Q/06 l.mp3", "H3@RT$ W3RE M3@NT", "C", "Q", track=6)]
    assert titlecheck.report(idx(*shout, *mixed))["items"] == []


def test_tracknumbers_from_filename_zero_pad_and_order():
    def nt(rel):
        r, i = t(rel, "x", "A", rel.split("/")[1], track=0)
        return r, i
    index = idx(nt("A/One/01 - First.mp3"), nt("A/One/02 - Second.mp3"),             # names carry the numbers
                nt("A/Two/00 01 Alpha.mp3"), nt("A/Two/00 02 Beta.mp3"),             # a '00 ' pad in front of the real number
                nt("A/Three/Bee.wav"), nt("A/Three/Ay.wav"),                         # nothing to go on: file order
                t("A/Four/01 ok.mp3", "ok", "A", "Four", track=1))                   # already numbered: ignored
    rep = tracknumbers.report(index)
    by = {i["where"]: i for i in rep["items"]}
    assert set(by) == {"A/One", "A/Two", "A/Three"} and by["A/One"]["kind"] == "filename" and by["A/Three"]["kind"] == "order"
    assert [c["track"] for c in by["A/Two"]["changes"]] == [1, 2]
    assert [(c["file"], c["track"]) for c in by["A/Three"]["changes"]] == [("A/Three/Ay.wav", 1), ("A/Three/Bee.wav", 2)]


def test_namecheck_unsafe_odd_and_folder_vs_tags():
    index = idx(t("Art/Alb/01 What?.mp3", "What?", "Art", "Alb"),
                t("Art/Alb/NUL.mp3", "x", "Art", "Alb"),
                t("Art/Alb/03 two  spaces.mp3", "x", "Art", "Alb"),
                t("Art/Alb/04 ends.mp3 ", "x", "Art", "Alb"),
                t("Other/Wrong/01 a.mp3", "a", "Someone", "Right"),
                t("Compilations/Hits/01 a.mp3", "a", "X", "Hits", aa="Various Artists"),
                t("The Band/Deluxe (2010)/01 a.mp3", "a", "Band", "Deluxe [Explicit]"))
    rep = namecheck.report(index)
    kinds = {(i["kind"], i["where"].split("/")[-1]) for i in rep["items"]}
    assert ("unsafe", "01 What?.mp3") in kinds and ("unsafe", "NUL.mp3") in kinds and ("odd", "03 two  spaces.mp3") in kinds
    assert ("unsafe", "04 ends.mp3 ") in kinds                                       # trailing space
    assert sum(i["kind"] == "mismatch" for i in rep["items"]) == 2                  # Other/Wrong; the VA folder, the (year)/edition folder and "The" pass
    assert namecheck.problems("ok name.mp3", True) == ([], [])


def test_rulecheck_finds_stale_rules(tmp_path):
    index = idx(t("A/Alb/01 One.mp3", "One", "A", "Alb"), t("A/Alb/02 Two.mp3", "Two", "A", "Alb"))
    (tmp_path / "have.jpg").write_bytes(b"x")
    rules = {"artist_aliases": {"A": "A", "Gone Band": "Gone"},
             "album_order": {"A/Alb": ["One", "Two", "Zzz"], "A/Old": ["x"], "A/Odd": ["x"]},
             "album_art": {"A/Alb": "have.jpg", "A/Nope": "have.jpg", "A/Alb/": "missing.jpg"}}
    rep = rulecheck.report(index, rules=rules, art_dir=tmp_path)
    got = {(i["kind"], i["where"].split(": ", 1)[1].split(" ->")[0]) for i in rep["items"]}
    assert got == {("alias", "'Gone Band'"), ("order", "A/Old"), ("order", "A/Odd"), ("order", "A/Alb"), ("art", "A/Nope"), ("art", "A/Alb")}
    assert rulecheck.report(index, rules={}, art_dir=tmp_path)["items"] == []


def test_registry_runs_everything():
    index = idx(t("A/Alb/01 s.mp3", "Rat (Official Video)", "A", "Alb"))
    out = scans.cli("all", index, library.canon_map(index))
    assert out.startswith("checks: duplicates 0") and "titles 1" in out and "######## rules" in out
    assert set(scans.report_all(index, library.canon_map(index))) == set(scans.KINDS) >= {"titles", "tracknumbers", "names", "rules"}
