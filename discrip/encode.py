"""FLAC encode (verified) + Vorbis-comment tagging + cover embedding."""
import os
import shutil
import urllib.request
from datetime import datetime
from pathlib import Path

from mutagen.flac import FLAC, Picture

from . import runner


def encode(wav: Path, out: Path, level: int = 8):
    runner.run(["flac", f"-{level}", "--verify", "--silent", "--force", "-o", out, wav])


def fetch_cover(cover: str | None, dest: Path) -> Path | None:
    """Copy a local file or download a URL to dest; returns None (with a log line) on failure."""
    if not cover:
        return None
    try:
        if cover.startswith(("http://", "https://")):
            req = urllib.request.Request(cover, headers={"User-Agent": "discrip/0.1 (personal music library tool)"})
            with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
                shutil.copyfileobj(r, f)
        else:
            shutil.copyfile(Path(cover).expanduser(), dest)
        return dest
    except (OSError, ValueError) as e:
        runner.log(f"cover unavailable ({cover}): {e}")
        return None


def _picture(path: Path) -> Picture:
    data = path.read_bytes()
    pic = Picture()
    pic.type, pic.desc, pic.data = 3, "Front cover", data
    pic.mime = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
    return pic


def tag(flac: Path, *, info, track, total: int, ids: dict, verify: str, cover: Path | None, now: datetime):
    v = info.values
    audiobook = info.is_audiobook
    f = FLAC(flac)
    tags = {
        "TITLE": track.title,
        "ALBUM": v.get("title"),
        "ARTIST": track.artist or v.get("artist"),
        "ALBUMARTIST": v.get("artist"),
        "TRACKNUMBER": str(track.number),
        "TRACKTOTAL": str(total),
        "DISCNUMBER": str(v.get("disc") or 1),
        "DISCTOTAL": str(v["disc_total"]) if v.get("disc_total") else None,
        "DATE": v.get("year"),
        "GENRE": v.get("genre") or ("Audiobook" if audiobook else None),
        "COMPOSER": v.get("narrator") if audiobook else None,
        "ORGANIZATION": v.get("publisher"),
        "DISCID": ids.get("freedb"),
        "MUSICBRAINZ_DISCID": ids.get("musicbrainz"),
        "CDTOC": ids.get("toc"),
        "COMMENT": f"Ripped by discrip {now:%Y-%m-%d}; verify={verify}",
    }
    for k, val in tags.items():
        if val not in (None, ""):
            f[k] = str(val)
    if cover:
        f.clear_pictures()
        f.add_picture(_picture(cover))
    f.save()
    ts = now.timestamp()
    os.utime(flac, (ts, ts))
