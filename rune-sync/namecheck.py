"""Filename / folder hygiene (#72). Read-only; stdlib only. Nothing is renamed or moved.

  unsafe    names FAT/exFAT or MTP (Android file transfer) can refuse or mangle: < > : " / \\ | ? * or control characters,
            a trailing space or dot, Windows device names (CON, NUL, COM1 ...), a name over 255 characters, a path over 240
  odd       a name that is not Unicode NFC (macOS-style decomposed accents), leading/trailing/double spaces, a leading dot,
            characters outside the basic plane (emoji): legal, but they break matching between machines
  mismatch  the Artist/Album folder disagrees with what the tags say (compared loosely: case, punctuation, 'The', editions)
"""
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import PurePosixPath

import cleanup
import scanutil as su

BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
DEVICE = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$", re.I)
YEAR = re.compile(r"\s*[\(\[]\d{4}[\)\]]\s*$|^\d{4}\s*[-–.]\s*")


def problems(name, is_file=False):
    stem = PurePosixPath(name).stem if is_file else name        # (the device-name rule looks at the stem: NUL.txt is as bad as NUL)
    unsafe, odd = [], []
    if BAD.search(name):
        unsafe.append("character(s) " + "".join(sorted(set(BAD.findall(name)))).replace("\x00", "") + " not allowed on FAT/MTP")
    if name != name.rstrip(" ."):
        unsafe.append("ends in a space or dot")
    if DEVICE.match(stem):
        unsafe.append("Windows device name")
    if len(name) > 255:
        unsafe.append(f"{len(name)} characters (limit 255)")
    if unicodedata.normalize("NFC", name) != name:
        odd.append("not Unicode NFC (decomposed accents)")
    if name != name.strip() or "  " in name:
        odd.append("stray or double spaces")
    if name.startswith("."):
        odd.append("starts with a dot")
    if any(ord(c) > 0xFFFF for c in name):
        odd.append("characters outside the basic plane (emoji)")
    return unsafe, odd


def report(index, canon=None):
    items, total, seen = [], 0, set()
    albums = defaultdict(list)
    for rel, info in su.tracks(index, canon):
        total += 1
        parts = PurePosixPath(rel).parts
        if len(rel) > 240:
            items.append({"kind": "unsafe", "where": rel, "what": f"path is {len(rel)} characters", "suggest": "shorten a folder or file name (limit used here: 240)"})
        for i, p in enumerate(parts):
            path = "/".join(parts[:i + 1])
            if path in seen:
                continue
            seen.add(path)
            unsafe, odd = problems(p, is_file=i == len(parts) - 1)
            for kind, ps in (("unsafe", unsafe), ("odd", odd)):
                if ps:
                    items.append({"kind": kind, "where": path, "what": "; ".join(ps),
                                  "suggest": "rename it" + (" (the card copy keeps its own safe name; this is the library name)" if kind == "unsafe" else "")})
        if len(parts) >= 3:
            albums[su.album_dir(rel)].append(info)
    for folder, infos in albums.items():
        parts = PurePosixPath(folder).parts
        if len(parts) < 2:
            continue
        artist_f, album_f = parts[0], parts[1]
        tg = [i.get("tags") or {} for i in infos]
        aa = Counter(t.get("albumartist") or t.get("artist") or "" for t in tg).most_common(1)[0][0]
        alb = Counter(t.get("album") or "" for t in tg).most_common(1)[0][0]
        if aa and not su.is_va(aa) and not (cleanup.artist_key(artist_f) == cleanup.artist_key(cleanup.fix(aa)) or cleanup.artist_key(artist_f) == cleanup.artist_key(aa)
                       or (su.is_va(aa) and su.is_va(artist_f))):
            items.append({"kind": "mismatch", "where": folder, "what": f"artist folder '{artist_f}' but the tags say '{aa}' ({len(infos)} tracks)",
                          "suggest": f"rename the folder to '{aa}' or retag the album artist (bin/rune tags … --albumartist)"})
        keys = {su.album_key(album_f), su.album_key(YEAR.sub("", album_f)), su.fold(album_f), su.fold(YEAR.sub("", album_f))}
        if alb and su.album_key(alb) not in keys and su.fold(alb) not in keys:
            items.append({"kind": "mismatch", "where": folder, "what": f"album folder '{album_f}' but the tags say '{alb}' ({len(infos)} tracks)",
                          "suggest": f"rename the folder to '{alb}' or retag the album"})
    order = {"unsafe": 0, "mismatch": 1, "odd": 2}
    items.sort(key=lambda i: (order[i["kind"]], i["where"]))
    return su.counted(items, total)


def format_text(rep, limit=25):
    return su.format_items(rep, "folder and file names", limit)
