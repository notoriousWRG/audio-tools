"""Playlist orphans (#75). Read-only; stdlib only. Nothing is rewritten.

  dead         a playlist entry that no longer points at a library file (moved, renamed, deleted); the likely new home is
               suggested when a file with the same name exists elsewhere
  stale-match  a Spotify match in data/manual-matches.json pointing at a file that is gone
Playlists are the masters in <music>/_playlists/*.m3u; lossless/lossy twins count as the same song.
"""
import json
import posixpath
import unicodedata
from collections import defaultdict
from pathlib import Path

import playlists as pl
import scanutil as su

NEEDS_CTX = True


def _name_key(rel):
    return su.fold(Path(rel).stem.lstrip("0123456789 -._"))


def report(index, canon=None, src=None, manual=None):
    canon = canon or {}
    nfc = pl._nfc_map(index)
    by_name = defaultdict(list)
    for rel in index:
        by_name[_name_key(rel)].append(rel)
    items, lists = [], 0
    root = Path(src) / pl.DIRNAME if src else None
    for f in sorted(root.glob("*.m3u"), key=lambda p: p.name.lower()) if root and root.is_dir() else []:
        lists += 1
        try:
            raws = pl.parse(pl._read(f))
        except OSError:
            continue
        for raw in raws:
            rel = pl.resolve(raw, nfc)
            if rel:
                continue
            near = [r for r in by_name.get(_name_key(posixpath.basename(raw.replace("\\", "/"))), []) if r][:3]
            items.append({"kind": "dead", "where": f"playlist {f.stem}", "what": f"entry '{raw}' matches no file",
                          "suggest": ("same name found at: " + "; ".join(near) + " (re-add it, then drop the dead line)") if near else "no file with that name: remove the line (or restore the file)"})
    if manual is None and src:
        try:
            manual = json.loads((Path(__file__).resolve().parent / "data" / "manual-matches.json").read_text())
        except Exception:
            manual = {}
    for uri, path in (manual or {}).items():
        if unicodedata.normalize("NFC", path) not in nfc:
            items.append({"kind": "stale-match", "where": f"manual-matches.json {uri}", "what": f"points at '{path}', which is not in the library",
                          "suggest": "re-match the Spotify track to the file's new path, or remove the entry"})
    total = sum(1 for _ in su.tracks(index, canon))
    return su.counted(items, total, playlists=lists)


def format_text(rep, limit=25):
    return su.format_items(rep, f"{rep['playlists']} playlists", limit)
