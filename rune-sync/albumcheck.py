"""Duplicate / split album report (#70). Read-only; stdlib only.

  editions : one album tagged several ways ('Album', 'Album (Deluxe)', 'ALBUM [Explicit]', punctuation variants)
  split    : one album (same album tag + album artist) sitting in several folders
  mixed    : one folder holding tracks of several albums (folder disagrees with the tags, e.g. Colter Wall/Refugia Blues/)
Fixes are suggestions: retag with `bin/rune tags` (dry run) or point at the right folder; no file is touched here.
"""
from collections import Counter, defaultdict
from pathlib import Path

import scanutil as su


def _artist_of(info):
    tg = info.get("tags") or {}
    aa = tg.get("albumartist") or ""
    return su.fold(aa) if aa else su.primary_artist(tg.get("artist") or "")


def report(index, canon=None):
    by_album = defaultdict(list)           # (album key, artist key) -> [(rel, info)]
    by_folder = defaultdict(list)
    n = 0
    for rel, info in su.tracks(index, canon):
        n += 1
        alb = su.tagged(info, "album")
        if not alb:
            continue
        by_album[(su.album_key(alb), _artist_of(info))].append((rel, info))
        by_folder[su.album_dir(rel)].append((rel, info))
    editions, split = [], []
    for (ak, art), items in by_album.items():
        names = Counter(su.tagged(i, "album") for _, i in items)
        dirs = Counter(su.album_dir(r) for r, _ in items)
        if len(names) > 1 and len({su.fold(su.DISC.sub(" ", a)) for a in names}) > 1:     # '(Disc 1)' / '(2)' alone is a multi-disc set
            top = names.most_common(1)[0][0]
            plain = [a for a in names if not su.edition_of(a)]
            only_case = len({su.fold(a) for a in names}) == 1
            tg0 = items[0][1]["tags"]
            editions.append({"album": top, "artist": tg0.get("albumartist") or tg0.get("artist"),
                             "variants": [{"album": a, "tracks": c} for a, c in names.most_common()],
                             "kind": "spelling" if only_case else "edition",
                             "suggest": f"retag all to '{top}'" if only_case else
                             (f"edition choice: keep '{plain[0]}' as the standard album and the other as its own (deluxe) album, or merge to one name"
                              if plain else f"all variants are editions; merge to '{top}' or keep distinct"),
                             "fix": su.tags_cmd([r for r, i in items if su.tagged(i, "album") != top], album=top)})
        if len(dirs) > 1:
            tg0 = items[0][1]["tags"]
            split.append({"album": tg0["album"], "artist": tg0.get("albumartist") or tg0.get("artist"),
                          "tracks": len(items), "folders": [{"folder": d, "tracks": c} for d, c in dirs.most_common()],
                          "suggest": f"one folder for the album, e.g. {dirs.most_common(1)[0][0]} (move/retag by hand; nothing is moved here)"})
    mixed = []
    for d, items in by_folder.items():
        groups = defaultdict(list)
        for r, i in items:
            groups[(su.album_key(su.tagged(i, "album")), _artist_of(i))].append(r)
        if len(groups) < 2:
            continue
        sizes = sorted(groups.values(), key=len, reverse=True)
        if len(sizes[0]) / len(items) > 0.6 and len(groups) <= 3:
            kind = "stray"                      # one dominant album with a few odd tracks: still worth a look
        else:
            kind = "mixed"
        sug = []
        for (ak, art), rels in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            tg = index[rels[0]]["tags"]
            others = sorted({su.album_dir(x) for x, _ in by_album[(ak, art)]} - {d})
            sug.append({"album": tg.get("album"), "artist": tg.get("albumartist") or tg.get("artist"), "tracks": len(rels),
                        "target": f"{tg.get('albumartist') or tg.get('artist')}/{tg.get('album')}", "other_folders": others,
                        "files": sorted(Path(r).name for r in rels)})
        mixed.append({"folder": d, "tracks": len(items), "albums": len(groups), "kind": kind, "groups": sug})
    editions.sort(key=lambda e: -sum(v["tracks"] for v in e["variants"]))
    split.sort(key=lambda e: -len(e["folders"]))
    mixed.sort(key=lambda e: (-e["albums"], -e["tracks"]))
    return {"total": n, "editions": editions, "split": split, "mixed": mixed,
            "counts": {"edition_variants": len(editions), "split_albums": len(split), "mixed_folders": len(mixed)}}


def format_text(rep, limit=25):
    c = rep["counts"]
    out = [f"{rep['total']} songs: {c['edition_variants']} albums tagged more than one way, {c['split_albums']} albums in several folders, "
           f"{c['mixed_folders']} folders mixing albums"]
    cut = lambda l: l if not limit else l[:limit]
    out.append("\n== one album, several tags ==")
    for e in cut(rep["editions"]):
        out.append(f"  {e['artist']} - {' | '.join(v['album'] + ' (' + str(v['tracks']) + ')' for v in e['variants'])}\n      {e['suggest']}")
    out.append("\n== one album, several folders ==")
    for e in cut(rep["split"]):
        out.append(f"  {e['artist']} - {e['album']} ({e['tracks']} tracks): " + "; ".join(f"{f['folder']} ({f['tracks']})" for f in e["folders"]))
    out.append("\n== folders mixing albums (folder disagrees with tags) ==")
    for m in cut(rep["mixed"]):
        out.append(f"  {m['folder']}  {m['tracks']} tracks, {m['albums']} albums [{m['kind']}]")
        for g in m["groups"][:10]:
            out.append(f"      {g['artist']} - {g['album']} ({g['tracks']}) -> {g['target']}" + (f"  (also in {', '.join(g['other_folders'][:2])})" if g["other_folders"] else ""))
    if limit:
        out.append("\n(lists cut to %d each; --all for everything)" % limit)
    return "\n".join(out)
