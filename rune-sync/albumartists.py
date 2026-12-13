"""Album-artist report (#71). Read-only; stdlib only.

Albums (same folder + album tag) whose tracks carry different artists but no / inconsistent album artist, so Rune
scatters them across artists. Suggests an album artist: the main artist when feature credits explain the spread,
'Various Artists' for true compilations. Fix with `bin/rune tags <files> --albumartist X` (dry run first).
"""
from collections import Counter, defaultdict

import scanutil as su

VA = "Various Artists"


def _suggest(items):
    """-> (kind, suggested album artist). items: [(rel, info)]."""
    arts = Counter(su.primary_artist(su.tagged(i, "artist")) for _, i in items)
    arts.pop("", None)
    n = len(items)
    if not arts:
        return "unknown", ""
    top, c = arts.most_common(1)[0]
    shown = Counter(su.FEAT.sub("", su.tagged(i, "artist")).strip() for _, i in items if su.primary_artist(su.tagged(i, "artist")) == top)
    if c / n >= 0.6 or len(arts) == 1:
        return "features", shown.most_common(1)[0][0]
    return "compilation", VA


def report(index, canon=None, min_tracks=2):
    albums = defaultdict(list)
    n = 0
    for rel, info in su.tracks(index, canon):
        n += 1
        if su.tagged(info, "album"):
            albums[(su.album_dir(rel), su.album_key(su.tagged(info, "album")))].append((rel, info))
    out = []
    for (d, ak), items in albums.items():
        if len(items) < min_tracks:
            continue
        aas = Counter(su.tagged(i, "albumartist") for _, i in items)
        arts = {su.fold(su.tagged(i, "artist")) for _, i in items} - {""}
        va_spelled = [a for a in aas if a and su.is_va(a) and a != VA]
        problems = []
        if va_spelled:
            problems.append(f"'Various Artists' spelled {', '.join(repr(a) for a in va_spelled)}")
        real = {a for a in aas if a}
        folded = {su.fold(a) for a in real}
        if len(folded) > 1 and not folded <= {su.fold(v) for v in su.VA_NAMES}:
            problems.append("album artist differs between tracks")
        elif len(real) > 1 and not va_spelled:
            problems.append("album artist spelled differently between tracks")
        if aas.get("") and len(arts) > 1:
            problems.append(f"{aas['']} of {len(items)} tracks have no album artist and artists differ")
        elif aas.get("") and real:
            problems.append(f"{aas['']} of {len(items)} tracks have no album artist")
        if not problems:
            continue
        kind, sug = _suggest(items)
        if real and all(su.is_va(a) for a in real):
            kind, sug = "compilation", VA
        tg = items[0][1]["tags"]
        out.append({"folder": d, "album": tg.get("album"), "tracks": len(items), "kind": kind, "suggested": sug, "problems": problems,
                    "album_artists": dict(aas), "artists": sorted({su.tagged(i, "artist") for _, i in items})[:12],
                    "fix": su.tags_cmd(sorted(r for r, _ in items), albumartist=sug)})
    out.sort(key=lambda a: (-a["tracks"], a["folder"]))
    cnt = Counter(a["kind"] for a in out)
    return {"total": n, "albums": out, "counts": {"albums": len(out), **cnt}}


def format_text(rep, limit=25):
    c = rep["counts"]
    lines = [f"{rep['total']} songs; {c['albums']} albums need an album-artist look: "
             + ", ".join(f"{k} {v}" for k, v in c.items() if k != "albums")]
    for a in (rep["albums"] if not limit else rep["albums"][:limit]):
        lines.append(f"\n{a['folder']}  [{a['album']}] {a['tracks']} tracks ({a['kind']})\n    suggest album artist: {a['suggested'] or '?'}\n    "
                     + "; ".join(a["problems"]) + f"\n    artists: {', '.join(a['artists'][:6])}")
    if limit and len(rep["albums"]) > limit:
        lines.append(f"\n... {len(rep['albums']) - limit} more (--all)")
    return "\n".join(lines)
