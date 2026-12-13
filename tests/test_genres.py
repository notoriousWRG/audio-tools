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


# ---- editor (#81)
def test_set_entries_levels_validate_and_order(data):
    idx = {"B/Al/01 a.flac": tr("B", ["Rock"]), "A/Al/01 a.flac": tr("A", ["Rock"])}
    genres.set_entries({"B": ["rock"], "a": ["folk", "country"]}, {"B/Al": ["pop"]}, {"A/Al/01 a.flac": ["rock"]}, idx)
    d = json.loads(data.read_text())
    assert list(d) == ["vocabulary", "map", "artists", "albums", "tracks"]          # key order stable
    assert list(d["artists"]) == ["a", "B"]                                          # sorted like the file
    assert d["albums"] == {"B/Al": ["pop"]} and d["tracks"] == {"A/Al/01 a.flac": ["rock"]}
    with pytest.raises(ValueError):
        genres.set_entries(albums={"B/Al": ["polka"]})
    with pytest.raises(ValueError):
        genres.set_entries(tracks={"B/Al/nope.flac": ["rock"]}, index=idx)          # typo'd path
    with pytest.raises(ValueError):
        genres.set_entries(albums={"B/Nope": ["rock"]}, index=idx)
    genres.set_entries(artists={"A": []}, albums={"B/Al": []})                       # [] removes; spelling-insensitive
    d = json.loads(data.read_text())
    assert list(d["artists"]) == ["B"] and d["albums"] == {}
    assert genres.resolve("A/Al/01 a.flac", idx["A/Al/01 a.flac"]) == ["rock"]       # the track pin still wins


def test_unchanged_save_keeps_file_bytes(data):
    genres.accept({"Z": ["rock"]})
    before = data.read_text()
    genres.accept({"Z": ["rock"]})
    assert data.read_text() == before


def test_vocab_add_and_rename(data):
    assert genres.vocab_add("  Polka ") == "polka"
    assert genres.vocabulary()[-1] == "polka"
    with pytest.raises(ValueError):
        genres.vocab_add("polka")
    with pytest.raises(ValueError):
        genres.vocab_add("")
    genres.accept({"A": ["polka", "folk"]})
    assert genres.vocab_rename("polka", "Oompah") == "oompah"
    d = json.loads(data.read_text())
    assert "polka" not in d["vocabulary"] and d["artists"]["A"] == ["oompah", "folk"]
    genres.vocab_rename("oompah", "folk")                                            # merge into an existing one
    d = json.loads(data.read_text())
    assert d["artists"]["A"] == ["folk"] and d["vocabulary"].count("folk") == 1
    with pytest.raises(ValueError):
        genres.vocab_rename("nope", "x")


def test_usage_pinned_and_preview(data):
    idx = {"A/Al/01.flac": tr("A", ["Rock"]), "A/Al/02.flac": tr("A", ["Rock"]), "C/Al/01.flac": tr("C", []),
           "A/Al/03.wav": tr("A", [])}
    cleanup.rebuild(idx)
    u = genres.usage(idx)
    assert u["genres"] == {"rock": 2} and u["none"] == 2
    assert [a["artist"] for a in u["artists_none"]] == ["A", "C"] or [a["artist"] for a in u["artists_none"]] == ["C", "A"]
    genres.set_entries({"A": ["folk", "country"]}, tracks={"A/Al/02.flac": ["rock"]})
    p = genres.pinned("a")
    assert p["artist"] == ["folk", "country"] and p["tracks"] == {"A/Al/02.flac": ["rock"]}
    assert genres.pinned("zzz")["artist"] is None
    ch = genres.preview(idx, None, artists=["A"])
    assert [c["file"] for c in ch] == ["A/Al/01.flac"]                               # 02 stays rock, wav has no container
    assert ch[0]["genre"] == ["Folk", "Country"] and ch[0]["have"] == ["Rock"]
    assert genres.preview(idx, None, albums={"C/Al"}) == []                          # C resolves to nothing: left alone


@pytest.fixture
def server(data, monkeypatch):
    import threading
    from http.server import ThreadingHTTPServer
    import runesync
    idx = {"A/Al/01 a.flac": tr("A", ["Rock"])}
    monkeypatch.setattr(runesync, "index", idx)
    monkeypatch.setattr(runesync, "canon", {})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), runesync.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def call(base, path, body=None):
    import urllib.request, urllib.error
    req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_http_endpoints(server, data):
    st, r = call(server, "/api/genres/accept", {"artists": {"A": ["folk", "country"]}, "tracks": {"A/Al/01 a.flac": ["pop"]}})
    assert st == 200 and r["ok"] and r["n"] == 2
    st, r = call(server, "/api/genres/accept", {"albums": {"A/Nope": ["rock"]}})
    assert st == 400 and "not in the library" in r["error"]
    st, r = call(server, "/api/genres/accept", {"artists": {"A": ["polka"]}})
    assert st == 400
    st, r = call(server, "/api/genres/vocab", {"add": "Polka"})
    assert st == 200 and r["genre"] == "polka" and "polka" in r["vocabulary"]
    assert call(server, "/api/genres/vocab", {"add": "polka"})[0] == 400
    st, r = call(server, "/api/genres/vocab", {"rename": {"from": "polka", "to": "oompah"}})
    assert st == 200 and "oompah" in r["vocabulary"]
    st, r = call(server, "/api/genres?artist=A")
    assert r["artist"] == ["folk", "country"] and r["tracks"] == {"A/Al/01 a.flac": ["pop"]} and r["usage"]["genres"]
    st, r = call(server, "/api/genres/preview", {"tracks": ["A/Al/01 a.flac"]})
    assert st == 200 and r["n"] == 1 and r["files"][0]["genre"] == ["Pop"]
    before = data.read_text()
    call(server, "/api/genres/preview", {"artists": ["A"]})
    assert data.read_text() == before                                                 # preview writes nothing
