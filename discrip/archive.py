"""Per-disc archive files (disc.toc, disc.cue, info.json) and the library catalog."""
import csv
import json
from datetime import datetime
from pathlib import Path

from .metadata.cdtext import FRAMES, Toc


def _cue_time(sectors: int) -> str:
    m, rest = divmod(sectors, 60 * FRAMES)
    s, f = divmod(rest, FRAMES)
    return f"{m:02}:{s:02}:{f:02}"


def cue_sheet(toc: Toc, info, files: dict[int, str]) -> str:
    """Cue referencing the per-track FLACs. cdparanoia appends each gap to the previous track, so
    every file starts at INDEX 01 00:00:00."""
    q = lambda s: '"' + s.replace('"', "'") + '"'  # noqa: E731
    lines = []
    if info.values.get("artist"):
        lines.append(f"PERFORMER {q(info.values['artist'])}")
    lines.append(f"TITLE {q(info.values.get('title') or '')}")
    n = 0
    for tr in info.tracks:
        if tr.number not in files:
            continue
        n += 1
        lines += [f"FILE {q(files[tr.number])} WAVE", f"  TRACK {n:02} AUDIO", f"    TITLE {q(tr.title)}"]
        if info.values.get("artist"):
            lines.append(f"    PERFORMER {q(info.values['artist'])}")
        lines.append("    INDEX 01 00:00:00")
    return "\n".join(lines) + "\n"


def track_entry(t, info) -> dict:
    tr = info.tracks[t.number - 1]
    return {"track": t.number, "title": tr.title, "start_lba": tr.start, "sectors": tr.length,
            "samples": t.samples, "pcm_md5": t.md5, "pcm_crc32": t.crc32, "status": t.status,
            "suspect": t.suspect, "read_crcs": [r.crc32 for r in t.reads],
            "warnings": [r.warnings for r in t.reads if r.warnings]}


def verify_label(statuses: dict[int, str]) -> str:
    """One-line verdict for info.json / the catalog from track number -> rip status."""
    bad = [n for n, s in statuses.items() if s in ("best-read", "skipped")]
    if all(s == "imported" for s in statuses.values()):
        return "imported; PCM MD5 match"
    if all(s == "verified" for s in statuses.values()):
        return "double-read OK"
    if not bad:
        return "double-read OK (majority on tracks " + ",".join(str(n) for n, s in statuses.items() if s == "majority") + ")"
    return "NOT VERIFIED: tracks " + ",".join(map(str, bad))


def write_info(dest: Path, info, results, verify: str, toc: Toc, now: datetime, extra: dict | None = None):
    data = {
        "ripped": now.isoformat(timespec="seconds"),
        "tool": "discrip 0.1",
        "type": info.values.get("type"),
        "metadata": {k: info.values.get(k) for k in info.values},
        "sources": info.sources,
        "disc_ids": info.ids,
        "cdtext": {"disc": toc.text, "tracks": {t.number: t.text for t in toc.tracks}},
        "cover": info.cover,
        "verify": verify,
        "tracks": [track_entry(t, info) for t in results],
        **(extra or {}),
    }
    (dest / "info.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


CATALOG_COLS = ["date", "discid", "mb_discid", "type", "title", "disc", "disc_total", "tracks", "length", "path", "verify"]


def append_catalog(root: Path, row: dict):
    path = root / ".discrip" / "catalog.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, CATALOG_COLS)
        if new:
            w.writeheader()
        w.writerow(row)
