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


# ---------- verify after copy ----------
def test_verify_clean_and_each_failure():
    sizes = {"a.opus": 100, "b.opus": 0, "c.opus": 7}
    r = autosync.verify({"a.opus": 100, "b.opus": 50, "c.opus": 9, "d.opus": 1, "e.opus": None}, lambda p: sizes.get(p, 50 if p == "e.opus" else None))
    assert r["checked"] == 5
    why = {b["path"]: b["why"] for b in r["bad"]}
    assert set(why) == {"b.opus", "c.opus", "d.opus"}
    assert "empty" in why["b.opus"] and "expected 9" in why["c.opus"] and "missing" in why["d.opus"]
    assert autosync.verify({"a.opus": 100}, lambda p: 100) == {"checked": 1, "bad": []}


def test_verify_deep_check_runs_only_on_files_that_pass_size():
    seen = []
    deep = lambda p: seen.append(p) or ("contents differ" if p == "b" else "")
    r = autosync.verify({"a": 1, "b": 1, "c": 1}, lambda p: 2 if p == "c" else 1, deep)
    assert seen == ["a", "b"] and [b["path"] for b in r["bad"]] == ["b", "c"]


# ---------- settings ----------
def test_settings_defaults_and_validation(tmp_path):
    f = tmp_path / "s.json"
    assert autosync.load_settings(f) == autosync.DEFAULTS and autosync.DEFAULTS["mode"] == "ask"
    out = autosync.save_settings({"mode": "auto", "reserve_mb": 100, "rewrite": False, "bogus": 1}, f)
    assert out["mode"] == "auto" and out["reserve_mb"] == 100 and out["rewrite"] is False and "bogus" not in out
    out = autosync.save_settings({"mode": "explode", "reserve_mb": -5, "rewrite": "yes", "reserve_mb2": 1}, f)
    assert out == autosync.load_settings(f) and out["mode"] == "auto" and out["reserve_mb"] == 100
    f.write_text("{broken")
    assert autosync.load_settings(f) == autosync.DEFAULTS


# ---------- the trigger ----------
class Rig:
    def __init__(self, mode, empty=False):
        self.here, self.mode, self.empty, self.ran, self.previewed, self.fail = False, mode, empty, 0, 0, None
        self.w = autosync.Watcher(lambda: self.here, self.preview, self.run, lambda: {"mode": self.mode}, settle=2)

    def preview(self):
        self.previewed += 1
        if self.fail:
            raise RuntimeError(self.fail)
        return {"plan": {"empty": self.empty}, "summary": "nothing to do" if self.empty else "3 plays pulled"}

    def run(self):
        self.ran += 1
        if self.fail:
            raise RuntimeError(self.fail)
        return {"summary": "3 plays pulled", "job": {"safe": True}}

    def ticks(self, n):
        for _ in range(n):
            self.w.tick()


def test_auto_mode_syncs_once_per_connection_after_settling():
    r = Rig("auto")
    r.ticks(3)
    assert r.ran == 0 and r.w.status()["card"] is False
    r.here = True
    r.ticks(1)
    assert r.ran == 0                                     # seen once: the phone may still be mounting
    r.ticks(5)
    assert r.ran == 1 and r.w.status()["state"] == "done" and r.w.status()["summary"] == "3 plays pulled"
    r.here = False
    r.ticks(1)
    r.here = True
    r.ticks(3)
    assert r.ran == 2                                     # plugged in again: once more


def test_ask_mode_previews_and_waits_for_a_yes():
    r = Rig("ask")
    r.here = True
    r.ticks(6)
    assert r.ran == 0 and r.previewed == 1 and r.w.status()["state"] == "ask"
    r.w.go()
    assert r.ran == 1 and r.w.status()["state"] == "done"
    r.ticks(3)
    assert r.ran == 1


def test_ask_mode_not_now_leaves_the_card_alone():
    r = Rig("ask")
    r.here = True
    r.ticks(3)
    r.w.decline()
    r.ticks(5)
    assert r.ran == 0 and r.w.status()["state"] == "idle"


def test_ask_mode_stays_quiet_when_there_is_nothing_to_do():
    r = Rig("ask", empty=True)
    r.here = True
    r.ticks(4)
    assert r.w.status()["state"] == "done" and r.ran == 0 and r.previewed == 1


def test_off_mode_does_nothing_but_switching_on_later_acts():
    r = Rig("off")
    r.here = True
    r.ticks(4)
    assert r.ran == 0 and r.previewed == 0
    r.mode = "auto"
    r.ticks(1)
    assert r.ran == 1


def test_failure_is_reported_and_not_retried_every_poll():
    r = Rig("auto")
    r.fail = "phone locked"
    r.here = True
    r.ticks(6)
    s = r.w.status()
    assert r.ran == 1 and s["state"] == "error" and s["error"] == "phone locked"


# ---------- undo snapshots ----------
def test_snapshot_restore_roundtrip_and_absent_files(tmp_path):
    root, a, b = tmp_path / "undo", tmp_path / "a.m3u", tmp_path / "new.m3u"
    a.write_bytes("caf\xe9 old".encode("cp1252"))                     # not utf-8: bytes must survive untouched
    autosync.snapshot([a, b], "first", root)
    a.write_text("changed")
    b.write_text("created by the sync")
    writes = []
    r = autosync.restore(lambda f, d: (writes.append(f), f.write_bytes(d)), root)
    assert a.read_bytes() == "caf\xe9 old".encode("cp1252") and not b.exists()
    assert (r["restored"], r["removed"], r["summary"]) == (1, 1, "first")
    assert autosync.restore(lambda f, d: None, root) is None        # already undone


def test_undo_takes_the_newest_snapshot_and_keeps_only_a_few(tmp_path):
    root, f = tmp_path / "undo", tmp_path / "f.txt"
    for i in range(autosync.KEEP_UNDO + 3):
        f.write_text(f"v{i}")
        autosync.snapshot([f], f"s{i}", root)
    assert len([d for d in root.iterdir()]) == autosync.KEEP_UNDO
    assert autosync.last_snapshot(root)[1]["summary"] == f"s{autosync.KEEP_UNDO + 2}"
    f.write_text("latest")
    autosync.restore(lambda p, d: p.write_bytes(d), root)
    assert f.read_text() == f"v{autosync.KEEP_UNDO + 2}"
