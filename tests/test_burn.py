"""burn: TOC building, capacity parsing and refusal rules, without a drive."""
import json
import shutil
import subprocess
import wave
from pathlib import Path

import pytest
from mutagen.flac import FLAC

from discrip import burn, cli

needs_flac = pytest.mark.skipif(not shutil.which("flac"), reason="flac not installed")
needs_cdrdao = pytest.mark.skipif(not shutil.which("cdrdao"), reason="cdrdao not installed")

DISK_INFO = """\
CD-RW                : no
Total Capacity       : 79:57:71 (359846 blocks, 702/807 MB)
CD-R medium          : CMC Magnetics Corporation
                       Short Strategy Type, e.g. Phthalocyanine
Recording Speed      : n/a
CD-R empty           : yes
"""


def make_disc(folder: Path, sectors=(20, 30), statuses=None, titles=None):
    folder.mkdir(parents=True)
    tracks = []
    for i, n in enumerate(sectors, 1):
        wav = folder / f"{i}.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(2); w.setsampwidth(2); w.setframerate(44100)
            w.writeframes(bytes((j * i) % 251 for j in range(n * 588 * 4)))
        title = (titles or {}).get(i, f"Story {i}")
        flac = folder / f"{i:02} - {title}.flac"
        subprocess.run(["flac", "--silent", "-o", str(flac), str(wav)], check=True)
        wav.unlink()
        tags = FLAC(flac)
        tags["TRACKNUMBER"], tags["TITLE"] = str(i), title
        tags.save()
        st = (statuses or {}).get(i, "verified")
        tracks.append({"track": i, "title": title, "status": st, "suspect": st != "verified"})
    (folder / "info.json").write_text(json.dumps({
        "metadata": {"title": "Test Book", "disc": 2, "artist": None},
        "cdtext": {"disc": {"TITLE": "Test Book - Disc 2", "PERFORMER": ""}},
        "tracks": tracks}))
    return folder


def test_ascii_text():
    assert burn.ascii_text("Café “Quoted” – it’s") == 'Cafe "Quoted" - it\'s'
    assert burn.ascii_text("日本") == ""
    assert len(burn.ascii_text("x" * 200)) == burn.CDTEXT_MAX
    assert burn.toc_quote('a "b" \\c') == '"a \\"b\\" \\\\c"'


def test_parse_disk_info():
    i = burn.parse_disk_info(DISK_INFO)
    assert (i.blocks, i.empty, i.rewritable) == (359846, True, False)
    assert "CMC" in i.medium
    w = burn.parse_disk_info(DISK_INFO.replace("empty           : yes", "empty           : no"))
    assert not w.empty


def tracks(*sectors):
    return [burn.BurnTrack(i, f"T{i}", Path(f"{i}.flac"), s, wav=Path(f"/w/{i:02}.wav"))
            for i, s in enumerate(sectors, 1)]


def test_preflight_fit_and_refusals():
    d = burn.BurnDisc("Book", "", tracks(100, 200))
    burn.preflight(d, burn.DiskInfo(359846, True, False), "/dev/sr0")
    with pytest.raises(RuntimeError, match="too long"):
        burn.preflight(d, burn.DiskInfo(299, True, False), "/dev/sr0")
    with pytest.raises(RuntimeError, match="not blank"):
        burn.preflight(d, burn.DiskInfo(359846, False, False), "/dev/sr0")
    with pytest.raises(RuntimeError, match="capacity"):
        burn.preflight(d, burn.DiskInfo(None, True, False), "/dev/sr0")


def test_build_toc_has_cdtext_and_no_pregaps():
    d = burn.BurnDisc("Action Bible - Disc 1", "Some Author", tracks(10, 20))
    d.tracks[0].title = 'Leavin’ "Labin"'
    toc = burn.build_toc(d)
    assert toc.startswith("CD_DA")
    assert toc.count("TRACK AUDIO") == 2
    assert "PREGAP" not in toc and "START" not in toc
    assert 'TITLE "Action Bible - Disc 1"' in toc
    assert 'TITLE "Leavin\' \\"Labin\\""' in toc
    assert toc.count('PERFORMER "Some Author"') == 3
    assert 'FILE "/w/02.wav" 0' in toc


def test_build_toc_blank_performer_is_a_space():
    toc = burn.build_toc(burn.BurnDisc("Book", "", tracks(5)))
    assert toc.count('PERFORMER " "') == 2  # cdrdao refuses CD-Text without PERFORMER


@needs_flac
def test_load_disc(tmp_path):
    d = burn.load_disc(make_disc(tmp_path / "Disc 02", titles={2: "Café"}))
    assert [t.number for t in d.tracks] == [1, 2]
    assert d.sectors == 50
    assert (d.title, d.performer) == ("Test Book - Disc 2", "")
    assert d.tracks[1].title == "Café"


@needs_flac
def test_refuses_skipped_missing_and_suspect(tmp_path):
    with pytest.raises(RuntimeError, match="skipped"):
        burn.load_disc(make_disc(tmp_path / "a", statuses={1: "skipped"}))
    missing = make_disc(tmp_path / "b")
    next(missing.glob("02 - *")).unlink()
    with pytest.raises(RuntimeError, match="no audio for track"):
        burn.load_disc(missing)
    sus = make_disc(tmp_path / "c", statuses={2: "best-read"})
    with pytest.raises(RuntimeError, match="suspect"):
        burn.load_disc(sus)
    assert burn.load_disc(sus, allow_suspect=True).warnings


@needs_flac
@needs_cdrdao
def test_generated_toc_parses_with_cdrdao(tmp_path):
    d = burn.load_disc(make_disc(tmp_path / "Disc 02"))
    burn.decode(d, tmp_path)
    toc = tmp_path / "disc.toc"
    toc.write_text(burn.build_toc(d))
    out = subprocess.run(["cdrdao", "show-toc", str(toc)], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr


@needs_flac
@needs_cdrdao
def test_dry_run_cli(tmp_path, monkeypatch, capsys):
    from discrip import config
    cfg = dict(config.DEFAULTS, root=str(tmp_path / "lib"))
    monkeypatch.setattr(config, "load", lambda *a, **k: cfg)
    monkeypatch.setattr("discrip.deps.check", lambda *a: None)
    folder = make_disc(tmp_path / "Disc 02")
    assert cli.main(["burn", str(folder), "--dry-run", "--simulate"]) == 0
    out = capsys.readouterr().out
    assert "cdrdao simulate --device /dev/sr0 --driver generic-mmc:0x10 --speed 16 -n disc.toc" in out
    assert not list((tmp_path / "lib" / ".discrip-work").glob("burn-*"))  # cleaned up


def test_write_cmd():
    assert burn.write_cmd("/dev/sr0", Path("t.toc"), 16, "generic-mmc:0x10", False) == [
        "cdrdao", "write", "--device", "/dev/sr0", "--driver", "generic-mmc:0x10", "--speed", 16, "-n", Path("t.toc")]
    assert "--driver" not in burn.write_cmd("/dev/sr0", Path("t.toc"), None, "", True)


@needs_flac
def test_skip_tracks_leaves_out_bad_ones(tmp_path):
    folder = make_disc(tmp_path / "d", sectors=(10, 20, 30), statuses={1: "skipped", 2: "best-read"})
    next(folder.glob("01 - *")).unlink()
    with pytest.raises(RuntimeError):
        burn.load_disc(folder)
    d = burn.load_disc(folder, skip=(1, 2))
    assert [t.number for t in d.tracks] == [3]
    assert d.sectors == 30 and any("leaving out" in w for w in d.warnings)
    assert [t.number for t in burn.load_disc(folder, allow_suspect=True, skip=(1,)).tracks] == [2, 3]


@needs_flac
def test_skip_tracks_leaves_out_bad_ones(tmp_path):
    folder = make_disc(tmp_path / "d", sectors=(10, 20, 30), statuses={1: "skipped", 2: "best-read"})
    next(folder.glob("01 - *")).unlink()
    with pytest.raises(RuntimeError):
        burn.load_disc(folder)
    d = burn.load_disc(folder, skip=(1, 2))
    assert [t.number for t in d.tracks] == [3]
    assert d.sectors == 30 and any("leaving out" in w for w in d.warnings)
    assert [t.number for t in burn.load_disc(folder, allow_suspect=True, skip=(1,)).tracks] == [2, 3]
