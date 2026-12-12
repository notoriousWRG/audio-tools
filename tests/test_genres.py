"""rune-sync genre normaliser (#77): raw tag mapping, resolution order, worklist, accept, tag dry-run list."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import cleanup  # noqa: E402
import genres  # noqa: E402
import library  # noqa: E402

DATA = {
    "vocabulary": ["rock", "folk", "country", "hip-hop", "pop"],
    "map": {"rock": ["rock"], "folk": ["folk"], "country": ["country"], "rap": ["hip-hop"], "hip-hop": ["hip-hop"],
            "pop, rock": ["rock"], "pop": ["pop"]},
    "artists": {}, "albums": {}, "tracks": {},
}


@pytest.fixture
def data(tmp_path, monkeypatch):
    f = tmp_path / "genres.json"
    f.write_text(json.dumps(DATA))
    monkeypatch.setattr(genres, "DATA", f)
    genres._cache["stamp"] = None
    return f


def tr(artist, genre, album="Al"):
    return {"tags": {"title": "T", "artist": artist, "albumartist": artist, "album": album, "genre": genre}}


def test_map_exact_and_compound(data):
    assert genres.map_raw("Pop, Rock") == (["rock"], [])
    assert genres.map_raw("Rap, Hip-Hop") == (["hip-hop"], [])      # pieces
    assert genres.map_raw("Rap / Acoustic") == (["hip-hop"], ["acoustic"])
    assert genres.map_raw("") == ([], [])


def test_resolution_order(data):
    info = tr("Nick Shoulders", ["Country"])
    rel = "Nick Shoulders/Al/01 a.flac"
    assert genres.resolve(rel, info) == ["country"]                 # file tags
    genres.accept({"nick shoulders": ["folk", "country"]})
    assert genres.resolve(rel, info) == ["folk", "country"]         # artist list (name matched loosely)
    d = json.loads(data.read_text())
    d["albums"] = {"Nick Shoulders/Al": ["rock"]}
    data.write_text(json.dumps(d))
    assert genres.resolve(rel, info) == ["rock"]                    # album override
    d["tracks"] = {rel: ["pop"]}
    data.write_text(json.dumps(d))
    import os; os.utime(data, ns=(10**18, 10**18 + 5))
    assert genres.resolve(rel, info) == ["pop"]                     # track override


def test_untagged_track_has_no_genre_but_exists(data):
    assert genres.resolve("X/Al/01 a.flac", tr("X", [])) == []


def test_worklist_sure_and_ambiguous(data):
    idx = {f"A/Al/0{i}.flac": tr("A", ["Rock"]) for i in range(3)}
    idx |= {"B/Al/01.flac": tr("B", ["Folk"]), "B/Al/02.flac": tr("B", ["Country"]), "C/Al/01.flac": tr("C", []),
            "Various Artists/Al/01.flac": tr("Various Artists", ["Rock"])}
    wl = {r["artist"]: r for r in genres.worklist(idx)}
    assert wl["A"]["sure"] and wl["A"]["suggested"] == ["rock"]
    assert not wl["B"]["sure"] and set(wl["B"]["suggested"]) == {"folk", "country"}
    assert wl["C"]["suggested"] == [] and not wl["C"]["sure"]
    assert not wl["Various Artists"]["sure"]                       # compilations are never auto-assigned
    genres.accept({"A": ["rock"]})
    assert "A" not in {r["artist"] for r in genres.worklist(idx)}


def test_accept_validates_vocabulary_and_can_clear(data):
    with pytest.raises(ValueError):
        genres.accept({"A": ["polka"]})
    genres.accept({"A": ["rock", "rock", "folk"]})
    assert json.loads(data.read_text())["artists"] == {"A": ["rock", "folk"]}
    genres.accept({"A": []})
    assert json.loads(data.read_text())["artists"] == {}


def test_library_and_tag_changes(data):
    idx = {"A/Al/01 a.flac": tr("A", ["Pop, Rock"]), "A/Al/02 b.flac": tr("A", ["Rock"]), "A/Al/03.wav": tr("A", [])}
    genres.accept({"A": ["rock", "pop"]})
    cleanup.rebuild(idx)
    lib = {t["id"]: t["genres"] for t in library.library(idx)}
    assert lib["A/Al/01 a.flac"] == ["rock", "pop"]
    ch = genres.tag_changes(idx)
    assert {c["file"] for c in ch} == {"A/Al/01 a.flac", "A/Al/02 b.flac"}      # wav has no tag container
    assert ch[0]["genre"] == ["Rock", "Pop"]


def test_shipped_map_only_uses_vocabulary():
    d = json.loads((Path(__file__).resolve().parent.parent / "rune-sync" / "data" / "genres.json").read_text())
    vocab = set(d["vocabulary"])
    assert 10 <= len(vocab) <= 20
    assert all(set(g) <= vocab for g in d["map"].values())
    assert all(set(g) <= vocab for g in d["artists"].values())
