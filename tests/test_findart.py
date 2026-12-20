"""library.find_art: embedded art comes from a real audio file, never a macOS '._' resource-fork stub; failures are remembered."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import library  # noqa: E402


def setup(tmp_path, monkeypatch, makes_art=True):
    src = tmp_path / "m"
    (src / "A/B").mkdir(parents=True)
    for n in ("._01 x.m4a", "01 x.flac", "02 y.flac"):
        (src / "A/B" / n).write_bytes(b"x")
    monkeypatch.setattr(library, "ART_CACHE", tmp_path / "art")
    monkeypatch.setattr(library.shutil, "which", lambda n: "/usr/bin/ffmpeg")
    monkeypatch.setattr(library.cleanup, "art_file", lambda d: None)
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd[cmd.index("-i") + 1])
        if makes_art:
            Path(cmd[-1]).write_bytes(b"\xff\xd8jpeg")
    monkeypatch.setattr(library.subprocess, "run", fake_run)
    return src, calls


def test_dotfile_stub_is_not_used_as_the_art_source(tmp_path, monkeypatch):
    src, calls = setup(tmp_path, monkeypatch)
    assert library.find_art(src, "A/B").read_bytes().startswith(b"\xff\xd8")
    assert [Path(c).name for c in calls] == ["01 x.flac"]


def test_no_art_is_remembered_but_an_old_empty_entry_is_retried(tmp_path, monkeypatch):
    src, calls = setup(tmp_path, monkeypatch, makes_art=False)
    assert library.find_art(src, "A/B") is None and library.find_art(src, "A/B") is None
    assert len(calls) == 1                                           # second call used the remembered "none"
    for f in (tmp_path / "art").glob("*.none"):
        f.unlink()
    (tmp_path / "art" / (f.stem + ".jpg")).write_bytes(b"")          # legacy negative entry
    library.find_art(src, "A/B")
    assert len(calls) == 2
