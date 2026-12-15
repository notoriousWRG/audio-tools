"""rune-sync import (#84): scan proposes tag fixes + destinations, apply copies/moves safely, undo puts it back."""
import json, shutil, subprocess, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import importer  # noqa: E402
import tagwrite  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg to make test audio")


def make(path, **tags):
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = [x for k, v in tags.items() for x in ("-metadata", f"{k}={v}")]
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.2", *meta, str(path)], check=True)


def test_scan_proposes_fixes_and_paths(tmp_path):
    src = tmp_path / "new" / "Some Band - First Record (2019)"
    make(src / "01 - Opener.flac")                      # no tags at all
    make(src / "02 - Second: Part 1.flac", title="Second: Part 1")
    plan = importer.scan(tmp_path / "new")
    (a,) = plan["albums"]
    assert (a["artist"], a["album"], a["year"]) == ("Some Band", "First Record", 2019)
    t = {Path(x["src"]).name: x for x in a["tracks"]}
    assert t["01 - Opener.flac"]["dest"] == "Some Band/First Record/01 Opener.flac"
    assert t["01 - Opener.flac"]["changes"]["album"] == "First Record"
    assert t["02 - Second: Part 1.flac"]["dest"] == "Some Band/First Record/02 Second_ Part 1.flac"
    assert all(x["status"] == "new" for x in a["tracks"])
    assert any("cover" in i for i in a["issues"])


def test_reuses_library_spelling_and_flags_duplicates(tmp_path):
    index = {"The Band/Record/01 Opener.flac": {"tags": {"title": "Opener"}}}
    known = importer.Known(index)
    make(tmp_path / "new" / "Record" / "01 Opener.flac", artist="Band", albumartist="Band", album="record", title="Opener")
    make(tmp_path / "new" / "Record" / "02 Fresh.flac", artist="Band", albumartist="Band", album="record", title="Fresh")
    (a,) = importer.scan(tmp_path / "new", known)["albums"]
    assert a["artist"] == "The Band" and a["album"] == "Record" and a["status"] == "in library"
    assert [t["status"] for t in a["tracks"]] == ["exists", "new"]


def test_multi_disc_and_compilation(tmp_path):
    for d in (1, 2):
        make(tmp_path / "n" / "Box" / f"CD {d}" / "01 x.flac", album="Box", artist="A", albumartist="A", disc=d, title="x")
    make(tmp_path / "n2" / "Mix" / "01 a.flac", artist="One", album="Mix", title="a")
    make(tmp_path / "n2" / "Mix" / "02 b.flac", artist="Two", album="Mix", title="b")
    (box,) = importer.scan(tmp_path / "n")["albums"]
    assert box["multi_disc"] and {t["dest"] for t in box["tracks"]} == {"A/Box/CD 01/01 x.flac", "A/Box/CD 02/01 x.flac"}
    (mix,) = importer.scan(tmp_path / "n2")["albums"]
    assert mix["artist"] == "Various Artists"


def test_apply_move_writes_tags_and_undo(tmp_path):
    lib, jr, tj = tmp_path / "lib", tmp_path / "ij.jsonl", tmp_path / "tj.jsonl"
    lib.mkdir()
    src = tmp_path / "new" / "Some Band - Rec"
    make(src / "01 - One.flac")
    (src / "cover.jpg").write_bytes(b"jpg")
    plan = importer.scan(tmp_path / "new")
    r = importer.apply(plan, lib, journal=jr, tag_journal=tj)
    assert (r["done"], r["errors"]) == (1, [])
    dst = lib / "Some Band" / "Rec" / "01 One.flac"
    assert dst.is_file() and not (src / "01 - One.flac").exists()
    assert (lib / "Some Band" / "Rec" / "cover.jpg").is_file()
    assert not (tmp_path / "new" / "Some Band - Rec").exists()          # emptied source folder pruned
    tg = tagwrite.read_tags(dst)
    assert tg["album"] == ["Rec"] and tg["albumartist"] == ["Some Band"] and tg["title"] == ["One"] and tg["track"][0].lstrip("0") == "1"
    b, res = importer.undo(lib, journal=jr, apply_=True)
    assert (src / "01 - One.flac").is_file() and not dst.exists()


def test_copy_mode_keeps_source_and_never_overwrites(tmp_path):
    lib, jr, tj = tmp_path / "lib", tmp_path / "ij.jsonl", tmp_path / "tj.jsonl"
    make(tmp_path / "new" / "X - Y" / "01 - Z.flac")
    plan = importer.scan(tmp_path / "new")
    importer.apply(plan, lib, move=False, journal=jr, tag_journal=tj)
    assert (tmp_path / "new" / "X - Y" / "01 - Z.flac").is_file()
    r = importer.apply(plan, lib, move=False, journal=jr, tag_journal=tj)       # second run: destination now exists
    assert r["done"] == 0 and r["errors"]


def test_zeroed_download_holds_album_back_and_keeps_disc_folders(tmp_path):
    base = tmp_path / "new" / "Woody - The Asch Recordings, Vol. 1-4 [FLAC]"
    make(base / "CD1" / "1.01 - A.flac")
    make(base / "CD2" / "2.01 - B.flac")
    bad = base / "CD2" / "2.02 - C.flac"
    bad.write_bytes(b"\0" * 5000)                                  # torrent pre-allocated, never filled
    (a,) = importer.scan(tmp_path / "new")["albums"]
    assert a["album"] == "The Asch Recordings, Vol. 1-4" and a["multi_disc"]          # [FLAC] stripped
    assert a["status"] == "incomplete" and any("unreadable" in i for i in a["issues"])
    t = {Path(x["src"]).name: x for x in a["tracks"]}
    assert t["2.02 - C.flac"]["status"] == "error" and "unreadable" in t["2.02 - C.flac"]["note"]
    assert t["2.02 - C.flac"]["dest"].endswith("CD 02/02 C.flac")                   # disc taken from the folder / name
    lib = tmp_path / "lib"
    r = importer.apply(importer.scan(tmp_path / "new"), lib, albums=[a["key"]], journal=tmp_path / "j", tag_journal=tmp_path / "t")
    assert r["done"] == 0 and not lib.exists()                                       # even when asked for by key


def test_allow_partial_imports_readable_then_second_run_adds_rest(tmp_path):
    lib, jr, tj = tmp_path / "lib", tmp_path / "j", tmp_path / "t"
    base = tmp_path / "new" / "Band - Rec"
    make(base / "01 - A.flac")
    make(base / "02 - B.flac")
    (base / "03 - C.flac").write_bytes(b"\0" * 4000)
    known = lambda: importer.Known({}, None, lib)             # empty (stale) index: disk must still be consulted
    r = importer.apply(importer.scan(tmp_path / "new", known()), lib, journal=jr, tag_journal=tj)
    assert r["done"] == 0 and r["held"] == ["Band/Rec"] and not lib.exists()
    r = importer.apply(importer.scan(tmp_path / "new", known()), lib, allow_partial=True, journal=jr, tag_journal=tj)
    assert r["done"] == 2 and not r["errors"] and (lib / "Band/Rec/01 A.flac").is_file()
    assert (base / "03 - C.flac").is_file() and not (base / "01 - A.flac").exists()    # broken one stays for later
    make(base / "03 - C.flac")                                                         # download finished
    plan = importer.scan(tmp_path / "new", known())
    assert [t["status"] for t in plan["albums"][0]["tracks"]] == ["new"]               # only the missing one
    r = importer.apply(plan, lib, journal=jr, tag_journal=tj)
    assert r["done"] == 1 and (lib / "Band/Rec/03 C.flac").is_file() and not (tmp_path / "new" / "Band - Rec").exists()
