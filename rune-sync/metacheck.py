"""Missing-metadata report (#65). Read-only; stdlib only.

Looks at the *tags in the files* (not the path fallbacks the library view uses) and lists tracks that lack title,
artist, album, album artist, track number, year, genre or cover. Grouped for use as a worklist: per field, per album
folder. Fixes are made with `bin/rune tags` (tagwrite.py) or a cleanup.json rule.

  report(index, src)            -> dict with counts and groups (also served as /api/check/metadata)
  artists_without_genre(index)  -> artists none of whose tracks carry a genre (for the genre work, #77/#78)
  tracks_missing(index, field)  -> list of track paths lacking one field
"""
import os
from collections import defaultdict
from pathlib import Path

import cleanup

FIELDS = ("title", "artist", "album", "albumartist", "track", "year", "genre", "cover")
LABEL = {"title": "title", "artist": "artist", "album": "album", "albumartist": "album artist", "track": "track number",
         "year": "year", "genre": "genre", "cover": "cover"}
COVERS = ("cover", "folder", "front", "albumart", "album")
IMG = (".jpg", ".jpeg", ".png", ".webp")


def _folder_has_cover(src, rel_dir, cache):
    if rel_dir not in cache:
        found = bool(cleanup.art_file(rel_dir))
        if not found:
            try:
                found = any(Path(n).suffix.lower() in IMG and Path(n).stem.lower() in COVERS
                            for n in os.listdir(Path(src) / rel_dir))
            except OSError:
                found = False
        cache[rel_dir] = found
    return cache[rel_dir]


def missing_fields(rel, info, src, cache=None):
    """Which of FIELDS this track lacks. cover = no folder image, no cleanup art rule and no embedded picture."""
    tg = info.get("tags") or {}
    out = []
    for f in ("title", "artist", "album", "albumartist"):
        if not (tg.get(f) or "").strip():
            out.append(f)
    for f in ("track", "year"):
        if not tg.get(f):
            out.append(f)
    if not tg.get("genre"):
        out.append("genre")
    if not info.get("pic") and not _folder_has_cover(src, str(Path(rel).parent), cache if cache is not None else {}):
        out.append("cover")
    return out


def _tracks(index, canon):
    for rel, info in index.items():
        if canon and canon.get(rel, rel) != rel:      # a lossy/lossless twin of the same track: report it once
            continue
        yield rel, info


def tracks_missing(index, field, src="", canon=None):
    cache = {}
    return sorted(rel for rel, info in _tracks(index, canon) if field in missing_fields(rel, info, src, cache))


def report(index, src, canon=None):
    """{"total", "with_gaps", "counts": {field: n}, "groups": {field: [{"dir", "tracks": [...]}]}} (albums largest first)."""
    cache = {}
    per = {f: defaultdict(list) for f in FIELDS}
    total = gaps = 0
    for rel, info in _tracks(index, canon):
        total += 1
        miss = missing_fields(rel, info, src, cache)
        gaps += bool(miss)
        for f in miss:
            per[f][str(Path(rel).parent)].append(rel)
    groups = {f: [{"dir": d, "tracks": sorted(t)} for d, t in sorted(g.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
              for f, g in per.items()}
    counts = {f: sum(len(g["tracks"]) for g in groups[f]) for f in FIELDS}
    return {"total": total, "with_gaps": gaps, "counts": counts, "groups": groups}


def artists_without_genre(index, canon=None):
    """Artists (as Rune shows them: album artist, merged by cleanup.py) with no genre on any of their tracks.
    -> [{"artist", "tracks", "albums"}] most tracks first."""
    tracks, albums, has = defaultdict(int), defaultdict(set), set()
    for rel, info in _tracks(index, canon):
        name = cleanup.fix(cleanup.credited(info, Path(rel).parts[0] if len(Path(rel).parts) > 2 else "") or "Unknown artist")
        tracks[name] += 1
        albums[name].add(str(Path(rel).parent))
        if (info.get("tags") or {}).get("genre"):
            has.add(name)
    return sorted(({"artist": a, "tracks": n, "albums": len(albums[a])} for a, n in tracks.items() if a not in has),
                  key=lambda r: (-r["tracks"], r["artist"].lower()))


def format_text(rep, only=None, tracks=False, limit=25):
    lines = [f"{rep['total']} tracks, {rep['with_gaps']} with something missing"]
    lines.append("  " + "   ".join(f"{LABEL[f]} {rep['counts'][f]}" for f in FIELDS))
    for f in FIELDS:
        if only and f not in only:
            continue
        g = rep["groups"][f]
        if not g:
            continue
        lines.append("")
        lines.append(f"== missing {LABEL[f]}: {rep['counts'][f]} tracks in {len(g)} folders ==")
        for a in (g if not limit else g[:limit]):
            lines.append(f"  {a['dir']}  ({len(a['tracks'])})")
            if tracks:
                lines += [f"      {Path(t).name}" for t in a["tracks"]]
        if limit and len(g) > limit:
            lines.append(f"  ... {len(g) - limit} more folders (--all to list them)")
    return "\n".join(lines)
