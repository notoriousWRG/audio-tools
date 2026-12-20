"""Shared helpers for the read-only cleanup scans (dupecheck #69, albumcheck #70, albumartists #71). Stdlib only.

Nothing here touches files. Twins (FLAC + ALAC of the same track) are collapsed through the library's `canon` map,
exactly like metacheck.py, so a scan sees each song once.
"""
import re
import unicodedata
from pathlib import Path

EDITION = re.compile(r"[\(\[\{][^\)\]\}]*\b(deluxe|expanded|explicit|clean|remaster(?:ed)?|anniversary|edition|"
                     r"bonus|special|collector'?s?|super|limited|reissue|version|extended|digital)\b[^\)\]\}]*[\)\]\}]", re.I)
EDITION_TAIL = re.compile(r"\s+[-–:]\s+[^-–:]*\b(deluxe|expanded|remaster(?:ed)?|anniversary|edition|reissue|bonus)\b.*$", re.I)
FEAT = re.compile(r"\s*[\(\[]?\b(?:feat\.?|ft\.?|featuring|with)\b[^\)\]]*[\)\]]?", re.I)
VA_NAMES = {"various artists", "various", "va", "v.a.", "v/a", "varios artistas", "compilation"}
COMPILATION_WORDS = re.compile(r"\b(greatest hits|best of|the best|collection|essentials|anthology|compilation|hits|"
                               r"soundtrack|now that|ultimate|selected|playlist|mix|sampler)\b", re.I)


def fold(s):
    """lowercase, accents and punctuation gone, spaces collapsed: for comparing names, never for display."""
    s = unicodedata.normalize("NFKD", s or "").lower().replace("&", " and ")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w\s]", " ", s).replace("_", " ").split())


DISC = re.compile(r"[\(\[]?\b(?:disc|disk|cd|vinyl|lp)\s*\d+\b[\)\]]?|[\(\[]\s*\d\s*[\)\]]\s*$", re.I)
DISC_DIR = re.compile(r"^(?:disc|disk|cd|vinyl|lp|side)\b|\b(?:disc|disk|cd|vinyl|lp)\s*\d+\s*$|^\d+\s*(?:vinyl|disc|cd)\b", re.I)


def album_dir(rel):
    """Folder of the album: a Disc 1 / CD 2 / Vinyl 01 sub-folder counts as its parent."""
    p = Path(rel).parent
    return str(p.parent if DISC_DIR.search(p.name) and len(p.parts) > 2 else p)


def album_key(album):
    """'Album (Deluxe Edition)' / 'Album [Explicit]' / 'ALBUM' / 'Album (Disc 2)' -> 'album'."""
    a = DISC.sub(" ", EDITION.sub(" ", album or ""))
    a = EDITION_TAIL.sub("", a)
    return fold(a) or fold(album)


def edition_of(album):
    m = EDITION.findall(album or "") or EDITION_TAIL.findall(album or "")
    return ", ".join(sorted({x.lower() for x in m}))


def title_key(title):
    t = FEAT.sub(" ", title or "")
    t = EDITION.sub(" ", t)
    t = re.sub(r"\s+-\s+(?:\d{4}\s+)?(?:remaster(?:ed)?|single version|album version|mono|stereo)\b.*$", "", t, flags=re.I)
    return fold(t) or fold(title)


def primary_artist(name):
    """'A feat. B' / 'A; B' / 'A & B' / 'A, B' -> fold('A')."""
    n = FEAT.sub(" ", name or "")
    n = re.split(r"\s*(?:;|/|,|&|\bx\b|\band\b)\s*", n, maxsplit=1, flags=re.I)[0]
    return fold(n)


def is_va(name):
    return fold(name) in {fold(v) for v in VA_NAMES}


def tracks(index, canon=None):
    """(rel, info) once per song: lossy/lossless twins collapse to their best copy."""
    for rel, info in index.items():
        if canon and canon.get(rel, rel) != rel:
            continue
        yield rel, info


def folder(rel):
    return str(Path(rel).parent)


def fmt(info):
    br = info.get("br") or 0
    c = info.get("codec") or Path("").suffix
    return f"{c} {round(br / 1000)}k" if br and c not in ("flac", "alac") else f"{c} {info.get('bits') or ''}/{round((info.get('sr') or 0) / 1000, 1):g}k".strip()


def tagged(info, key):
    return ((info.get("tags") or {}).get(key) or "")


def is_youtube(info):
    """True for a file imported from YouTube (SOURCE=youtube, #103): it never counts as owning the song."""
    return tagged(info, "source").lower() == "youtube"


def tags_cmd(rels, **kw):
    """The existing-tool command that would fix these files (dry run; add --apply after checking)."""
    flags = " ".join(f'--{k} "{v}"' for k, v in kw.items())
    first = " ".join(f'"{r}"' for r in rels[:3]) + (f" … ({len(rels)} files)" if len(rels) > 3 else "")
    return f"bin/rune tags {first} {flags}"


def format_items(rep, heading, limit=25):
    """Plain-text rendering for the reports whose entries are {kind, where, what, suggest, fix?} (titlecheck, tracknumbers, namecheck, rulecheck)."""
    c = rep["counts"]
    out = [f"{rep['total']} songs: {heading}: {c['items']} to look at" + (" (" + ", ".join(f"{k} {v}" for k, v in c.items() if k != "items") + ")" if len(c) > 1 else "")]
    items = rep["items"] if not limit else rep["items"][:limit]
    for it in items:
        out.append(f"\n[{it['kind']}] {it['where']}\n    {it['what']}\n    -> {it['suggest']}" + (f"\n    {it['fix']}" if it.get("fix") else ""))
    if limit and len(rep["items"]) > limit:
        out.append(f"\n... {len(rep['items']) - limit} more (--all)")
    for note in rep.get("notes", []):
        out.append("\n" + note)
    return "\n".join(out)


def counted(items, total, **extra):
    from collections import Counter
    return {"total": total, "items": items, "counts": {"items": len(items), **Counter(i["kind"] for i in items)}, **extra}


CACHE_DIR = Path.home() / ".cache" / "rune-sync"


def load_cache(name):
    import json
    try:
        return json.loads((CACHE_DIR / name).read_text())
    except Exception:
        return {}


def save_cache(name, data):
    import json
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_DIR / (name + ".part")
    tmp.write_text(json.dumps(data))
    tmp.replace(CACHE_DIR / name)


def stamp(path):
    """(size, mtime) of a file: a cache entry is only valid while this is unchanged."""
    st = Path(path).stat()
    return [st.st_size, int(st.st_mtime)]


def idx_stamp(info):
    """Same as stamp() but from the index (size + mtime recorded at the last scan): no disk access."""
    return [info.get("size") or 0, info.get("mtime") or 0]
