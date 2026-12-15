"""Cover art quality (#68). Read-only; stdlib only (ffprobe is used for embedded pictures when it is installed).

Per album folder: where does its cover come from (a cleanup.json `album_art` rule, a folder image named cover/folder/front/..., or a
picture embedded in the tracks) and is it any good?
  missing    no cover from any of those
  lowres     shorter side under 500 px (phones show covers up to ~1000 px)
  nonsquare  sides differ by more than 5%
Fix: drop a better image in the album folder as cover.jpg (copied to the card on the next send), or add an `album_art` rule
(file in data/art/ + "Artist/Album": "file.jpg" in data/cleanup.json). Nothing is changed here.
"""
import re
import shutil
import struct
import subprocess
from collections import defaultdict
from pathlib import Path

import cleanup
import scanutil as su

NEEDS_CTX = True
IMG = (".jpg", ".jpeg", ".png", ".webp")
COVERS = ("cover", "folder", "front", "albumart", "album")
MIN_SIDE = 500


def image_size(data):
    """(width, height) from the first bytes of a JPEG / PNG / WebP (VP8X, VP8L, VP8), or None."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", data[16:24])
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                m = data[i + 1]
                if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                    i += 2
                    continue
                n = struct.unpack(">H", data[i + 2:i + 4])[0]
                if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h
                i += 2 + n
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            k = data[12:16]
            if k == b"VP8X":
                return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
            if k == b"VP8L":
                b = int.from_bytes(data[21:25], "little")
                return (b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1
            if k == b"VP8 ":
                return struct.unpack("<HH", data[26:30])[0] & 0x3FFF, struct.unpack("<HH", data[26:30])[1] & 0x3FFF
    except (struct.error, IndexError):
        pass
    return None


def file_size_px(path):
    try:
        with open(path, "rb") as f:
            return image_size(f.read(256 * 1024))
    except OSError:
        return None


def embedded_size(path, cache):
    """Dimensions of the picture embedded in a track (ffprobe), cached per file stamp."""
    if not shutil.which("ffprobe"):
        return None
    try:
        st = su.stamp(path)
    except OSError:
        return None
    hit = cache.get(str(path))
    if hit and hit["stamp"] == st:
        return tuple(hit["px"]) if hit["px"] else None
    px = None
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    m = re.match(r"(\d+),(\d+)", r.stdout.strip())
    if m:
        px = (int(m.group(1)), int(m.group(2)))
    cache[str(path)] = {"stamp": st, "px": px}
    return px


def report(index, canon=None, src=None):
    src = Path(src) if src else None
    albums = defaultdict(list)
    total = 0
    for rel, info in su.tracks(index, canon):
        total += 1
        albums[su.album_dir(rel)].append((rel, info))
    cache = su.load_cache("cover-dims.json")
    dirty, items = False, []
    for folder, tr in sorted(albums.items()):
        px, source = None, None
        art = cleanup.art_file(folder)
        if art:
            px, source = file_size_px(art), f"album_art rule ({Path(art).name})"
        if not px and src:
            try:
                names = sorted(n.name for n in (src / folder).iterdir() if n.suffix.lower() in IMG and n.stem.lower() in COVERS)
            except OSError:
                names = []
            if names:
                px, source = file_size_px(src / folder / names[0]), names[0]
        if not px:
            pic = next((r for r, i in tr if i.get("pic")), None)
            if pic and src:
                before = len(cache)
                px, source = embedded_size(src / pic, cache), "embedded"
                dirty |= len(cache) != before
            elif pic:
                source = "embedded"
            elif not (art or source):
                source = None
        tg = tr[0][1].get("tags") or {}
        label = f"{tg.get('albumartist') or tg.get('artist') or '?'} — {tg.get('album') or folder}"
        if not source:
            items.append({"kind": "missing", "where": folder, "what": f"{label}: no cover (no folder image, rule or embedded picture)",
                          "suggest": f"add {folder}/cover.jpg, or an album_art rule in data/cleanup.json"})
        elif px:
            w, h = px
            if min(w, h) < MIN_SIDE:
                items.append({"kind": "lowres", "where": folder, "what": f"{label}: {w}x{h} ({source})",
                              "suggest": f"find a >= {MIN_SIDE}px cover; save it as {folder}/cover.jpg (or an album_art rule)"})
            elif abs(w - h) / max(w, h) > 0.05:
                items.append({"kind": "nonsquare", "where": folder, "what": f"{label}: {w}x{h} ({source})",
                              "suggest": "crop or replace with a square cover (players crop non-square art unevenly)"})
    if dirty:
        su.save_cache("cover-dims.json", cache)
    order = {"missing": 0, "lowres": 1, "nonsquare": 2}
    items.sort(key=lambda i: (order[i["kind"]], i["where"]))
    return su.counted(items, total, albums=len(albums))


def format_text(rep, limit=25):
    return su.format_items(rep, f"cover art over {rep['albums']} albums", limit)
