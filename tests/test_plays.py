"""rune-sync play log (#63): merge, dedupe, tolerance, re-linking, totals."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import plays  # noqa: E402


def ev(ts, path="A/B/01 Song.opus", outcome="played", **kw):
    d = {"v": 1, "ts": ts, "path": path, "key": plays.norm_key("A", "B", "Song"), "heard": 100, "dur": 200,
         "outcome": outcome, "dev": "d1"}
    if outcome == "skipped":
        d["skip_at"] = 5
    d.update(kw)
    return json.dumps(d)


def card(tmp_path, *lines, name="Rune/plays.jsonl"):
    f = tmp_path / "card" / name
    f.parent.mkdir(parents=True)
    f.write_text("\n".join(lines) + "\n")
    return tmp_path / "card"


def test_pull_dedupes_and_never_touches_card(tmp_path):
    c = card(tmp_path, ev(1), ev(2, outcome="skipped"))
    store = tmp_path / "plays.jsonl"
    before = (c / plays.CARD_LOG).read_bytes()
    assert plays.pull(c, store) == (2, 2)
    assert plays.pull(c, store) == (0, 2)                    # second sync adds nothing
    (c / plays.CARD_LOG).write_bytes(before + (ev(3) + "\n").encode())
    assert plays.pull(c, store) == (1, 3)
    assert len(plays.load(store)) == 3
    assert (c / plays.CARD_LOG).read_bytes().startswith(before)


def test_store_survives_card_swap(tmp_path):
    store = tmp_path / "plays.jsonl"
    plays.pull(card(tmp_path, ev(1)), store)
    (tmp_path / "card2").mkdir()
    assert plays.pull(tmp_path / "card2", store) is None     # new card without a log: nothing lost
    assert len(plays.load(store)) == 1


def test_tolerates_junk_partial_lines_and_unknown_fields(tmp_path):
    c = card(tmp_path, "not json", ev(1, future_field=[1, 2]), '{"v":1,"ts":5,"pa', ev(2, v=7), "[]")
    assert plays.pull(c, tmp_path / "s.jsonl") == (2, 2)


def test_same_ts_other_device_or_path_is_distinct(tmp_path):
    c = card(tmp_path, ev(1), ev(1, dev="d2"), ev(1, path="X/y.opus"), ev(1))
    assert plays.pull(c, tmp_path / "s.jsonl") == (3, 3)


def test_relink_by_key_after_move_and_retag():
    tracks = [{"path": "A/B2/01 Song.opus", "artist": "A", "album": "B", "title": "Song"},
              {"path": "Q/R/02 Other.opus", "artist": "Q", "album": "R", "title": "Other"}]
    events = plays.parse("\n".join([ev(1), ev(2, path="Q/R/02 Other.opus", key="q|r|other"),
                                    ev(3, path="Gone/x.opus", key="gone|x|x")]))
    out = plays.relink(events, tracks)
    assert out[0]["path"] == "A/B2/01 Song.opus" and not out[0].get("orphan")
    assert out[1]["path"] == "Q/R/02 Other.opus"
    assert out[2]["orphan"]
    assert events[0]["path"] == "A/B/01 Song.opus"           # input untouched


def test_relink_ambiguous_key_stays_orphan():
    tracks = [{"path": "A/B/1.opus", "artist": "A", "album": "B", "title": "Song"},
              {"path": "A/B/2.opus", "artist": "A", "album": "B", "title": "Song"}]
    out = plays.relink(plays.parse(ev(1, path="old.opus")), tracks)
    assert out[0]["orphan"]


def test_key_normalisation_matches_phone():
    assert plays.norm_key("  AC-DC ", "Back  In Black", "Hells Bells") == "ac-dc|back in black|hells bells"
    assert plays.norm_key("Beyoncé", "", "x") == plays.norm_key("Beyoncé", "", "x")


def test_summary_and_cli(tmp_path, capsys):
    c = card(tmp_path, ev(1), ev(2), ev(3, outcome="skipped", heard=10))
    (c / "library.json").write_text(json.dumps({"tracks": [{"path": "A/B/01 Song.opus", "artist": "A", "album": "B", "title": "Song"}]}))
    assert plays.main(["--dest", str(c), "--store", str(tmp_path / "s.jsonl")]) == 0
    out = capsys.readouterr().out
    assert "plays 2   skips 1" in out and "2x  A - Song" in out and "0.0 h" not in out.split("listened")[0]
