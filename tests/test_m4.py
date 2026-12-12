"""batch, verify and import without a drive."""
import argparse
import shutil
import subprocess
import wave
from pathlib import Path

import pytest

from discrip import cli, cli_rip, config, drive, importer, verify
from discrip.metadata import cache

needs_flac = pytest.mark.skipif(not shutil.which("flac"), reason="flac not installed")


def make_wav(path: Path, sectors: int, seed: int):
    import random
    random.seed(seed)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(44100)
        w.writeframes(bytes(random.randrange(256) for _ in range(sectors * 588 * 4)))


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.toml")
    cfg = dict(config.DEFAULTS, root=str(tmp_path / "lib"))
    monkeypatch.setattr(config, "load", lambda *a, **k: cfg)
    monkeypatch.setattr("discrip.deps.check", lambda *a: None)


def test_batch_two_disc_swaps(monkeypatch):
    calls, waits = [], []
    monkeypatch.setattr(cli_rip, "cmd_rip", lambda a: calls.append(a.disc) or (cache.save_last({"title": "Book", "disc": len(calls)}), 0)[1])
    monkeypatch.setattr(cli_rip, "wait_for_disc", lambda dev: waits.append(dev))
    monkeypatch.setattr(drive, "status", lambda d: drive.DriveStatus(d, "disc loaded"))
    args = cli.build_parser().parse_args(["batch", "--yes", "--max-discs", "3", "--disc", "7"])
    assert cli_rip.cmd_batch(args) == 0
    assert calls == [7, None, None]  # --disc only applies to the first disc
    assert len(waits) == 2           # two swaps


def test_batch_stops_on_failure_with_yes(monkeypatch):
    monkeypatch.setattr(cli_rip, "cmd_rip", lambda a: 1)
    monkeypatch.setattr(drive, "status", lambda d: drive.DriveStatus(d, "disc loaded"))
    args = cli.build_parser().parse_args(["batch", "--yes"])
    assert cli_rip.cmd_batch(args) == 1


@needs_flac
def test_verify_flags_corrupt_copy(tmp_path):
    wav = tmp_path / "a.wav"
    make_wav(wav, 200, 1)
    good = tmp_path / "lib" / "good.flac"
    good.parent.mkdir()
    subprocess.run(["flac", "-s", "-o", str(good), str(wav)], check=True)
    bad = tmp_path / "lib" / "bad.flac"
    data = bytearray(good.read_bytes())
    data[len(data) // 2] ^= 0xFF
    bad.write_bytes(data)
    total, problems = verify.verify_tree(tmp_path / "lib")
    assert total == 2 and [p.name for p, _ in problems] == ["bad.flac"]


@needs_flac
def test_import_reproduces_pcm_md5(tmp_path, capsys):
    src = tmp_path / "Story Time" / "Disc 2"
    src.mkdir(parents=True)
    for i, sec in enumerate([300, 450, 120], 1):
        make_wav(src / f"Track {i}.wav", sec, i)
    # one source as FLAC, in natural-sort order (Track 10 after Track 9 is covered by natural_key)
    subprocess.run(["flac", "-s", "-f", str(src / "Track 3.wav")], check=True)
    (src / "Track 3.wav").unlink()
    args = cli.build_parser().parse_args(["import", str(src), "--yes", "--offline", "--disc-total", "4", "--type", "audiobook"])
    assert importer.cmd_import(args) == 0
    dest = tmp_path / "lib" / "Audio Books" / "Story Time" / "Disc 02"
    import json
    info = json.loads((dest / "info.json").read_text())
    assert info["metadata"]["title"] == "Story Time" and info["metadata"]["disc"] == 2
    assert info["verify"] == "imported; PCM MD5 match"
    assert (dest / "disc.cue").exists() and not (dest / "disc.toc").exists()
    from discrip import rip
    expected = []
    for i in (1, 2):
        expected.append(rip.pcm_sums(src / f"Track {i}.wav")[1])
    assert [t["pcm_md5"] for t in info["tracks"][:2]] == expected
    assert sorted(p.name for p in src.iterdir()) == ["Track 1.wav", "Track 2.wav", "Track 3.flac"]  # originals kept


def test_natural_sort():
    names = [Path(f"Track {n}.wav") for n in (10, 2, 1)]
    assert [p.name for p in sorted(names, key=importer.natural_key)] == ["Track 1.wav", "Track 2.wav", "Track 10.wav"]


def test_match_drive_rejects_different_disc():
    from discrip import rip
    from discrip.metadata.cdtext import Toc, TocTrack
    res = [rip.TrackResult(1, "x", "", "", 588 * 100, "imported")]
    ok = Toc([TocTrack(1, "AUDIO", 0, 101)], {})
    importer.match_drive(ok, res, ok)  # within one frame
    with pytest.raises(RuntimeError, match="length differs"):
        importer.match_drive(ok, res, Toc([TocTrack(1, "AUDIO", 0, 150)], {}))
    with pytest.raises(RuntimeError, match="tracks"):
        importer.match_drive(ok, res, Toc([TocTrack(1, "AUDIO", 0, 100), TocTrack(2, "AUDIO", 100, 5)], {}))


def test_on_fail_defaults_to_best_and_can_ask(monkeypatch):
    p = cli.build_parser()
    for cmd in ("rip", "batch"):
        a = p.parse_args([cmd, "--yes"])
        assert cli_rip._chooser(a)(5, []) == "best"
    assert cli_rip._chooser(p.parse_args(["rip", "--on-fail", "abort"]))(5, []) == "abort"
    monkeypatch.setattr(cli_rip.questionary, "select", lambda *a, **k: type("Q", (), {"ask": lambda s: "skip"})())
    assert cli_rip._chooser(p.parse_args(["rip", "--on-fail", "ask"]))(5, []) == "skip"
