"""Automatic card sync (#113): work out, and report, what bringing the card in line with the computer would do.

Pure functions (no card, no server) so they are tested with plain dicts. The wiring that feeds them from the
live library and card, and runs the result through the normal send engine, is `auto_plan` / `auto_run` in runesync.py.

What follows the computer: tags and covers of files already on the card (by fingerprint, so unchanged files are
never rewritten), `library.json`, and the playlists already loaded on the phone (including songs added to the
library since). What comes back from the phone: the play log, and hearts (merged both ways).

Conflict rules: the computer wins for metadata and playlists, the phone wins for plays, hearts merge (three-way).
Nothing is ever deleted on the card: removing a song from a playlist rewrites only the card's .m3u.
"""
import json, os, shutil, threading, time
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


# ---------- undo: kept copies of what a sync rewrites ----------
UNDO_DIR = Path.home() / ".cache" / "rune-sync" / "undo"
KEEP_UNDO = 5


def snapshot(paths, summary, root=None):
    """Keep the current content of `paths` (those that exist; the rest are remembered as absent) before a sync
    rewrites them. Only small text files: playlists, library.json, the hearts base. Never audio. Keeps the newest
    KEEP_UNDO snapshots. Returns the snapshot folder."""
    root = Path(root or UNDO_DIR)
    d = root / f"{time.time_ns()}"
    d.mkdir(parents=True)
    entries = []
    for i, p in enumerate(paths):
        p = Path(p)
        try:
            data = p.read_bytes()
        except OSError:
            entries.append({"target": str(p), "backup": None})
            continue
        (d / f"{i}.bak").write_bytes(data)
        entries.append({"target": str(p), "backup": f"{i}.bak"})
    (d / "manifest.json").write_text(json.dumps({"ts": int(time.time()), "summary": summary, "entries": entries, "undone": False}))
    for old in sorted(x for x in root.iterdir() if x.is_dir())[:-KEEP_UNDO]:
        shutil.rmtree(old, ignore_errors=True)
    return d


def last_snapshot(root=None):
    """(folder, manifest) of the newest snapshot that has not been undone, or None."""
    root = Path(root or UNDO_DIR)
    if not root.is_dir():
        return None
    for d in sorted((x for x in root.iterdir() if x.is_dir()), reverse=True):
        try:
            m = json.loads((d / "manifest.json").read_text())
        except (OSError, ValueError):
            continue
        return None if m.get("undone") else (d, m)
    return None


def restore(write, root=None):
    """Put back the files of the newest snapshot (a file that did not exist before is removed) and mark it undone.
    `write(path, data: bytes)` writes one file the way the card needs. Audio is not touched. Returns
    {restored, removed, summary} or None when there is nothing to undo."""
    last = last_snapshot(root)
    if last is None:
        return None
    d, m = last
    restored = removed = 0
    for e in m["entries"]:
        t = Path(e["target"])
        if e["backup"]:
            write(t, (d / e["backup"]).read_bytes())
            restored += 1
        elif t.exists():
            t.unlink()
            removed += 1
    m["undone"] = True
    (d / "manifest.json").write_text(json.dumps(m))
    return {"restored": restored, "removed": removed, "summary": m.get("summary", ""), "ts": m["ts"]}


# ---------- verify after copy ----------
def verify(written, size_of, deep=None):
    """Check what a sync wrote. Pure.

    written  {card path: expected size in bytes, or None when only "exists and is not empty" can be said}
    size_of  card path -> size on the card now, or None when the file is not there
    deep     optional card path -> problem text or "" (content check: a hash against the source, a decode)

    Returns {checked, bad: [{path, why}]}. A run with no `bad` is what "safe to remove" rests on."""
    bad = []
    for cp, want in sorted(written.items()):
        got = size_of(cp)
        if got is None:
            why = "missing on the card"
        elif got == 0:
            why = "empty file on the card"
        elif want is not None and got != want:
            why = f"size {got} on the card, expected {want}"
        else:
            why = (deep(cp) if deep else "") or ""
        if why:
            bad.append({"path": cp, "why": why})
    return {"checked": len(written), "bad": bad}


# ---------- settings and the trigger ----------
SETTINGS = HERE / "data" / "autosync.json"
MODES = ("auto", "ask", "off")
DEFAULTS = {"mode": "ask", "reserve_mb": DEFAULT_RESERVE // 2**20, "rewrite": True, "verify_deep": False}


def load_settings(path=None):
    """Saved settings over the defaults; anything unreadable or invalid falls back to the default."""
    try:
        cur = json.loads(Path(path or SETTINGS).read_text())
    except (OSError, ValueError):
        cur = {}
    out = dict(DEFAULTS)
    if cur.get("mode") in MODES:
        out["mode"] = cur["mode"]
    if isinstance(cur.get("reserve_mb"), int) and cur["reserve_mb"] >= 0:
        out["reserve_mb"] = cur["reserve_mb"]
    for k in ("rewrite", "verify_deep"):
        if isinstance(cur.get(k), bool):
            out[k] = cur[k]
    return out


def save_settings(new, path=None):
    """Merge `new` into the saved settings (unknown keys and invalid values are ignored); returns the result."""
    f = Path(path or SETTINGS)
    cur = load_settings(f)
    for k, v in (new or {}).items():
        if k == "mode" and v in MODES or k == "reserve_mb" and isinstance(v, int) and not isinstance(v, bool) and v >= 0 \
                or k in ("rewrite", "verify_deep") and isinstance(v, bool):
            cur[k] = v
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(cur, indent=1))
    return cur


class Watcher:
    """Notices the card and starts a sync: automatically, after asking, or not at all (the setting `mode`).

    present()  -> bool, is the card mounted right now (also where the caller re-detects an MTP phone)
    preview()  -> {plan, summary} of what a sync would do, without doing it
    run()      -> {plan, summary, job} after doing it
    A card is acted on once per time it is connected: it is "armed" when it appears and disarmed once handled,
    so a finished sync is not repeated every few seconds. It must also be seen on `settle` polls in a row, so a
    phone that is still mounting is not caught half-way. tick() does one poll (tests call it directly)."""

    def __init__(self, present, preview, run, settings=None, settle=2):
        self.present, self.preview, self.run, self.settle = present, preview, run, settle
        self.settings = settings or load_settings
        self.armed, self.seen = True, 0      # a card already connected when we start counts as a new connection
        self.state = {"card": False, "state": "idle", "summary": "", "error": "", "ts": 0, "result": None}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def _set(self, **kw):
        with self._lock:
            self.state.update(ts=int(time.time()), **kw)

    def status(self):
        with self._lock:
            return {**self.state, "settings": self.settings()}

    def tick(self):
        if self.state["state"] == "running":
            return
        if not self.present():
            self.seen, self.armed = 0, True
            self._set(card=False, state="idle", summary="", error="", result=None)
            return
        self.seen += 1
        if not self.state["card"]:
            self._set(card=True, state="waiting")
        if self.seen < self.settle or not self.armed:
            return
        mode = self.settings()["mode"]
        if mode == "off":
            return
        if mode == "ask":
            if self.state["state"] != "ask":
                try:
                    p = self.preview()
                except Exception as e:
                    self.armed = False
                    return self._set(state="error", error=str(e))
                if p["plan"]["empty"]:
                    self.armed = False
                    return self._set(state="done", summary=p["summary"])
                self._set(state="ask", summary=p["summary"])
            return
        self.armed = False
        self.go()

    def go(self):
        """Run the sync now (blocks until it finishes). Used by the automatic path and by "sync now"."""
        self.armed = False
        self._set(state="running", error="")
        try:
            r = self.run()
        except Exception as e:
            return self._set(state="error", error=str(e))
        self._set(state="done", summary=r["summary"], result=r.get("job"))

    def go_async(self):
        if self.state["state"] == "running":
            return False
        threading.Thread(target=self.go, daemon=True).start()
        return True

    def decline(self):
        """"Not now" on the ask-first prompt: leave this card alone until it is plugged in again."""
        self.armed = False
        self._set(state="idle", summary="")

    def start(self, poll=3.0):
        def loop():
            while not self._stop.wait(poll):
                try:
                    self.tick()
                except Exception as e:
                    self._set(state="error", error=str(e))
        threading.Thread(target=loop, daemon=True).start()

    def stop(self):
        self._stop.set()
