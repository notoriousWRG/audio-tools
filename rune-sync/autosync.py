"""Automatic card sync (#113): work out, and report, what bringing the card in line with the computer would do.

Pure functions (no card, no server) so they are tested with plain dicts. The wiring that feeds them from the
live library and card, and runs the result through the normal send engine, is `auto_plan` / `auto_run` in runesync.py.

What follows the computer: tags and covers of files already on the card (by fingerprint, so unchanged files are
never rewritten), `library.json`, and the playlists already loaded on the phone (including songs added to the
library since). What comes back from the phone: the play log, and hearts (merged both ways).

Conflict rules: the computer wins for metadata and playlists, the phone wins for plays, hearts merge (three-way).
Nothing is ever deleted on the card: removing a song from a playlist rewrites only the card's .m3u.
"""
import json, time
from pathlib import Path

import devices

HERE = Path(__file__).resolve().parent
HISTORY = HERE / "data" / "sync-history.jsonl"
DEFAULT_RESERVE = 512 * 1024 * 1024        # bytes left free on the card after a sync, unless configured otherwise


def fit(rels, est, budget):
    """Split `rels` (in priority order) into those that fit in `budget` bytes and those that do not. Pure.
    Stops at the first that does not fit, so what is dropped is a tail, not a scattering of small files."""
    kept, dropped, used = [], [], 0
    for i, rel in enumerate(rels):
        n = est(rel)
        if budget is not None and used + n > budget:
            dropped = list(rels[i:])
            break
        kept.append(rel)
        used += n
    return kept, dropped


def plan(on_card_rels, card_path, on_card, fp_now, fp_old, est, playlists, drift_n, hearts_n, plays_n, free,
         reserve=DEFAULT_RESERVE, rewrite=True):
    """What a sync would do, as plain data.

    on_card_rels  track ids (source paths) whose file is on the card
    card_path / on_card / fp_now / fp_old / est   as devices.plan_send
    playlists     [{name, state: none|current|stale, missing: [track ids not on the card]}]
    drift_n       songs whose info in library.json differs from the library now
    hearts_n      hearts that would move (either way); plays_n new events in the phone's play log
    free          free bytes on the card, or None when unknown
    reserve       bytes to leave free after the sync
    rewrite       also re-send files whose tags or cover changed (False = library.json and playlists only)

    Returns {changed, rewrite, new, dropped, playlists, playlists_new, drift, hearts, plays, bytes, free, reserve,
    fits, empty}. `new` are songs the loaded playlists need that are not on the card yet and fit; `dropped` those
    that do not (never an error: the sync does what fits and says what it left)."""
    base = devices.plan_send(on_card_rels, card_path, on_card, fp_now, fp_old, est)
    changed = base["changed"] if rewrite else []
    loaded = [p for p in playlists if p["state"] != "none"]
    wanted, seen = [], set()
    for p in loaded:
        for rel in p["missing"]:
            cp = card_path(rel)
            if cp not in seen and cp not in on_card:
                seen.add(cp)
                wanted.append(rel)
    grow = sum(max(0, est(r) - (on_card.get(card_path(r)) or 0)) for r in changed)
    budget = None if free is None else max(0, free - reserve - grow)
    new, dropped = fit(wanted, est, budget)
    nbytes = grow + sum(est(r) for r in new)
    stale = [p["name"] for p in loaded if p["state"] == "stale"]
    fits = free is None or grow <= max(0, free - reserve)
    out = {"changed": changed, "rewrite": [card_path(r) for r in changed], "new": new, "dropped": dropped,
           "playlists": stale, "playlists_new": [p["name"] for p in loaded if p["missing"] and any(r in new for r in p["missing"])],
           "drift": drift_n, "hearts": hearts_n, "plays": plays_n, "bytes": nbytes, "free": free, "reserve": reserve, "fits": fits}
    out["empty"] = not (changed or new or dropped or stale or drift_n or hearts_n or plays_n)
    return out


def summary(p):
    """One readable line, e.g. "12 tags updated, 2 playlists changed, 40 plays pulled"."""
    bits = []
    if p["changed"]:
        bits.append(f"{len(p['changed'])} file{'s' if len(p['changed']) != 1 else ''} with new tags or cover")
    elif p["drift"]:
        bits.append(f"{p['drift']} song{'s' if p['drift'] != 1 else ''} with updated info")
    if p["new"]:
        bits.append(f"{len(p['new'])} new song{'s' if len(p['new']) != 1 else ''} for playlists ({p['bytes'] // 10**6} MB)")
    if p["playlists"]:
        bits.append(f"{len(p['playlists'])} playlist{'s' if len(p['playlists']) != 1 else ''} changed")
    if p["hearts"]:
        bits.append(f"{p['hearts']} heart{'s' if p['hearts'] != 1 else ''} merged")
    if p["plays"]:
        bits.append(f"{p['plays']} play{'s' if p['plays'] != 1 else ''} pulled")
    if p["dropped"]:
        bits.append(f"{len(p['dropped'])} song{'s' if len(p['dropped']) != 1 else ''} will not fit and are left out")
    if not p["fits"]:
        bits.append("changed files do not fit; they are left as they are")
    return ", ".join(bits) if bits else "the card is already up to date"


def record(entry, path=None):
    """Append one line to the sync history (a small log of what each sync did)."""
    f = Path(path or HISTORY)
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": int(time.time()), **entry}, ensure_ascii=False, separators=(",", ":")) + "\n")


def history(path=None, last=20):
    f = Path(path or HISTORY)
    if not f.is_file():
        return []
    rows = []
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows[-last:]
