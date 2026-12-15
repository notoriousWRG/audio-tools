"""Apply / dismiss / undo for the library checks' suggestions (#92). Stdlib + tagwrite.

The checks (scans.py) only suggest. This module is the one write side for them, and it never trusts the caller:
every apply re-runs the check (`scans.report`) and acts only on suggestions that are still current, identified by
`scans.item_key(item)`. Tag writes go through tagwrite.write_tags, so each one is journalled (data/tag-journal.jsonl)
under a batch id starting "check-", and `undo()` reverts a batch through the same journal as `rune tags --undo`.

Dismissals: data/check-dismissed.json, {kind: {item key: date}}. scans.report() leaves dismissed items out, so a
skipped suggestion does not come back on the next scan; `restore()` brings a kind's skips back. Keys are
"where | what | suggest", so a dismissed suggestion returns only if the tag or the suggested value changes.
Any check whose items carry that triple can reuse dismiss() (add its kind to scans.DISMISSABLE); apply handlers
are per kind (titles, tracknumbers, rules here).
"""
import json, time, uuid
from pathlib import Path

import cleanup, scans, tagwrite

HERE = Path(__file__).resolve().parent
DISMISSED = HERE / "data" / "check-dismissed.json"
PREFIX = "check-"


class ApplyError(ValueError):
    pass


def load_dismissed(path=None):
    try:
        return json.loads(Path(path or DISMISSED).read_text())
    except Exception:
        return {}


def _save_dismissed(d, path=None):
    p = Path(path or DISMISSED)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=1, ensure_ascii=False, sort_keys=True) + "\n")


def _current(kind, index, canon, **kw):
    """The check's items right now, dismissed ones included (the truth to validate a request against)."""
    return {scans.item_key(i): i for i in scans.report(kind, index, canon, include_dismissed=True, **kw)["items"]}


def dismiss(kind, keys, index, canon, path=None, **kw):
    """Remember skipped suggestions. Keys that are not a current suggestion are ignored."""
    if kind not in scans.DISMISSABLE:
        raise ApplyError("that check has no skip list")
    cur = _current(kind, index, canon, **kw)
    d = load_dismissed(path)
    mine = d.setdefault(kind, {})
    n = 0
    for k in keys:
        if k in cur and k not in mine:
            mine[k] = time.strftime("%Y-%m-%d")
            n += 1
    _save_dismissed(d, path)
    return {"dismissed": n}


def restore(kind, path=None):
    d = load_dismissed(path)
    n = len(d.pop(kind, {}))
    _save_dismissed(d, path)
    return {"restored": n}


def _write(root, changes, expect, batch, journal):
    """changes: [{file, field: value}]; expect: {(file, field): [old value]} the suggestion was made from."""
    edits = tagwrite.plan_edits(root, changes)
    for e in edits:
        want = expect.get((e["file"], e["field"]))
        if want is not None:
            e["expect_old"] = want            # the tag must still be what the check saw, else the file is refused
    return tagwrite.write_tags(root, edits, apply=True, journal=journal, batch=batch)


def _summary(results, batch):
    n = {}
    for r in results:
        n[r["status"]] = n.get(r["status"], 0) + 1
    return {"batch": batch, "counts": n, "written": n.get("written", 0),
            "problems": [{"file": r["file"], "status": r["status"], "reason": r["reason"]} for r in results if r["status"] in ("refused", "error")]}


def _batch_id():
    return PREFIX + time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def apply_titles(items, index, canon, root, journal=tagwrite.JOURNAL, **kw):
    """items: [{"key": scans.item_key of a suggestion, "value": text to write (the suggestion, or what the user typed)}]."""
    cur = _current("titles", index, canon, **kw)
    changes, expect, seen = [], {}, set()
    for it in items:
        s = cur.get(it.get("key"))
        if not s or it["key"] in seen:
            continue                                    # not a suggestion any more (or twice): skip
        value = " ".join(str(it.get("value", s["new"])).split())
        if not value:
            raise ApplyError("a title or album cannot be empty")
        seen.add(it["key"])
        for f in s["files"]:
            changes.append({"file": f, s["field"]: value})
            expect[(f, s["field"])] = [s["old"]]
            if s.get("track") and s["field"] == "title":        # '03 - Foo' -> 'Foo': keep the 3 as the track tag (never overwrite one)
                changes.append({"file": f, "track": s["track"]})
                expect[(f, "track")] = []
    if not changes:
        raise ApplyError("none of those suggestions is current any more: rescan")
    batch = _batch_id()
    return _summary(_write(root, changes, expect, batch, journal), batch)


def apply_tracknumbers(where, confirm, index, canon, root, journal=tagwrite.JOURNAL, **kw):
    """Write the proposed track numbers of one album folder. 'order' entries (a guess from file order) need confirm=True."""
    item = next((i for i in scans.report("tracknumbers", index, canon, include_dismissed=True, **kw)["items"] if i["where"] == where), None)
    if not item:
        raise ApplyError("no track numbers proposed for that album any more: rescan")
    if item["kind"] == "order" and not confirm:
        raise ApplyError("these numbers are a guess from file order: confirm after checking the order")
    changes = [{"file": c["file"], "track": c["track"]} for c in item["changes"]]
    batch = _batch_id()
    return _summary(_write(root, changes, {(c["file"], "track"): [] for c in changes}, batch, journal), batch)


def remove_rule(key, index, canon, rules_path=None, **kw):
    """Delete one stale rule from cleanup.json. Only a rule the rules check reports as removable right now."""
    item = _current("rules", index, canon, **kw).get(key)
    if not item or not item.get("rule") or item.get("removable") is False:
        raise ApplyError("that rule is not reported as stale (or needs editing by hand): rescan")
    section, name = item["rule"]
    p = Path(rules_path or cleanup.RULES)
    rules = json.loads(p.read_text())
    if name not in (rules.get(section) or {}):
        raise ApplyError("rule already gone")
    del rules[section][name]
    p.write_text(json.dumps(rules, indent=2, ensure_ascii=False) + "\n")        # same layout as the committed file
    return {"removed": f"{section}: {name}"}


def tag_batches(journal=tagwrite.JOURNAL, limit=5):
    """The newest page-applied tag batches, newest first: [{batch, changes, undone}]."""
    bs = [b for b in tagwrite.batches(journal) if b[0].startswith(PREFIX)]
    return [{"batch": b, "changes": n, "undone": u} for b, n, u in reversed(bs)][:limit]


def undo(batch, root, journal=tagwrite.JOURNAL):
    if not batch.startswith(PREFIX):
        raise ApplyError("only batches applied from the page can be undone here (rune tags --undo does the rest)")
    if any(b["batch"] == batch and b["undone"] for b in tag_batches(journal, 10**6)):
        raise ApplyError("that batch is already undone")
    try:
        b, res = tagwrite.undo(root, batch, apply=True, journal=journal)
    except tagwrite.TagError as e:
        raise ApplyError(str(e))
    return _summary(res, b)
