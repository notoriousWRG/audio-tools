"""Listening history (#63): pull the phone's play log into a desktop store, re-link it to the library, summarise it.

The phone appends events to `<card>/Rune/plays.jsonl` (one JSON object per line, only the phone writes it).
We never write to or delete that file. Each sync copies new events into STORE (append-only, deduped by
dev + ts + path). Events keep exactly what the phone wrote; matching to today's library (and so to today's
tags) happens when the history is read, so retagging or moving files never orphans old plays.

Event fields (v1): v, ts (epoch ms), path, key (normalised artist|album|title), heard (s), dur (s),
outcome ("played" | "skipped"), skip_at (s, skips only), dev. Unknown fields are ignored.
Stdlib only.
"""
import argparse, glob, json, os, sys, unicodedata
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
STORE = HERE / "data" / "plays.jsonl"
CARD_LOG = "Rune/plays.jsonl"
LIB_CACHE = Path.home() / ".cache" / "rune-sync" / "library-last.json"   # last library.json we wrote to a card
DEFAULT_DEST = "/media/wr/MUSIC"


def norm_key(artist, album, title):
    """Must match songKey() in phone-app PlayLog.kt."""
    return "|".join(" ".join(unicodedata.normalize("NFC", s or "").lower().split()) for s in (artist, album, title))


def parse(text):
    """Events from jsonl text. Bad, partial or foreign lines are skipped; unknown fields are kept but unused."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and isinstance(e.get("path"), str) and isinstance(e.get("ts"), (int, float)) \
                and e.get("outcome") in ("played", "skipped"):
            out.append(e)
    return out


def ident(e):
    return (e.get("dev", ""), int(e["ts"]), e["path"])


def load(store=None):
    f = Path(store or STORE)
    return parse(f.read_text(encoding="utf-8", errors="replace")) if f.is_file() else []


def merge(card_text, store=None):
    """Append events from the card log that the store lacks. Returns (added, total)."""
    f = Path(store or STORE)
    have = {ident(e) for e in load(f)}
    new = []
    for e in parse(card_text):
        i = ident(e)
        if i not in have:
            have.add(i)
            new.append(e)
    if new:
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "a", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in new))
            fh.flush()
            os.fsync(fh.fileno())
    return len(new), len(have)


def pull(dest, store=None):
    """Copy new events from <dest>/Rune/plays.jsonl (card or MTP mount) into the store; read-only on the card.
    Returns (added, total), or None when the card has no log yet."""
    src = Path(dest) / CARD_LOG
    if not src.is_file():
        return None
    return merge(src.read_bytes().decode("utf-8", errors="replace"), store)


def pending(dest, store=None):
    """How many events in <dest>/Rune/plays.jsonl the store does not have yet (read-only; 0 when no log)."""
    src = Path(dest) / CARD_LOG
    if not src.is_file():
        return 0
    have = {ident(e) for e in load(store)}
    return sum(1 for e in parse(src.read_bytes().decode("utf-8", errors="replace")) if ident(e) not in have)


def relink(events, tracks):
    """Return copies of events with `path` pointing at a track that exists in the library. Events whose path is
    gone are matched by `key` when exactly one library track has it; otherwise they keep the old path and get
    `orphan: True`."""
    paths = {t["path"] for t in tracks}
    by_key = {}
    for t in tracks:
        by_key.setdefault(norm_key(t.get("artist"), t.get("album"), t.get("title")), []).append(t["path"])
    out = []
    for e in events:
        e = dict(e)
        if e["path"] not in paths:
            hit = by_key.get(e.get("key") or "", [])
            if len(hit) == 1:
                e["path"] = hit[0]
            else:
                e["orphan"] = True
        out.append(e)
    return out


def summary(events, tracks=None, top=10):
    names = {t["path"]: f'{t.get("artist") or "?"} - {t.get("title") or t["path"]}' for t in tracks or []}
    plays = [e for e in events if e["outcome"] == "played"]
    top_songs = Counter(e["path"] for e in plays).most_common(top)
    return {
        "plays": len(plays),
        "skips": len(events) - len(plays),
        "hours": sum(float(e.get("heard") or 0) for e in events) / 3600,
        "orphans": sum(1 for e in events if e.get("orphan")),
        "top": [(names.get(p) or Path(p).stem, n) for p, n in top_songs],
    }


def library_tracks(dest=None):
    """Tracks of the card's library.json, else the copy kept from the last sync. [] if neither exists."""
    for f in ([Path(dest) / "library.json"] if dest else []) + [LIB_CACHE]:
        try:
            return json.loads(f.read_text(encoding="utf-8"))["tracks"]
        except (OSError, ValueError, KeyError):
            continue
    return []


def find_dest():
    if Path(DEFAULT_DEST).is_dir():
        return DEFAULT_DEST
    for m in sorted(glob.glob(f"/run/user/{os.getuid()}/gvfs/mtp:*/MUSIC")):
        return m
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rune plays", description="Listening totals from the phone's play log.")
    ap.add_argument("--dest", help="card folder to pull from first (default: the card if mounted)")
    ap.add_argument("--no-pull", action="store_true", help="only read the desktop store")
    ap.add_argument("--store", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    dest = a.dest or find_dest()
    if not a.no_pull and dest and Path(dest).is_dir():
        r = pull(dest, a.store)
        print(f"card {dest}: " + ("no play log yet" if r is None else f"{r[0]} new events"))
    tracks = library_tracks(dest)
    ev = relink(load(a.store), tracks)
    if not ev:
        print("no plays recorded yet")
        return 0
    s = summary(ev, tracks)
    print(f"plays {s['plays']}   skips {s['skips']}   listened {s['hours']:.1f} h"
          + (f"   (unmatched to library: {s['orphans']})" if s["orphans"] else ""))
    print("top songs:")
    for i, (name, n) in enumerate(s["top"], 1):
        print(f"{i:3}. {n:4}x  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
