"""Duplicate-track report (#69). Read-only; stdlib only. Same song under more than one album/single/compilation.

Match = same normalised title (feat./edition tags stripped) + same primary artist + durations within TOL seconds.
FLAC/ALAC twins are one file for this purpose (canon). No audio fingerprinting (no tool is already installed for it).
Nothing is hidden or removed: the "canonical" copy is only a suggestion for what to keep in playlists / on the card.
"""
from collections import defaultdict
from pathlib import Path

import scanutil as su

TOL = 3.0
LOSSLESS = {"flac", "alac", "wav"}


def _copy(rel, info, album_size):
    tg = info.get("tags") or {}
    return {"path": rel, "folder": su.folder(rel), "title": tg.get("title") or Path(rel).stem, "album": tg.get("album") or "",
            "albumartist": tg.get("albumartist") or "", "year": tg.get("year") or 0, "format": su.fmt(info),
            "dur": round(info.get("dur") or 0, 1), "album_tracks": album_size, "lossless": (info.get("codec") in LOSSLESS)}


def score(c):
    """Higher = better to keep. Original album over compilation/single, then fuller album, lossless, earlier year."""
    s = 0
    if su.is_va(c["albumartist"]):
        s -= 50
    if su.COMPILATION_WORDS.search(c["album"]):
        s -= 30
    if c["album_tracks"] <= 2:
        s -= 20                      # looks like a single
    if su.edition_of(c["album"]):
        s -= 5                       # standard edition preferred over deluxe when otherwise equal
    s += min(c["album_tracks"], 20) * 0.5 + (4 if c["lossless"] else 0)
    s -= (c["year"] or 9999) / 10000     # tie-break: earlier release
    return s


def report(index, canon=None, tol=TOL):
    album_n = defaultdict(int)
    for rel, info in su.tracks(index, canon):
        album_n[(su.album_dir(rel), su.fold(su.tagged(info, "album")))] += 1
    buckets = defaultdict(list)
    n = 0
    for rel, info in su.tracks(index, canon):
        n += 1
        tg = info.get("tags") or {}
        title = su.title_key(tg.get("title") or Path(rel).stem)
        art = su.primary_artist(tg.get("artist") or tg.get("albumartist") or "")
        if title:
            buckets[(title, art)].append((rel, info))
    groups = []
    for (title, art), items in buckets.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: x[1].get("dur") or 0)
        cluster = [items[0]]
        for it in items[1:] + [None]:
            if it is not None and (it[1].get("dur") or 0) - (cluster[-1][1].get("dur") or 0) <= tol:
                cluster.append(it)
                continue
            if len(cluster) > 1:
                copies = [_copy(r, i, album_n[(su.album_dir(r), su.fold(su.tagged(i, "album")))]) for r, i in cluster]
                best = max(copies, key=score)
                for c in copies:
                    c["suggested"] = c is best
                same = len({su.album_dir(c["path"]) for c in copies}) == 1
                groups.append({"title": copies[0]["title"], "artist": art, "copies": sorted(copies, key=lambda c: -score(c)),
                               "kind": "same album folder (a differently named lossless/lossy twin?)" if same else "different albums"})
            cluster = [it] if it is not None else []
    groups.sort(key=lambda g: (-len(g["copies"]), g["artist"], g["title"]))
    extra = sum(len(g["copies"]) - 1 for g in groups)
    return {"total": n, "groups": groups, "counts": {"songs_duplicated": len(groups), "extra_copies": extra}}


def format_text(rep, limit=25, tracks=False):
    c = rep["counts"]
    lines = [f"{rep['total']} songs, {c['songs_duplicated']} appear more than once ({c['extra_copies']} extra copies)",
             "Suggestion only: * marks the copy that looks canonical. Nothing is hidden or moved; use playlists for the rest."]
    for g in (rep["groups"] if not limit else rep["groups"][:limit]):
        lines.append(f"\n{g['title']}  [{g['artist']}]  x{len(g['copies'])}  [{g['kind']}]")
        for cp in g["copies"]:
            lines.append(f"  {'*' if cp['suggested'] else ' '} {cp['album'] or '(no album)'} ({cp['year'] or '?'}, {cp['album_tracks']} tracks, "
                         f"{cp['format']}, {cp['dur']}s)  {cp['path'] if tracks else cp['folder']}")
    if limit and len(rep["groups"]) > limit:
        lines.append(f"\n... {len(rep['groups']) - limit} more songs (--all to list them)")
    return "\n".join(lines)
