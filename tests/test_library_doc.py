"""library.json carries a format version, a track count and a feature list (#61) so the app can spot a stale or old file."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import runesync  # noqa: E402


def test_library_doc_has_version_count_features():
    tracks = [{"path": "A/Al/01 a.opus"}, {"path": "A/Al/02 b.opus"}]
    d = runesync.library_doc(tracks, {"A/Al": "cover.jpg"})
    assert d["version"] == runesync.LIBRARY_VERSION >= 2
    assert d["count"] == 2
    assert "genres" in d["features"]
    assert d["tracks"] == tracks and d["covers"] == {"A/Al": "cover.jpg"} and d["generated"] > 0
