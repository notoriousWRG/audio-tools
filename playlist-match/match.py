#!/usr/bin/env python3
"""Match Exportify CSVs against the music library; write report.json (and m3u when --write).

    python3 playlist-match/match.py CSV_DIR [--lib DIR] [--out DIR] [--write]

--write puts <lib>/_playlists/Name.m3u (master copy, real extensions, paths relative ../Artist/...).
No phone variants: phone-sync generates the card copy when a playlist is added to the device.
report.json lands in --out; playlist-match/issues.py turns it into one GitHub issue per playlist.
"""
import argparse, csv, json, sys
from pathlib import Path

import importlib.util
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "phone-sync"))   # phonesync.py imports sibling modules
spec = importlib.util.spec_from_file_location("phonesync", HERE.parent / "phone-sync" / "phonesync.py")
ps = importlib.util.module_from_spec(spec); spec.loader.exec_module(ps)
import spotify   # shared matcher (phone-sync/spotify.py)

ap = argparse.ArgumentParser()
ap.add_argument("csvs", type=Path, help="folder of Exportify CSVs")
ap.add_argument("--lib", type=Path, default=Path(ps.DEFAULT_SRC))
ap.add_argument("--out", type=Path, default=Path("."), help="where report.json goes")
ap.add_argument("--write", action="store_true")
a = ap.parse_args()
LIB, CSVS, OUT, WRITE = a.lib, a.csvs, a.out, a.write
AUDIO = ps.AUDIO

cache = json.load(open(Path.home() / ".cache/phone-sync/index.json"))


# --- index library
files = []
for p in LIB.rglob("*"):
    if p.is_file() and p.suffix.lower() in AUDIO and not p.name.startswith("."):
        rel = str(p.relative_to(LIB))
        if rel.startswith("_spotify_data/"):
            continue
        files.append(rel)
print("library files:", len(files))

meta = {}


def get_meta(rel):
    if rel in meta:
        return meta[rel]
    m = cache.get(rel)
    if not m or "codec" not in m:
        m = ps.probe(LIB / rel)
    meta[rel] = m
    return m


M = spotify.Matcher(files, lambda r: get_meta(r)["dur"])
find, pretty = M.find, spotify.pretty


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
