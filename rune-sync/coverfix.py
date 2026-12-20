"""Fill in missing album covers from MusicBrainz / the Cover Art Archive.  `rune fix covers [--apply] [--lowres] [--undo]`

Starts from the read-only cover check (covers.report): every album it calls "missing" (and, with --lowres, "lowres") is looked up on
MusicBrainz by album artist + album. Only a confident match is used:
  - the release title equals the album (mbz.norm: case, punctuation, "(Deluxe Edition)" tails ignored),
  - the release artist equals the album artist (or the album is a Various Artists compilation),
  - MusicBrainz's own search score is at least MIN_SCORE.
For up to TRIES distinct release groups that match, the front cover is fetched (release first, then its release group) and must be a real
JPEG/PNG/WebP. For --lowres the new image must be larger than the one it replaces.
A dry run (the default) prints what would be written and why anything was skipped. --apply writes `cover.jpg` (or .png/.webp) into the
album folder; it never overwrites a file, and the next send to the card picks it up. Every write is journalled in data/cover-journal.jsonl;
--undo removes the files of the last batch (only those still byte-identical to what was written).
Network: only through mbz (1 request/s, cached, generic User-Agent, no personal details). Stdlib only.
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import covers
import mbz
import scanutil as su

HERE = Path(__file__).resolve().parent
JOURNAL = HERE / "data" / "cover-journal.jsonl"
DEFAULT_SRC = "/mnt/greenmedia/music"
MIN_SCORE = 90
TRIES = 3


def sniff_ext(data):
    """File extension for image bytes, or None when it is not a JPEG / PNG / WebP."""
    if data[:2] == b"\xff\xd8":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def album_info(index, canon=None):
    """album folder -> (album artist, album) from the tags of its first track."""
    out = {}
    for rel, info in su.tracks(index, canon):
        d = su.album_dir(rel)
        if d in out:
            continue
        tg = info.get("tags") or {}
        out[d] = (tg.get("albumartist") or tg.get("artist") or "", tg.get("album") or "")
    return out


def confident(rel, artist, album):
    """Is this search hit the album we want? -> (ok, why-not)."""
    if mbz.norm(rel["title"]) != mbz.norm(album):
        return False, "title differs"
    if rel.get("score", 0) < MIN_SCORE:
        return False, f"score {rel.get('score', 0)} < {MIN_SCORE}"
    if not su.is_va(artist) and mbz.norm(rel["artist"]) != mbz.norm(artist) and su.primary_artist(rel["artist"]) != su.primary_artist(artist):
        return False, f"artist is {rel['artist']!r}"
    return True, ""


def find_cover(artist, album, searcher=None, fetcher=None, need_over=0):
    """-> {"url", "data", "px", "release", "title", "artist", "year"} or {"skip": reason}."""
    searcher = searcher or mbz.search_releases
    fetcher = fetcher or mbz.fetch_cover
    if not artist or not album:
        return {"skip": "no album artist / album tag to search by"}
    try:
        hits = searcher(artist, album, 15)
    except mbz.MbzError as e:
        return {"skip": f"MusicBrainz error: {e}"}
    why, tried, groups = "no release on MusicBrainz", 0, set()
    for rel in sorted(hits, key=lambda r: -r.get("score", 0)):
        ok, no = confident(rel, artist, album)
        if not ok:
            why = no if why == "no release on MusicBrainz" else why
            continue
        key = rel.get("rg_mbid") or rel["mbid"]
        if key in groups:
            continue
        groups.add(key)
        if tried >= TRIES:
            break
        tried += 1
        try:
            data, url = fetcher({**rel, "has_front": True})
        except mbz.MbzError as e:
            why = f"cover download failed: {e}"
            continue
        if not data or not sniff_ext(data):
            why = "Cover Art Archive has no front cover for it"
            continue
        px = covers.image_size(data)
        if need_over and (not px or min(px) <= need_over):
            why = f"cover is {px[0]}x{px[1]}, no better than what is there" if px else "cover size unreadable"
            continue
        return {"url": url, "data": data, "px": px, "release": rel["mbid"], "title": rel["title"], "artist": rel["artist"], "year": rel.get("year", "")}
    return {"skip": why}


def plan(index, canon, src, kinds=("missing",), searcher=None, fetcher=None, progress=None):
    """Read-only (network aside): one entry per album the cover check flags, with the cover found or why not."""
    rep = covers.report(index, canon, src)
    info = album_info(index, canon)
    out = []
    items = [i for i in rep["items"] if i["kind"] in kinds]
    for n, it in enumerate(items, 1):
        folder = it["where"]
        artist, album = info.get(folder, ("", ""))
        need = 0
        if it["kind"] == "lowres":
            px = _first_px(it["what"])
            need = min(px) if px else 0
        if progress:
            progress(n, len(items), folder)
        res = find_cover(artist, album, searcher, fetcher, need)
        out.append({"folder": folder, "kind": it["kind"], "artist": artist, "album": album, **res})
    return out


def _first_px(text):
    import re
    m = re.search(r"(\d+)x(\d+)", text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def apply(entries, src, journal=JOURNAL):
    """Write the covers found. Never overwrites. -> list of {"folder", "status": written|exists|error, ...}."""
    src, batch, res, rows = Path(src), time.strftime("%Y%m%d-%H%M%S"), [], []
    for e in entries:
        if "data" not in e:
            continue
        dest = src / e["folder"] / ("cover" + sniff_ext(e["data"]))
        if dest.exists():                 # never overwrite (a --lowres replacement is left for you to do by hand)
            res.append({"folder": e["folder"], "status": "exists", "file": dest.name})
            continue
        try:
            tmp = dest.with_name(dest.name + ".part")
            tmp.write_bytes(e["data"])
            tmp.replace(dest)
        except OSError as ex:
            res.append({"folder": e["folder"], "status": "error", "error": str(ex)})
            continue
        res.append({"folder": e["folder"], "status": "written", "file": dest.name})
        rows.append({"batch": batch, "folder": e["folder"], "file": dest.name, "sha1": hashlib.sha1(e["data"]).hexdigest(),
                     "release": e["release"], "url": e["url"]})
    if rows:
        journal.parent.mkdir(parents=True, exist_ok=True)
        with journal.open("a") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
    return res


def undo(src, journal=JOURNAL, dry=False):
    """Remove the files of the last batch that are still exactly what was written. -> (batch, [{"folder","status"}])."""
    try:
        rows = [json.loads(line) for line in Path(journal).read_text().splitlines() if line.strip()]
    except OSError:
        rows = []
    done = {r["folder"] + "/" + r["file"] for r in rows if r.get("undone")}
    rows = [r for r in rows if not r.get("undone")]
    if not rows:
        return None, []
    batch = rows[-1]["batch"]
    res = []
    for r in (x for x in rows if x["batch"] == batch):
        p = Path(src) / r["folder"] / r["file"]
        if not p.exists():
            res.append({"folder": r["folder"], "status": "gone"})
        elif hashlib.sha1(p.read_bytes()).hexdigest() != r["sha1"]:
            res.append({"folder": r["folder"], "status": "changed since: left alone"})
        else:
            if not dry:
                p.unlink()
            res.append({"folder": r["folder"], "status": "removed" if not dry else "would remove"})
    if not dry:
        with Path(journal).open("a") as f:
            for r in res:
                if r["status"] in ("removed", "gone"):
                    f.write(json.dumps({"batch": batch, "folder": r["folder"], "file": next(x["file"] for x in rows if x["batch"] == batch and x["folder"] == r["folder"]), "undone": True}) + "\n")
    return batch, res


def format_plan(entries, applied=None):
    found = [e for e in entries if "data" in e]
    lines = [f"{len(entries)} album(s) checked: {len(found)} cover(s) found, {len(entries) - len(found)} skipped"]
    state = {a["folder"]: a for a in applied or []}
    for e in found:
        px = f"{e['px'][0]}x{e['px'][1]}" if e.get("px") else "?"
        tail = f"  -> {state[e['folder']]['status']}" if e["folder"] in state else ""
        lines.append(f"  + {e['folder']}: {e['artist']} — {e['title']} ({e.get('year') or '?'}), {px}, {e['url']}{tail}")
    for e in entries:
        if "skip" in e:
            lines.append(f"  - {e['folder']}: {e['skip']}")
    if applied is None and found:
        lines.append("(dry run: nothing written. Add --apply to save the covers as cover.jpg in each album folder.)")
    return "\n".join(lines)


def cli(index, canon, src, args):
    if args.undo_covers:
        batch, res = undo(src, dry=not args.apply)
        if not batch:
            print("no cover batch to undo")
            return 0
        print(f"batch {batch}:")
        for r in res:
            print(f"  {r['status']}: {r['folder']}")
        if not args.apply:
            print("(dry run: add --apply to remove them)")
        return 0
    kinds = ("missing", "lowres") if args.lowres else ("missing",)
    entries = plan(index, canon, src, kinds, progress=lambda n, t, f: print(f"[{n}/{t}] {f}", file=sys.stderr, flush=True))
    applied = apply(entries, src) if args.apply else None
    print(format_plan(entries, applied))
    return 1 if applied and any(a["status"] == "error" for a in applied) else 0
