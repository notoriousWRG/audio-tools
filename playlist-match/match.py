#!/usr/bin/env python3
"""Match Exportify CSVs against the music library; write report.json (and m3u when --write).

    python3 playlist-match/match.py CSV_DIR [--lib DIR] [--out DIR] [--write]

--write puts <lib>/_playlists/Name.m3u (master copy, real extensions, paths relative ../Artist/...).
No phone variants: phone-sync generates the card copy when a playlist is added to the device.
report.json lands in --out; playlist-match/issues.py turns it into one GitHub issue per playlist.
"""
import argparse, csv, json, re, sys, unicodedata, subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import importlib.util
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "phone-sync"))   # phonesync.py imports sibling modules
spec = importlib.util.spec_from_file_location("phonesync", HERE.parent / "phone-sync" / "phonesync.py")
ps = importlib.util.module_from_spec(spec); spec.loader.exec_module(ps)

ap = argparse.ArgumentParser()
ap.add_argument("csvs", type=Path, help="folder of Exportify CSVs")
ap.add_argument("--lib", type=Path, default=Path(ps.DEFAULT_SRC))
ap.add_argument("--out", type=Path, default=Path("."), help="where report.json goes")
ap.add_argument("--write", action="store_true")
a = ap.parse_args()
LIB, CSVS, OUT, WRITE = a.lib, a.csvs, a.out, a.write
AUDIO = ps.AUDIO

cache = json.load(open(Path.home() / ".cache/phone-sync/index.json"))


def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return s.strip()


def loose(s):
    s = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", s)                     # (feat. x), [Remastered]
    s = re.sub(r"\s-\s.*(remaster|version|mix|edit|mono|stereo|feat|live).*$", "", s, flags=re.I)
    s = re.sub(r"\b(feat|ft|featuring)\b.*$", "", s, flags=re.I)
    return norm(s)


def file_title(name):
    stem = Path(name).stem
    stem = re.sub(r"^\s*(\d+[-.]\s*)?\d+[\s._-]+", "", stem)          # "01 ", "1-02 ", "01. "
    return stem


# --- index library
files = []
for p in LIB.rglob("*"):
    if p.is_file() and p.suffix.lower() in AUDIO and not p.name.startswith("."):
        rel = str(p.relative_to(LIB))
        if rel.startswith("_spotify_data/"):
            continue
        files.append(rel)
print("library files:", len(files))

by_strict = defaultdict(list)
by_loose = defaultdict(list)
for rel in files:
    t = file_title(rel.split("/")[-1])
    by_strict[norm(t)].append(rel)
    by_loose[loose(t)].append(rel)

meta = {}


def get_meta(rel):
    if rel in meta:
        return meta[rel]
    m = cache.get(rel)
    if not m or "codec" not in m:
        m = ps.probe(LIB / rel)
    meta[rel] = m
    return m


def artist_ok(rel, artists, album, need_artist=False):
    parts = [norm(x) for x in rel.split("/")[:-1]]
    pathn = " ".join(parts)
    fn = norm(rel.split("/")[-1])
    for a in artists:
        a = norm(a)
        if not a:
            continue
        if a in pathn or a in fn:
            return True
        a2 = re.sub(r"^the ", "", a)
        if a2 and a2 in pathn:
            return True
    if need_artist:      # same album name under another artist is a different recording
        return False
    alb = norm(album)
    return bool(alb) and any(alb == p or alb in p for p in parts[1:])


import difflib


def fuzzy(title, artists, album):
    """Last resort for slightly-different names: similar title inside a file whose path matches the artist/album."""
    lt = loose(title)
    if len(lt) < 4:
        return None
    best, score = None, 0.0
    lt_digits = re.findall(r"\d+", lt)
    for rel in files:
        if not artist_ok(rel, artists, album, need_artist=True):
            continue
        ft = loose(file_title(rel.split("/")[-1]))
        if not ft:
            continue
        r = 1.0 if lt.replace(' ', '') == ft.replace(' ', '') else difflib.SequenceMatcher(None, lt, ft).ratio()   # P.T.L. vs PTL
        a, b = (lt, ft) if len(lt) <= len(ft) else (ft, lt)
        # one title fully contained in the other (e.g. "Hallelujah" vs "Hallelujah Live Version"), min 2 words/10 chars
        if r < 0.86 and a in b and len(a) >= 10:
            r = 0.86
        fd = re.findall(r"\d+", ft)
        if lt_digits and fd and lt_digits != fd:      # "No. 0" vs "No 1" are different songs
            continue
        if "/" in title and r < 0.9:                   # medley/mashup titles: don't match just one half
            continue
        if r > score:
            best, score = rel, r
    return (best, round(score, 2)) if score >= 0.86 else None


def find(row):
    title = row["Track Name"]
    artists = [x.strip() for x in re.split(r";", row["Artist Name(s)"]) if x.strip()]
    artists += [x.strip() for x in re.split(r";", row["Album Artist Name(s)"]) if x.strip()]
    album = row["Album Name"]
    cands = []
    for idx, key in ((by_strict, norm(title)), (by_loose, loose(title))):
        cands = [r for r in idx.get(key, []) if artist_ok(r, artists, album)]
        if cands:
            break
    if not cands:
        fz = fuzzy(title, artists, album)
        if fz:
            return fz[0], ("fuzzy", fz[1])
        return None, None
    want = int(row["Track Duration (ms)"] or 0) / 1000
    best = min(cands, key=lambda r: abs(get_meta(r)["dur"] - want))
    return best, ("exact", abs(get_meta(best)["dur"] - want))


def pretty(stem):
    s = re.sub(r"\s+", " ", stem.replace("_", " ")).strip().title()
    return s.replace("(Clean)", "(clean)")


report = {}
for csvf in sorted(CSVS.glob("*.csv")):
    with open(csvf, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    matched, missing, uncertain, fuzzies = [], [], [], []
    for row in rows:
        rel, diff = find(row)
        item = {"title": row["Track Name"], "artist": row["Artist Name(s)"].replace(";", ", "),
                "album": row["Album Name"], "uri": row["Track URI"]}
        if rel is None:
            missing.append(item)
        else:
            kind, val = diff
            item.update(rel=rel)
            if kind == "fuzzy":
                item.update(fuzzy=val); fuzzies.append(item)
            matched.append(item)  # runtime differences are ignored: same song, different cut
    report[csvf.stem] = {"total": len(rows), "matched": matched, "missing": missing + uncertain,
                         "uncertain": uncertain, "fuzzy": fuzzies}
json.dump(report, open(OUT / "report.json", "w"), indent=1)

print(f"{'playlist':40} total  have  missing  (fuzzy)")
for k, v in report.items():
    print(f"{k:40} {v['total']:5} {len(v['matched']):5} {len(v['missing']):7}  ({len(v['fuzzy'])})")
tot = sum(v["total"] for v in report.values()); hav = sum(len(v["matched"]) for v in report.values())
print("TOTAL", tot, "have", hav)

if WRITE:
    pdir = LIB / "_playlists"
    pdir.mkdir(exist_ok=True)
    for k, v in report.items():
        if not v["matched"]:
            continue
        name = pretty(k)
        lines = ["#EXTM3U"] + ["../" + it["rel"] for it in v["matched"]]
        (pdir / f"{name}.m3u").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("wrote to", pdir)
