"""rune-sync missing-metadata report (#65): which fields count as missing, grouping, cover detection, no-genre artists."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import library  # noqa: E402
import metacheck  # noqa: E402


def info(**tags):
    base = {"title": "T", "artist": "A", "albumartist": "A", "album": "Al", "track": 1, "disc": 0, "year": 2000, "genre": ["Rock"]}
    base.update(tags)
    return {"tags": base, "pic": True}


def test_parse_tags_genre_is_a_list():
    assert library.parse_tags({"GENRE": "Rock;Pop"})["genre"] == ["Rock", "Pop"]
    assert library.parse_tags({})["genre"] == []


def test_each_field_detected(tmp_path):
    idx = {"A/Al/01 a.flac": info(title="", artist="", album="", albumartist="", track=0, year=0, genre=[]) | {"pic": False}}
    assert metacheck.missing_fields("A/Al/01 a.flac", idx["A/Al/01 a.flac"], tmp_path) == list(metacheck.FIELDS)
    assert metacheck.missing_fields("A/Al/01 a.flac", info(), tmp_path) == []


def test_cover_from_folder_image_or_embedded(tmp_path):
    (tmp_path / "A" / "Al").mkdir(parents=True)
    (tmp_path / "A" / "Al" / "cover.jpg").write_bytes(b"x")
    nopic = info() | {"pic": False}
    assert metacheck.missing_fields("A/Al/01.flac", nopic, tmp_path) == []
    assert metacheck.missing_fields("B/Bl/01.flac", nopic, tmp_path) == ["cover"]
    assert metacheck.missing_fields("B/Bl/01.flac", info(), tmp_path) == []        # embedded picture counts


def test_report_groups_and_counts(tmp_path):
    idx = {"A/X/01.flac": info(genre=[]), "A/X/02.flac": info(genre=[]), "A/Y/01.flac": info(genre=[], year=0),
           "B/Z/01.flac": info()}
    r = metacheck.report(idx, tmp_path)
    assert r["total"] == 4 and r["with_gaps"] == 3
    assert r["counts"]["genre"] == 3 and r["counts"]["year"] == 1 and r["counts"]["title"] == 0
    assert [g["dir"] for g in r["groups"]["genre"]] == ["A/X", "A/Y"]       # biggest folder first
    assert r["groups"]["genre"][0]["tracks"] == ["A/X/01.flac", "A/X/02.flac"]
    text = metacheck.format_text(r, only=["genre"], tracks=True)
    assert "missing genre: 3 tracks in 2 folders" in text and "02.flac" in text and "missing year" not in text


def test_twins_reported_once(tmp_path):
    idx = {"A/X/01.flac": info(genre=[]), "A/X/01.m4a": info(genre=[])}
    r = metacheck.report(idx, tmp_path, canon={"A/X/01.flac": "A/X/01.flac", "A/X/01.m4a": "A/X/01.flac"})
    assert r["total"] == 1 and r["counts"]["genre"] == 1


def test_artists_without_genre():
    idx = {"A/X/01.flac": info(genre=[]), "A/X/02.flac": info(genre=["Rock"]),      # one genre is enough
           "B/Z/01.flac": info(albumartist="B", artist="B", genre=[]),
           "B/Z/02.flac": info(albumartist="B", artist="B", genre=[]),
           "C/Q/01.flac": info(albumartist="C", artist="C")}
    r = metacheck.artists_without_genre(idx)
    assert r == [{"artist": "B", "tracks": 2, "albums": 1}]


def test_report_is_read_only(tmp_path):
    (tmp_path / "A").mkdir()
    before = sorted(p.name for p in tmp_path.rglob("*"))
    metacheck.report({"A/01.flac": info(genre=[])}, tmp_path)
    assert sorted(p.name for p in tmp_path.rglob("*")) == before
