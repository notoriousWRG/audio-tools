"""Existing-folder handling: classify a finished rip and fold re-read tracks back in."""
import json
import shutil
import wave
from argparse import Namespace
from datetime import datetime
from types import SimpleNamespace

import pytest

from discrip import archive, cli_rip, redo, rip
from discrip.metadata.model import DiscInfo, TrackInfo

pytestmark = pytest.mark.skipif(not shutil.which("flac"), reason="flac not installed")

IDS = SimpleNamespace(freedb="d312af1f", musicbrainz="mb")


def make_flac(path, number):
    from mutagen.flac import FLAC
    from discrip import encode
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(44100)
        w.writeframes(bytes((number * i) % 256 for i in range(4000)))
    encode.encode(wav, path)
    wav.unlink()
    f = FLAC(path)
    f["TRACKNUMBER"] = str(number)
    f.save()


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "Disc 07"
    d.mkdir()
    statuses = {1: "verified", 2: "skipped", 3: "best-read", 4: "majority"}
    for n, st in statuses.items():
        if st != "skipped":
            make_flac(d / f"{n:02} - T{n}.flac", n)
    (d / "info.json").write_text(json.dumps({
        "ripped": "2026-11-21T08:03:55", "verify": "NOT VERIFIED: tracks 2,3", "disc_ids": {"freedb": "d312af1f"},
        "tracks": [{"track": n, "title": f"T{n}", "status": st} for n, st in statuses.items()]}))
    return d


def test_bad_tracks_are_skipped_and_best_read(folder):
    ex = redo.load(folder)
    assert ex.bad == [2, 3]
    assert ex.same_disc(IDS) and not ex.same_disc(SimpleNamespace(freedb="other"))
    assert any("track  2" in line for line in ex.describe())


def test_deleted_flac_counts_as_missing(folder):
    (folder / "01 - T1.flac").unlink()
    assert redo.load(folder).bad == [1, 2, 3]


def test_folder_without_info_json(tmp_path):
    (tmp_path / "x.txt").write_text("hi")
    ex = redo.load(tmp_path)
    assert ex.data is None and ex.bad == [] and not ex.same_disc(IDS)


def test_improves_only_on_better_reads():
    assert redo.improves("skipped", "verified") and redo.improves("best-read", "majority")
    assert redo.improves("skipped", "best-read")
    assert not redo.improves("best-read", "best-read") and not redo.improves("best-read", "skipped")


def test_update_info_refreshes_verdict(folder):
    info = DiscInfo(values={}, tracks=[TrackInfo(n, f"T{n}", "CD-Text", 0, 7) for n in range(1, 5)])
    ex = redo.load(folder)
    fixed = [rip.TrackResult(2, "", "aa", "bb", 10, "verified"), rip.TrackResult(3, "", "cc", "dd", 10, "majority")]
    redo.update_info(ex, fixed, info, datetime(2026, 12, 1))
    data = json.loads((folder / "info.json").read_text())
    assert data["verify"] == "double-read OK (majority on tracks 3,4)"
    assert [t["status"] for t in data["tracks"]] == ["verified", "verified", "majority", "majority"]
    assert data["reread"][0]["tracks"] == [2, 3]


def test_verify_label():
    assert archive.verify_label({1: "verified", 2: "verified"}) == "double-read OK"
    assert archive.verify_label({1: "imported"}) == "imported; PCM MD5 match"
    assert archive.verify_label({1: "verified", 2: "skipped", 3: "best-read"}) == "NOT VERIFIED: tracks 2,3"


def args(**kw):
    return Namespace(on_exists=None, yes=False, dry_run=False, **kw)


def test_free_folder_needs_no_decision(tmp_path):
    assert cli_rip._resolve_existing(args(), {}, IDS, tmp_path / "nope") == ("new", tmp_path / "nope")


@pytest.mark.parametrize("flag", ["all", "failed"])
def test_flag_chooses_without_prompting(folder, flag):
    a = args()
    a.on_exists = flag
    assert cli_rip._resolve_existing(a, {}, IDS, folder) == (flag, folder)


def test_failed_refused_for_a_different_disc(folder):
    a = args()
    a.on_exists = "failed"
    assert cli_rip._resolve_existing(a, {}, SimpleNamespace(freedb="other"), folder)[0] == "cancel"


def test_yes_without_flag_refuses(folder):
    a = args()
    a.yes = True
    assert cli_rip._resolve_existing(a, {}, IDS, folder)[0] == "cancel"


def test_interactive_choice_and_new_path(folder, tmp_path, monkeypatch):
    answers = iter(["path", "failed"])
    ask = lambda v: SimpleNamespace(ask=lambda: v)  # noqa: E731
    monkeypatch.setattr(cli_rip.questionary, "select", lambda *a, **k: ask(next(answers)))
    other = tmp_path / "elsewhere"
    monkeypatch.setattr(cli_rip.questionary, "path", lambda *a, **k: ask(str(other)))
    # a new, empty path ends the loop as a plain fresh rip
    assert cli_rip._resolve_existing(args(), {}, IDS, folder) == ("new", other)


def test_interactive_cancel_is_a_quit(folder, monkeypatch):
    monkeypatch.setattr(cli_rip.questionary, "select", lambda *a, **k: SimpleNamespace(ask=lambda: "cancel"))
    assert cli_rip._resolve_existing(args(), {}, IDS, folder)[0] == "quit"
