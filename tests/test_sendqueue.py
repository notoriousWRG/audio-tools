"""rune-sync send queue (#118): sends asked for while one runs wait their turn; a failed one is reported and the rest go on."""
import sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import runesync as rs  # noqa: E402


def fake_starts(monkeypatch, plan):
    """plan: list of (http code, failed files, errors) handed out per start; each 'send' runs ~0.3 s on the shared job."""
    log = []

    def start(rels, after=None):
        log.append(list(rels))
        code, failed, errs = plan.pop(0)
        if code != 200:
            return code, {"error": errs[0]}

        def work():
            with rs.lock:
                rs.job.update(state="running", copied=len(rels) - len(failed), encoded=0, updated=0, failed=list(failed), errors=list(errs))
            time.sleep(0.3)
            with rs.lock:
                rs.job["state"] = "done"
        threading.Thread(target=work, daemon=True).start()
        return 200, {"total": len(rels)}
    monkeypatch.setattr(rs, "start_send", start)
    return log


def wait_drained(t=10):
    t0 = time.time()
    while (rs.sendq["active"] or rs.job["state"] == "running") and time.time() - t0 < t:
        time.sleep(0.05)


def reset():
    rs.job["state"] = "idle"
    rs.sendq.update(items=[], results=[], current=None, active=False)


def test_queued_sends_run_in_order_and_failures_do_not_stop_the_queue(monkeypatch):
    reset()
    log = fake_starts(monkeypatch, [(200, [], []), (400, [], ["card is not mounted"]), (200, ["c.flac"], ["c.flac: boom"])])
    assert rs.enqueue_send("card", ["a.flac"], "one") == (200, {"total": 1})       # idle: starts right away
    time.sleep(0.1)
    assert rs.enqueue_send("card", ["b.flac"], "two")[1] == {"queued": 1}
    assert rs.enqueue_send("card", ["c.flac"], "three")[1] == {"queued": 2}
    assert [i["label"] for i in rs.queue_view()["items"]] == ["two", "three"]
    wait_drained()
    assert log == [["a.flac"], ["b.flac"], ["c.flac"]]
    r = rs.queue_view()["results"]
    assert [x["label"] for x in r] == ["two", "three"]
    assert r[0]["unsent"] == ["b.flac"] and r[0]["errors"] == ["card is not mounted"]      # could not start: all of it unsent
    assert r[1]["unsent"] == ["c.flac"] and r[1]["sent"] == 0
    assert not rs.queue_view()["active"]


def test_cancel_a_pending_send(monkeypatch):
    reset()
    log = fake_starts(monkeypatch, [(200, [], []), (200, [], [])])
    rs.enqueue_send("card", ["a.flac"], "one")
    time.sleep(0.1)
    rs.enqueue_send("card", ["b.flac"], "two")
    rs.enqueue_send("card", ["c.flac"], "three")
    assert rs.queue_cancel(0) and not rs.queue_cancel(5)
    wait_drained()
    assert log == [["a.flac"], ["c.flac"]]


def test_queue_view_names_the_files_and_a_duplicate_send_is_not_queued_twice(monkeypatch):
    """#122: the page marks items queued/sending from the file lists; files already running or waiting are not added again."""
    reset()
    fake_starts(monkeypatch, [(200, [], []), (200, [], [])])
    assert rs.enqueue_send("card", ["a.flac", "b.flac"], "one")[1] == {"total": 2}
    v = rs.queue_view()
    assert v["current"]["files"] == ["a.flac", "b.flac"] and v["current"]["id"] == "card"      # a send started straight away is reported too
    assert rs.enqueue_send("card", ["b.flac", "c.flac"], "two", playlist="mix")[1] == {"queued": 1, "skipped": 1}      # b is already running
    assert rs.enqueue_send("card", ["a.flac", "c.flac"], "three")[1] == {"queued": 1, "skipped": 2}      # nothing new: not queued
    assert rs.enqueue_send("player", ["a.flac"], "other device")[1] == {"queued": 2}                          # another device is its own queue
    v = rs.queue_view()
    assert [(i["id"], i["files"], i["playlist"]) for i in v["items"]] == [("card", ["c.flac"], "mix"), ("player", ["a.flac"], "")]
    wait_drained()
    assert rs.queue_view()["current"] is None
