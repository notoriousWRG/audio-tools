"""rune-sync tag writer (#64): dry run, journal, undo, changed-file refusal, multi-value genre, audio untouched."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import tagwrite  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg to make test audio")

FORMATS = {"flac": [], "m4a": ["-c:a", "alac"], "mp3": [], "opus": ["-c:a", "libopus"]}


def make(root, ext):
    p = root / f"song.{ext}"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=1", *FORMATS[ext], str(p)], check=True)
    return p


@pytest.fixture(params=list(FORMATS))
def lib(request, tmp_path):
    make(tmp_path, request.param)
    return tmp_path, f"song.{request.param}", tmp_path / "journal.jsonl"


def run(root, rel, journal, apply=True, **fields):
    edits = tagwrite.plan_edits(root, [{"file": rel, **fields}])
    return tagwrite.write_tags(root, edits, apply=apply, journal=journal)


def test_dry_run_changes_nothing(lib):
    root, rel, j = lib
    before = (root / rel).read_bytes()
    r = run(root, rel, j, apply=False, title="New", genre=["Rock", "Pop"])
    assert r[0]["status"] == "planned" and len(r[0]["changes"]) == 2
    assert (root / rel).read_bytes() == before and not j.exists()


def test_write_multi_genre_and_audio_untouched(lib):
    root, rel, j = lib
    a0 = tagwrite.audio_hash(root / rel)
    r = run(root, rel, j, title="New", artist="Band", album="LP", albumartist="Band", track="3", disc="1", year="1999",
            genre=["Rock", "Pop"])
    assert r[0]["status"] == "written"
    t = tagwrite.read_tags(root / rel)
    assert t["genre"] == ["Rock", "Pop"] and t["title"] == ["New"] and t["track"] == ["3"]
    assert t["year"] == ["1999"] and t["albumartist"] == ["Band"]
    assert tagwrite.audio_hash(root / rel) == a0


def test_track_keeps_total(lib):
    root, rel, j = lib
    run(root, rel, j, track="3/12")
    run(root, rel, j, track="5")
    assert tagwrite.read_tags(root / rel)["track"] == ["5/12"]


def test_journal_and_undo_roundtrip(lib):
    root, rel, j = lib
    run(root, rel, j, title="One", genre=["Rock"])
    run(root, rel, j, title="Two", genre=["Rock", "Pop"])
    rows = [r for r in tagwrite.read_journal(j) if r["status"] == "pending"]
    assert {"file", "field", "old", "new", "ts", "batch"} <= set(rows[0])
    assert [b[1] for b in tagwrite.batches(j)] == [2, 2]
    # dry-run undo writes nothing
    tagwrite.undo(root, "last", apply=False, journal=j)
    assert tagwrite.read_tags(root / rel)["title"] == ["Two"]
    b, res = tagwrite.undo(root, "last", apply=True, journal=j)
    assert res[0]["status"] == "written"
    t = tagwrite.read_tags(root / rel)
    assert t["title"] == ["One"] and t["genre"] == ["Rock"]
    b2, _ = tagwrite.undo(root, "last", apply=True, journal=j)       # the older batch next, not the same one twice
    assert b2 != b
    t = tagwrite.read_tags(root / rel)
    assert t["title"] == [] and t["genre"] == []
    with pytest.raises(tagwrite.TagError):
        tagwrite.undo(root, "last", apply=True, journal=j)


def test_refuses_file_changed_since_read(lib):
    root, rel, j = lib
    edits = tagwrite.plan_edits(root, [{"file": rel, "title": "Mine"}])
    run(root, rel, j, title="Other tool")                 # someone else edits in between
    r = tagwrite.write_tags(root, edits, apply=True, journal=j)
    assert r[0]["status"] == "refused"
    assert tagwrite.read_tags(root / rel)["title"] == ["Other tool"]


def test_refuses_when_value_changed_even_without_fingerprint(lib):
    root, rel, j = lib
    run(root, rel, j, title="A")
    r = tagwrite.write_tags(root, [{"file": rel, "field": "title", "value": "B", "expect_old": ["stale"]}], apply=True, journal=j)
    assert r[0]["status"] == "refused" and tagwrite.read_tags(root / rel)["title"] == ["A"]


def test_undo_refuses_if_edited_since(lib):
    root, rel, j = lib
    run(root, rel, j, title="One")
    run(root, rel, j, title="Mine")
    _, res = tagwrite.undo(root, "last", apply=True, journal=j)       # undoes "Mine"
    run(root, rel, j, title="Newer")
    batch = [b for b in tagwrite.batches(j)][0][0]                    # the very first batch: title -> One
    _, res = tagwrite.undo(root, batch, apply=True, journal=j)
    assert res[0]["status"] == "refused" and tagwrite.read_tags(root / rel)["title"] == ["Newer"]


def test_unchanged_is_not_journaled(lib):
    root, rel, j = lib
    run(root, rel, j, title="Same")
    n = len(tagwrite.read_journal(j))
    r = run(root, rel, j, title="Same")
    assert r[0]["status"] == "unchanged" and len(tagwrite.read_journal(j)) == n


def test_bad_inputs_are_reported_not_raised(tmp_path):
    j = tmp_path / "j.jsonl"
    (tmp_path / "x.flac").write_bytes(b"not audio")
    r = tagwrite.write_tags(tmp_path, [{"file": "x.flac", "field": "title", "value": "a"},
                                       {"file": "gone.flac", "field": "title", "value": "a"}], apply=True, journal=j)
    assert [x["status"] for x in r] == ["error", "error"] and not j.exists()
    with pytest.raises(tagwrite.TagError):
        tagwrite._norm_value("title", ["a", "b"])


def test_cli_dry_run_then_apply(lib, capsys):
    root, rel, j = lib
    args = ["--src", str(root), "--journal", str(j), rel, "--genre", "Jazz", "--genre", "Soul"]
    assert tagwrite.main(args) == 0
    assert tagwrite.read_tags(root / rel)["genre"] == [] and "dry run" in capsys.readouterr().out
    assert tagwrite.main(args + ["--apply"]) == 0
    assert tagwrite.read_tags(root / rel)["genre"] == ["Jazz", "Soul"]
    assert tagwrite.main(["--src", str(root), "--journal", str(j), "--undo", "--apply"]) == 0
    assert tagwrite.read_tags(root / rel)["genre"] == []


def test_backup_dir_copies_original_and_bulk_requires_it(lib, tmp_path_factory):
    root, rel, j = lib
    orig = (root / rel).read_bytes()
    bk = tmp_path_factory.mktemp("bk")
    edits = tagwrite.plan_edits(root, [{"file": rel, "title": "X"}])
    r = tagwrite.write_tags(root, edits, apply=True, journal=j, batch="b1", backup_dir=bk)
    assert r[0]["status"] == "written" and (bk / "b1" / rel).read_bytes() == orig
    many = [{"file": f"f{i}.flac", "field": "title", "value": "a"} for i in range(tagwrite.BULK + 1)]
    r = tagwrite.write_tags(root, many, apply=True, journal=j)
    assert {x["status"] for x in r} == {"refused"} and "backup" in r[0]["reason"]
