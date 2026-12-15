"""Stale cleanup rules (#76). Read-only; stdlib only.

Rules in data/cleanup.json that no longer match anything after the library changed:
  alias   an `artist_aliases` spelling no track is tagged with any more
  order   an `album_order` folder that is gone, titles that match no file, or files the rule does not list
  art     an `album_art` folder that is gone, an image missing from data/art, or an album that now carries its own embedded cover
"""
from collections import defaultdict
from pathlib import Path

import cleanup
import scanutil as su


def report(index, canon=None, rules=None, art_dir=None):
    rules = cleanup.load_rules() if rules is None else rules
    art_dir = Path(art_dir) if art_dir else cleanup.RULES.parent / "art"
    names, folders = set(), defaultdict(list)
    total = 0
    for rel, info in su.tracks(index, canon):
        total += 1
        tg = info.get("tags") or {}
        names.update(n for n in (tg.get("artist"), tg.get("albumartist")) if n)
        folders[str(Path(rel).parent)].append((rel, info))
    items = []
    for spelling, shown in (rules.get("artist_aliases") or {}).items():
        if spelling not in names:
            items.append({"kind": "alias", "where": f"artist_aliases: '{spelling}' -> '{shown}'", "what": "no track is tagged with this spelling any more",
                          "suggest": "remove the alias (or retype it if the tag was fixed to something else)",
                          "rule": ["artist_aliases", spelling]})
    for folder, titles in (rules.get("album_order") or {}).items():
        f = folder.strip("/")
        tr = folders.get(f)
        if not tr:
            items.append({"kind": "order", "where": f"album_order: {f}", "what": "no such album folder in the library", "suggest": "remove the rule (album renamed or deleted?)", "rule": ["album_order", folder]})
            continue
        want = {cleanup._norm(t): t for t in titles}
        have = {cleanup._norm(Path(r).stem): Path(r).stem for r, _ in tr}
        dead = [t for k, t in want.items() if not any(k in h or h in k for h in have)]
        unlisted = [s for k, s in have.items() if not any(k in w or w in k for w in want)]
        if dead or unlisted:
            items.append({"kind": "order", "where": f"album_order: {f}",
                          "what": (f"{len(dead)} listed title(s) match no file: {', '.join(dead[:4])}" if dead else "") + ("; " if dead and unlisted else "")
                                  + (f"{len(unlisted)} file(s) not in the list: {', '.join(unlisted[:4])}" if unlisted else ""),
                          "suggest": "update the list to match the files", "rule": ["album_order", folder], "removable": False})
    for folder, name in (rules.get("album_art") or {}).items():
        f = folder.strip("/")
        if f not in folders:
            items.append({"kind": "art", "where": f"album_art: {f}", "what": "no such album folder in the library", "suggest": "remove the rule", "rule": ["album_art", folder]})
        elif not (art_dir / name).is_file():
            items.append({"kind": "art", "where": f"album_art: {f}", "what": f"image {name} is missing from data/art", "suggest": "restore the image or remove the rule", "rule": ["album_art", folder]})
        elif all(i.get("pic") for _, i in folders[f]):
            items.append({"kind": "art", "where": f"album_art: {f}", "what": "every track now has an embedded cover", "suggest": "the rule may be unneeded: remove it if the embedded cover is good", "rule": ["album_art", folder]})
    items.sort(key=lambda i: (i["kind"], i["where"]))
    return su.counted(items, total)


def format_text(rep, limit=25):
    return su.format_items(rep, "cleanup rules", limit)
