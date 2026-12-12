"""Tag cleanup rules shared by the desktop page and the phone (via library.json). Stdlib only.

This module never edits the source files (tag fixes that should live in the files go through tagwrite.py,
which journals every change). Instead one rules file, data/cleanup.json (tracked in git), is applied
wherever Rune shows names: the desktop library view and the library.json written to the card, so the phone
picks cleanups up on its next sync. Today's rules:

  * auto-merge: artist spellings that differ only in case, punctuation, a leading "The", or "Last, First"
    order become one artist, named after the most common spelling (Nobigdyl. / nobigdyl.);
  * artist_aliases: {"spelling as tagged": "name to show"} for anything the auto-merge can't know;
  * album_art: {"Artist/Album folder": "file in data/art/"} cover for albums with none (or a bad one). The image
    is used by the desktop page and copied to the card as cover.<ext> on the next sync;
  * album_order: {"Artist/Album folder": ["title", ...]} track order for albums whose files carry no track
    numbers (WAVs, files whose order only lives in Apple Music). Titles are matched to file names loosely.

New kinds of rules go in the same file as new keys.
"""
import json, re, unicodedata
from collections import Counter, defaultdict
from pathlib import Path

RULES = Path(__file__).resolve().parent / "data" / "cleanup.json"
LAST_FIRST = re.compile(r"^\S+, \S+$")
_map = {}
_stamp = [None]      # mtime of the rules file at the last rebuild
_art = {}           # album folder -> image path
_orders = {}        # album folder -> {normalised title: track number}


def artist_key(name):
    n = name
    if LAST_FIRST.match(n):
        n = n.split(", ", 1)[1] + " " + n.split(",", 1)[0]
    k = "".join(c for c in unicodedata.normalize("NFKD", n).lower() if c.isalnum())
    return k[3:] if k.startswith("the") and len(k) > 3 else k


def load_rules():
    try:
        return json.loads(RULES.read_text())
    except Exception:
        return {}


def credited(info, fallback=""):
    tg = info.get("tags") or {}
    return tg.get("albumartist") or tg.get("artist") or fallback


def rebuild(index):
    """Recompute {tagged spelling: shown name} from the index. Returns the groups that were merged."""
    rules = load_rules()
    alias = rules.get("artist_aliases") or {}
    counts = defaultdict(Counter)           # key -> spelling -> tracks
    for info in index.values():
        n = credited(info)
        if n:
            counts[artist_key(n)][n] += 1
    out, merged = {}, []
    for key, c in counts.items():
        plain = {n: k for n, k in c.items() if not LAST_FIRST.match(n)} or dict(c)
        best = sorted(plain.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        for n in c:
            out[n] = best
        if len(c) > 1:
            merged.append(dict(c))
    out.update({k: v for k, v in alias.items()})
    _map.clear()
    _map.update(out)
    try:
        _stamp[0] = RULES.stat().st_mtime
    except OSError:
        _stamp[0] = None
    _art.clear()
    for folder, name in (rules.get("album_art") or {}).items():
        f = RULES.parent / "art" / name
        if f.is_file():
            _art[folder.strip("/")] = f
    _orders.clear()
    for folder, titles in (rules.get("album_order") or {}).items():
        _orders[folder.strip("/")] = {_norm(t): i for i, t in enumerate(titles, 1)}
    return merged


def refresh(index):
    """Re-read the rules if the file changed since the last rebuild (cheap: one stat)."""
    try:
        m = RULES.stat().st_mtime
    except OSError:
        m = None
    if m != _stamp[0]:
        rebuild(index)


def fix(name):
    return _map.get(name, name)


def _norm(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s).lower() if c.isalnum())


def art_file(rel_dir):
    """Cover image from an album_art rule for this album folder, or None."""
    return _art.get(str(rel_dir).strip("/"))


def track_no(rel):
    """Track number from an album_order rule for this file (index path), or 0."""
    o = _orders.get(str(Path(rel).parent))
    return o.get(_norm(Path(rel).stem), 0) if o else 0
