"""rune-sync automatic card sync (#113): the planner, the space fit, the summary line, history, and the play-log peek."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import autosync, plays  # noqa: E402

MB = 10**6
cp = lambda r: r.replace(".flac", ".opus")


def make(rels=("a.flac", "b.flac"), on=None, old=None, now=None, pls=(), drift=0, hearts=0, plays_n=0, free=None, reserve=0,
         rewrite=True, est=100):
    on = {"a.opus": 60, "b.opus": 60} if on is None else on
    return autosync.plan(list(rels), cp, on, lambda r: (now or {}).get(r, "f"), old if old is not None else {"a.opus": "f", "b.opus": "f"},
                         lambda r: est, list(pls), drift, hearts, plays_n, free, reserve, rewrite)


def test_up_to_date_card_is_empty_plan():
    p = make()
    assert p["empty"] and autosync.summary(p) == "the card is already up to date"


def test_changed_tags_rewrite_only_changed_files():
    p = make(now={"b.flac": "new"})
    assert p["changed"] == ["b.flac"] and p["rewrite"] == ["b.opus"] and not p["empty"]
    assert p["bytes"] == 40                       # growth only


def test_no_rewrite_option_leaves_files_alone():
    p = make(now={"b.flac": "new"}, rewrite=False, drift=1)
    assert p["changed"] == [] and p["rewrite"] == [] and p["bytes"] == 0
    assert "1 song with updated info" in autosync.summary(p)


def test_only_playlists_on_the_card_are_followed():
    pls = [{"name": "Loaded", "state": "stale", "missing": ["c.flac"]},
           {"name": "NotLoaded", "state": "none", "missing": ["d.flac"]},
           {"name": "Fine", "state": "current", "missing": []}]
    p = make(pls=pls)
    assert p["playlists"] == ["Loaded"] and p["new"] == ["c.flac"]      # d belongs to a playlist the phone never had
    assert p["playlists_new"] == ["Loaded"]


def test_song_in_two_playlists_is_sent_once():
    pls = [{"name": "A", "state": "stale", "missing": ["c.flac"]}, {"name": "B", "state": "stale", "missing": ["c.flac"]}]
    assert make(pls=pls)["new"] == ["c.flac"]


def test_space_reserve_drops_a_tail_and_says_so():
    pls = [{"name": "A", "state": "stale", "missing": ["c.flac", "d.flac", "e.flac"]}]
    p = make(pls=pls, free=250, reserve=0)
    assert p["new"] == ["c.flac", "d.flac"] and p["dropped"] == ["e.flac"]
    assert "1 song will not fit" in autosync.summary(p)
    p = make(pls=pls, free=250, reserve=100)          # reserve counts against the free space
    assert p["new"] == ["c.flac"] and p["dropped"] == ["d.flac", "e.flac"]


def test_changed_files_that_cannot_fit_are_flagged():
    p = make(now={"a.flac": "x"}, est=500, free=100, reserve=0)
    assert not p["fits"] and "do not fit" in autosync.summary(p)


def test_unknown_free_space_does_not_block():
    pls = [{"name": "A", "state": "stale", "missing": ["c.flac"]}]
    p = make(pls=pls, free=None)
    assert p["new"] == ["c.flac"] and p["fits"]


def test_summary_counts():
    pls = [{"name": "A", "state": "stale", "missing": []}, {"name": "B", "state": "stale", "missing": []}]
    s = autosync.summary(make(now={"a.flac": "x"}, pls=pls, hearts=3, plays_n=40))
    assert s == "1 file with new tags or cover, 2 playlists changed, 3 hearts merged, 40 plays pulled"


def test_history_roundtrip(tmp_path):
    f = tmp_path / "h.jsonl"
    assert autosync.history(f) == []
    autosync.record({"summary": "one"}, f)
    autosync.record({"summary": "two"}, f)
    f.write_text(f.read_text() + "not json\n")
    assert [r["summary"] for r in autosync.history(f)] == ["one", "two"]


def test_plays_pending_counts_only_unseen_events(tmp_path):
    card, store = tmp_path / "card", tmp_path / "store.jsonl"
    (card / "Rune").mkdir(parents=True)
    ev = lambda ts: json.dumps({"ts": ts, "path": "a.opus", "outcome": "played", "dev": "p"})
    assert plays.pending(card, store) == 0                        # no log yet
    (card / "Rune" / "plays.jsonl").write_text("\n".join(ev(t) for t in (1, 2, 3)) + "\n{partial")
    assert plays.pending(card, store) == 3                        # a cut-off last line is ignored
    plays.pull(card, store)
    assert plays.pending(card, store) == 0
    (card / "Rune" / "plays.jsonl").write_text((card / "Rune" / "plays.jsonl").read_text().split("\n{partial")[0] + "\n" + ev(4) + "\n")
    assert plays.pending(card, store) == 1
