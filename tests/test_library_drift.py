"""rune-sync (#82): edits that only change library.json (genres, tags, album fixes) are detected against the phone's copy."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import runesync  # noqa: E402


def row(**kw):
    return {"path": "Artist/Album/01 One.opus", "title": "One", "artist": "Artist", "albumartist": "Artist", "album": "Album",
            "track": 1, "disc": 0, "year": 2020, **kw}


def test_drift_follows_metadata_only_edits(tmp_path, monkeypatch):
    monkeypatch.setitem(runesync.cfg, "dest", str(tmp_path))
    now = [row(genres=["Country"])]
    monkeypatch.setattr(runesync, "card_track_rows", lambda: now)
    assert runesync.library_drift()["missing"] is True                       # no library.json on the card yet
    (tmp_path / "library.json").write_text(json.dumps({"tracks": [row(genres=["Country"])]}))
    assert runesync.library_drift() == {"n": 0, "missing": False, "albums": []}   # in sync: nothing to do
    now[:] = [row(genres=["Folk"])]                                          # genre edited in the editor; no audio changed
    d = runesync.library_drift()
    assert d["n"] == 1 and d["albums"][0]["fields"] == ["genres"] and d["albums"][0]["album"] == "Album"
    now[:] = [row(genres=["Country"], title="One (Live)")]                   # a tag fix is caught too
    assert runesync.library_drift()["albums"][0]["fields"] == ["title"]
    (tmp_path / "library.json").write_text(json.dumps({"tracks": now}))      # after "update phone info" writes it
    assert runesync.library_drift()["n"] == 0
