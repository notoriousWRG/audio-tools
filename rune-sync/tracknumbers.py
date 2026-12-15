"""Track numbers from file order/name (#67). Read-only; stdlib only.

For albums whose files carry no track number tag: infer it from the file name ('01 - Title.opus', '1. Title', '03_Title')
or, failing that, propose the file order. Albums that already have a `album_order` rule in data/cleanup.json are left
alone (that rule gives them an order on the page and on the phone). Each entry carries `changes`, ready for
`bin/rune tags --from-json FILE` (a dry run until --apply; `--undo` reverts), so the numbers are written into the files.
  filename  every missing number comes from the file name (certain)
  order     the names carry no numbers: file-name order is proposed (check it before writing; WAVs often only have an order in a player)
  partial   some tracks are numbered, the rest could be read from their names
"""
import re
from collections import defaultdict
from pathlib import Path

import cleanup
import scanutil as su
import titlecheck

NUM = re.compile(r"^(?:(?:cd|disc|disk)\s*\d+\s*[-._ ]\s*)?(\d{1,3})\s*(?:[-._)]|\s)\s*\S", re.I)


ZERO_THEN_NUM = re.compile(r"^0{1,3}\s+(\d{1,3})\s*(?:[-._)]|\s)\s*\S")        # '00 01 Title': a zero pad written in front of the real number


def from_name(rel):
    stem = Path(rel).stem
    m = ZERO_THEN_NUM.match(stem) or NUM.match(stem)
    return int(m.group(1)) if m else 0


def report(index, canon=None):
    albums, total = defaultdict(list), 0
    for rel, info in su.tracks(index, canon):
        total += 1
        albums[su.album_dir(rel)].append((rel, info))
    items = []
    for folder, tr in albums.items():
        tr.sort(key=lambda x: x[0].lower())
        missing = [(r, i) for r, i in tr if not ((i.get("tags") or {}).get("track") or 0)]
        if not missing or any(cleanup.track_no(r) for r, _ in missing):
            continue
        named = {r: from_name(r) or titlecheck.prefix_num(su.tagged(i, "title")) for r, i in missing}      # file name first, then a '03 - ' left in the title tag
        have = [(i.get("tags") or {}).get("track") or 0 for _, i in tr if (i.get("tags") or {}).get("track")]
        if all(named.values()) and len(set(named.values())) == len(named) and not (set(named.values()) & set(have)):
            kind, nums = ("filename" if len(missing) == len(tr) else "partial"), named
        elif not have:
            kind, nums = "order", {r: n for n, (r, _) in enumerate(tr, 1)}
        else:
            continue                                # partly numbered and the names don't say: needs a human
        changes = [{"file": r, "track": nums[r]} for r, _ in missing]
        items.append({"kind": kind, "where": folder, "changes": changes,
                      "what": f"{len(missing)} of {len(tr)} tracks have no track number",
                      "suggest": "; ".join(f"{nums[r]}: {re.sub(r'^(?:0{1,3}\s+)?\d{0,3}\s*[-._)]?\s*', '', Path(r).stem) or Path(r).stem}" for r, _ in missing[:6]) + (" …" if len(missing) > 6 else ""),
                      "fix": f"write changes with: bin/rune tags --from-json FILE  ({len(changes)} entries in 'changes')"})
    items.sort(key=lambda i: ({"filename": 0, "partial": 1, "order": 2}[i["kind"]], i["where"]))
    return su.counted(items, total)


def format_text(rep, limit=25):
    return su.format_items(rep, "tracks without a number", limit)
