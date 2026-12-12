"""Genre normaliser and multi-genre artist tags (#77). Stdlib only, never edits the music files.

One tracked data file, data/genres.json:

  vocabulary  the short top-level list (what the phone's genre nav shows)
  map         {raw tag, lower case: [top-level genres]}  - the many tagged / MusicBrainz genres folded into the vocabulary
  artists     {artist as shown: [genres]}                - several allowed (Nick Shoulders = folk + country); spelling
                                                           variants of one artist (case, "The", "Last, First") share an entry
  albums      {"Artist/Album folder": [genres]}          - optional override for one album (compilations, soundtracks)
  tracks      {"Artist/Album/01 x.flac": [genres]}       - optional override for one file

Resolution, first hit wins:  track override > album override > artist list > mapped from the file's own genre tags.
A track nothing resolves for gets [] - it is still in the library, just under "no genre" (worklist: `rune genres`).

  resolve(rel, info)            -> [genre, ...] for one index entry
  survey(index)                 -> raw tag strings with track/artist counts and what they map to
  worklist(index)               -> artists not yet in `artists`: raw tags, suggested genres, track counts
  accept(entries)               -> write {artist: [genres]} into data/genres.json (validated against the vocabulary)
  tag_changes(index)            -> [{"file", "genre"}] for `rune tags --from-json` (dry run first!) where files differ
"""
import json, re
from collections import Counter, defaultdict
from pathlib import Path

import cleanup

DATA = Path(__file__).resolve().parent / "data" / "genres.json"
COMPILATION = {"variousartists", "various", "unknownartist"}      # never auto-assigned: genre varies per album
SPLIT = re.compile(r"\s*[,/|;&]\s*")
_cache = {"stamp": None, "d": {}, "map": {}, "artists": {}}


def _norm(raw):
    return re.sub(r"\s+", " ", (raw or "").strip().lower())


def load():
    """The data file, re-read when it changed on disk (cheap: one stat)."""
    try:
        stamp = DATA.stat().st_mtime_ns
    except OSError:
        stamp = None
    if stamp != _cache["stamp"]:
        try:
            d = json.loads(DATA.read_text())
        except Exception:
            d = {}
        _cache.update(stamp=stamp, d=d,
                      map={_norm(k): v for k, v in (d.get("map") or {}).items()},
                      artists={cleanup.artist_key(a): g for a, g in (d.get("artists") or {}).items()})
    return _cache["d"]


def vocabulary():
    return list(load().get("vocabulary") or [])


def map_raw(raw):
    """One raw tag string -> (top-level genres, unmapped pieces). Exact table entry first, else each piece of a
    compound ("Rap, Hip-Hop", "Pop | Rock") looked up on its own."""
    load()
    m = _cache["map"]
    k = _norm(raw)
    if not k:
        return [], []
    if k in m:
        return list(m[k]), []
    out, bad = [], []
    for part in SPLIT.split(k):
        if part in m:
            out += m[part]
        elif part:
            bad.append(part)
    return list(dict.fromkeys(out)), bad


def map_tags(raws):
    out, bad = [], []
    for r in raws or []:
        g, b = map_raw(r)
        out += g
        bad += b
    return list(dict.fromkeys(out)), bad


def _artist_name(rel, info):
    parts = Path(rel).parts
    return cleanup.fix(cleanup.credited(info, parts[0] if len(parts) > 2 else "") or "Unknown artist")


def resolve(rel, info, artist=None):
    d = load()
    t = (d.get("tracks") or {}).get(rel)
    if t is not None:
        return list(t)
    a = (d.get("albums") or {}).get(str(Path(rel).parent))
    if a is not None:
        return list(a)
    g = _cache["artists"].get(cleanup.artist_key(artist or _artist_name(rel, info)))
    if g:
        return list(g)
    return map_tags((info.get("tags") or {}).get("genre"))[0]


def _unique(index, canon=None):
    for rel, info in index.items():
        if canon and canon.get(rel, rel) != rel:      # lossy/lossless twin: count the song once
            continue
        yield rel, info


def survey(index, canon=None):
    """[{"raw", "tracks", "artists", "genres", "unmapped"}] most tracks first, plus the count with no tag."""
    n, art, untagged = Counter(), defaultdict(set), 0
    for rel, info in _unique(index, canon):
        gs = (info.get("tags") or {}).get("genre") or []
        untagged += not gs
        for g in gs:
            n[g] += 1
            art[g].add(cleanup.artist_key(_artist_name(rel, info)))
    rows = []
    for g, c in n.most_common():
        mapped, bad = map_raw(g)
        rows.append({"raw": g, "tracks": c, "artists": len(art[g]), "genres": mapped, "unmapped": bad})
    return {"rows": rows, "untagged": untagged}


def worklist(index, canon=None):
    """Artists with no entry in `artists`, most tracks first. Each: {"artist", "tracks", "albums", "raw": {tag: n},
    "suggested": [genres], "sure": bool} where sure = every tagged track maps to the same set and nothing is unmapped."""
    load()
    per = {}
    for rel, info in _unique(index, canon):
        name = _artist_name(rel, info)
        k = cleanup.artist_key(name)
        if k in _cache["artists"]:
            continue
        e = per.setdefault(k, {"key": k, "artist": name, "names": Counter(), "tracks": 0, "albums": set(), "raw": Counter(),
                               "sets": Counter(), "weight": Counter(), "bad": False})
        e["names"][name] += 1
        e["tracks"] += 1
        e["albums"].add(str(Path(rel).parent))
        gs = (info.get("tags") or {}).get("genre") or []
        if gs:
            e["raw"].update(gs)
            mapped, bad = map_tags(gs)
            e["bad"] |= bool(bad)
            e["sets"][tuple(sorted(mapped))] += 1
            e["weight"].update(mapped)
    out = []
    for e in per.values():
        tagged = sum(e["sets"].values())
        keep = [g for g, c in e["weight"].most_common() if tagged and c / tagged >= 0.2][:3]
        sure = e["key"] not in COMPILATION and bool(tagged) and len(e["sets"]) == 1 and bool(next(iter(e["sets"]))) and not e["bad"]
        out.append({"artist": e["names"].most_common(1)[0][0], "tracks": e["tracks"], "albums": len(e["albums"]),
                    "raw": dict(e["raw"].most_common()), "suggested": keep, "sure": sure})
    return sorted(out, key=lambda r: (-r["tracks"], r["artist"].lower()))


def accept(entries):
    """entries: {artist: [genres]} -> merged into data/genres.json. Unknown genre names are refused (vocabulary only).
    Returns the number written. An empty list removes the artist's entry (back to the file tags)."""
    d = load()
    vocab = set(d.get("vocabulary") or [])
    for a, gs in entries.items():
        bad = [g for g in gs if g not in vocab]
        if bad:
            raise ValueError(f"{a}: not in the vocabulary: {', '.join(bad)}")
    arts = dict(d.get("artists") or {})
    have = {cleanup.artist_key(a): a for a in arts}
    for a, gs in entries.items():
        arts.pop(have.get(cleanup.artist_key(a), a), None)
        if gs:
            arts[a] = list(dict.fromkeys(gs))
    d = {**d, "artists": dict(sorted(arts.items(), key=lambda kv: kv[0].lower()))}
    DATA.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n")
    load()
    return len(entries)


def label(g):
    return g.title()


def tag_changes(index, canon=None):
    """Files whose own genre tag differs from the resolved genres -> [{"file", "genre": [Label, ...]}] for
    `rune tags --from-json` (which is a dry run unless --apply). Files that resolve to nothing are left alone."""
    out = []
    for rel, info in _unique(index, canon):
        want = [label(g) for g in resolve(rel, info)]
        have = (info.get("tags") or {}).get("genre") or []
        if rel.lower().endswith(".wav"):           # no tag container
            continue
        if want and [h.lower() for h in have] != [w.lower() for w in want]:
            out.append({"file": rel, "genre": want})
    return sorted(out, key=lambda c: c["file"])


def cli(index, canon, a):
    """`rune genres [--worklist [FILE]] [--accept [FILE]] [--accept-sure] [--tag-json FILE] [--json]`."""
    if a.genres_tag_json:
        ch = tag_changes(index, canon)
        Path(a.genres_tag_json).write_text(json.dumps(ch, indent=1, ensure_ascii=False))
        print(f"{len(ch)} files would get a different genre tag -> {a.genres_tag_json}\n"
              f"preview (nothing is written):  rune tags --from-json {a.genres_tag_json}")
        return
    if a.genres_accept is not None or a.genres_accept_sure:
        if a.genres_accept:                                  # an edited worklist file: {artist: [genres]} or the worklist rows
            raw = json.loads(Path(a.genres_accept).read_text())
            ent = raw if isinstance(raw, dict) else {r["artist"]: r["suggested"] for r in raw}
        else:
            ent = {r["artist"]: r["suggested"] for r in worklist(index, canon)
                   if r["suggested"] and (r["sure"] or not a.genres_accept_sure)}
        print(f"{accept(ent)} artists written to {DATA}")
        return
    if a.genres_worklist is not None:
        wl = worklist(index, canon)
        if a.genres_worklist:
            Path(a.genres_worklist).write_text(json.dumps({r["artist"]: r["suggested"] for r in wl}, indent=1, ensure_ascii=False))
            print(f"{len(wl)} artists -> {a.genres_worklist}  (edit the genre lists, then: rune genres --accept {a.genres_worklist})")
        elif a.json:
            print(json.dumps(wl, indent=1, ensure_ascii=False))
        else:
            for r in wl:
                raw = ", ".join(f"{k} {v}" for k, v in r["raw"].items()) or "no tags"
                print(f"{r['artist']}  ({r['tracks']} tracks)  suggest: {' + '.join(r['suggested']) or '-'}{'' if r['sure'] else '  [check]'}\n    {raw}")
            if not wl:
                print("every artist has a genre entry")
        return
    s = survey(index, canon)
    print(f"{s['untagged']} tracks have no genre tag; {len(s['rows'])} distinct tags\n")
    for r in s["rows"]:
        print(f"{r['tracks']:5d} tracks {r['artists']:3d} artists  {r['raw']}  ->  {' + '.join(r['genres']) or '(unmapped)'}"
              + (f"   [unmapped: {', '.join(r['unmapped'])}]" if r["unmapped"] else ""))
