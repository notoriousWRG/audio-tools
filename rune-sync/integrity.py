"""File integrity (#74). Read-only; stdlib + ffmpeg (deep mode only).

Quick checks, from the index only (instant, run every time):
  empty     zero bytes
  short     under 1 s long: usually a stub or cut-off file
Deep checks (`rune check integrity --deep`, minutes: every file is decoded once with ffmpeg; results are cached by file size+mtime
so a re-run only does new or changed files, and any cached result is shown without --deep):
  corrupt   ffmpeg reported decode errors, or the first bytes are not that format (unfinished download, wrong file renamed)
  truncated what decodes is more than 2 s (and 2 %) shorter than the length the file's header claims
Files are never repaired, moved or deleted.
"""
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import importer
import scanutil as su

NEEDS_CTX = True
CACHE = "integrity.json"


def decode(path):
    """-> {"err": first ffmpeg complaint or "", "dec": decoded seconds}."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostats", "-i", str(path), "-f", "null", "-", "-progress", "pipe:1"], capture_output=True, text=True)
    us = re.findall(r"out_time_us=(\d+)", r.stdout)
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    return {"err": (lines[0][:160] + (f" (+{len(lines) - 1} more)" if len(lines) > 1 else "")) if lines else "", "dec": round(int(us[-1]) / 1e6, 1) if us else 0.0}


def report(index, canon=None, src=None, deep=False, jobs=4, progress=None):
    src = Path(src) if src else None
    cache = su.load_cache(CACHE)
    rows = list(su.tracks(index, canon))
    items, quick = [], set()
    todo = []
    for rel, info in rows:
        st = su.idx_stamp(info)
        if not st[0]:
            items.append({"kind": "empty", "where": rel, "what": "zero bytes", "suggest": "re-download or re-rip it; the library copy is unusable"})
            quick.add(rel)
            continue
        if (info.get("dur") or 0) < 1:
            items.append({"kind": "short", "where": rel, "what": f"{info.get('dur') or 0:.1f} s long", "suggest": "a stub or cut-off file: replace it if the song should be longer"})
            quick.add(rel)
            continue
        hit = cache.get(rel)
        if hit and hit["stamp"] == st:
            _judge(items, rel, info, hit)
        elif src:
            todo.append((rel, src / rel, st))
    if deep and todo:
        def work(t):
            rel, p, st = t
            if importer.looks_broken(p):                    # wrong or all-zero first bytes: no need to decode
                return rel, {"stamp": st, "err": "not valid audio at the first bytes (unfinished download or wrong file?)", "dec": 0.0}
            return rel, {"stamp": st, **decode(p)}
        done = 0
        with ThreadPoolExecutor(jobs) as ex:
            for rel, res in ex.map(work, todo):
                cache[rel] = res
                _judge(items, rel, index[rel], res)
                done += 1
                if progress and done % 50 == 0:
                    progress(done, len(todo))
                    su.save_cache(CACHE, cache)             # resumable: an interrupted run keeps what it finished
        su.save_cache(CACHE, cache)
        todo = []
    checked = sum(1 for rel, _ in rows if rel in cache or rel in quick)
    order = {"empty": 0, "corrupt": 1, "truncated": 2, "short": 3}
    items.sort(key=lambda i: (order[i["kind"]], i["where"]))
    notes = [] if checked >= len(rows) else [f"deep check: {checked} of {len(rows)} files decoded so far; run `rune check integrity --deep` to do the other {len(rows) - checked} (resumable)."]
    return su.counted(items, len(rows), checked=checked, notes=notes)


def _judge(items, rel, info, res):
    dur = info.get("dur") or 0
    if res["err"]:
        items.append({"kind": "corrupt", "where": rel, "what": f"decode errors: {res['err']}", "suggest": "re-download or re-rip; it may skip or stop mid-song"})
    elif dur and res["dec"] and dur - res["dec"] > max(2, 0.02 * dur):
        items.append({"kind": "truncated", "where": rel, "what": f"header says {dur:.0f} s but only {res['dec']:.0f} s decodes", "suggest": "the file is cut short: re-download or re-rip it"})


def format_text(rep, limit=25):
    return su.format_items(rep, "file integrity", limit)
