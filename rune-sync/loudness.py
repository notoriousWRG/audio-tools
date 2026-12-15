"""Loudness / ReplayGain on the desktop (#73). Stdlib + ffmpeg (ebur128 filter, for the scan only).

`rune loudness` measures every track once (integrated LUFS + true peak), cached by file size+mtime in
~/.cache/rune-sync/loudness.json, so only new or changed files are measured on later runs. From that:
  track gain  = -18 LUFS (ReplayGain 2.0 reference) - the track's loudness, in dB
  album gain  = the same for the album as a whole (duration-weighted energy mean of its tracks), which keeps an album's own dynamics
The gains go into library.json (`gain`, `album_gain`, `peak` per track, additive: older apps ignore them), so a phone can level-match
without re-encoding; no audio or tag in the files is touched. `rune check loudness` reports what is unmeasured or worth a look:
  clipping   applying the gain would push the true peak over 0 dBFS (a player needs a limiter, or should apply less)
  outlier    an album more than 8 dB away from the reference: very quiet, or very loud
  mismatch   a track more than 7 dB from the rest of its album
"""
import math
import re
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import scanutil as su

NEEDS_CTX = True
CACHE = "loudness.json"
REF = -18.0


def measure(path):
    """-> {"lufs": float, "peak": dBFS true peak} for one file, or {"err": ...}."""
    r = subprocess.run(["ffmpeg", "-nostats", "-hide_banner", "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True)
    s = r.stderr.split("Summary:")[-1]
    i, p = re.search(r"I:\s+(-?[\d.]+|-inf)\s+LUFS", s), re.search(r"Peak:\s+(-?[\d.]+|-inf)\s+dBFS", s)
    if not i or not p or i.group(1) == "-inf":
        return {"err": "no loudness (silent or unreadable)"}
    return {"lufs": float(i.group(1)), "peak": float(p.group(1)) if p.group(1) != "-inf" else -99.0}


def scan(index, canon, src, jobs=4, progress=None, limit=None):
    """Measure what is not cached yet (resumable: saved every 50 files). Returns (measured now, total to do)."""
    cache = su.load_cache(CACHE)
    todo = []
    for rel, info in su.tracks(index, canon):
        st = su.idx_stamp(info)
        if not (cache.get(rel) and cache[rel]["stamp"] == st):
            todo.append((rel, st))
    if limit:
        todo = todo[:limit]
    done = 0

    def work(t):
        return t[0], {"stamp": t[1], **measure(Path(src) / t[0])}
    with ThreadPoolExecutor(jobs) as ex:
        for rel, res in ex.map(work, todo):
            cache[rel] = res
            done += 1
            if done % 50 == 0:
                su.save_cache(CACHE, cache)
                if progress:
                    progress(done, len(todo))
    if todo:
        su.save_cache(CACHE, cache)
    return done, len(todo)


def table(index, canon=None, cache=None):
    """{rel: {"gain", "album_gain", "peak", "lufs"}} for every measured track (twins resolve to their canonical file)."""
    cache = su.load_cache(CACHE) if cache is None else cache
    albums = defaultdict(list)
    for rel, info in su.tracks(index, canon):
        m = cache.get(rel)
        if m and "lufs" in m:
            albums[su.album_dir(rel)].append((rel, info.get("dur") or 1, m))
    out = {}
    for folder, tr in albums.items():
        w = sum(d for _, d, _ in tr)
        alb = 10 * math.log10(sum(d * 10 ** (m["lufs"] / 10) for _, d, m in tr) / w)
        for rel, _, m in tr:
            out[rel] = {"gain": round(REF - m["lufs"], 1), "album_gain": round(REF - alb, 1), "peak": m["peak"], "lufs": m["lufs"]}
    for rel, info in index.items():                  # lossy/lossless twins share their canonical copy's numbers
        c = (canon or {}).get(rel, rel)
        if c != rel and c in out:
            out[rel] = out[c]
    return out


def report(index, canon=None, src=None, cache=None):
    tbl = table(index, canon, cache)
    rows = list(su.tracks(index, canon))
    items, albums = [], defaultdict(list)
    for rel, info in rows:
        if rel in tbl:
            albums[su.album_dir(rel)].append((rel, tbl[rel]))
    for rel, t in tbl.items():
        if rel in index and (canon or {}).get(rel, rel) == rel and t["gain"] > 0 and t["peak"] + t["gain"] > 0:
            items.append({"kind": "clipping", "where": rel, "what": f"+{t['gain']:.1f} dB would push the {t['peak']:.1f} dBFS true peak to {t['peak'] + t['gain']:+.1f}",
                          "suggest": "play it with a limiter, or cap the boost at " + f"{-t['peak']:.1f} dB"})
    for folder, tr in sorted(albums.items()):
        ag = tr[0][1]["album_gain"]
        if abs(ag) > 8:
            items.append({"kind": "outlier", "where": folder, "what": f"album is {-ag:+.1f} dB from the {REF:.0f} LUFS reference ({'quiet' if ag > 0 else 'loud'})",
                          "suggest": "normal for a very quiet or very loud master; the album gain evens it out on the phone"})
        if len(tr) >= 3:
            for rel, t in tr:
                if abs(t["gain"] - t["album_gain"]) > 7:
                    items.append({"kind": "mismatch", "where": rel, "what": f"track is {t['lufs']:.1f} LUFS, {abs(t['gain'] - t['album_gain']):.0f} dB off the rest of its album",
                                  "suggest": "an intro/skit or a different master; track gain would lift or cut it (album gain keeps it as the artist made it)"})
    order = {"clipping": 0, "mismatch": 1, "outlier": 2}
    items.sort(key=lambda i: (order[i["kind"]], i["where"]))
    measured = sum(1 for rel, _ in rows if rel in tbl)
    notes = [f"{measured} of {len(rows)} tracks measured" + ("" if measured == len(rows) else "; run `rune loudness` to measure the rest (about 1 s per track, resumable)")]
    return su.counted(items, len(rows), measured=measured, notes=notes)


def format_text(rep, limit=25):
    return su.format_items(rep, "loudness", limit)
