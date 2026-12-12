"""dvdauthor XML, VIDEO_TS authoring and ISO building."""
import xml.etree.ElementTree as ET
from pathlib import Path

from .. import runner


def mmss(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60}:{s % 60:02}"


def chapters(seconds: float, every_min: int) -> str:
    if every_min <= 0:
        return "0"
    marks = [0]
    t = every_min * 60
    while t < seconds - 30:  # no chapter in the last 30 seconds
        marks.append(t)
        t += every_min * 60
    return ",".join(mmss(m) if m else "0" for m in marks)


def authoring_xml(titles: list[tuple[Path, float]], dest: Path, std: str, aspect: str,
                  chapter_min: int = 5) -> str:
    """One titleset, one title per file, each chaining on to the next; the last one stops."""
    root = ET.Element("dvdauthor", dest=str(dest))
    ET.SubElement(root, "vmgm")
    ts = ET.SubElement(ET.SubElement(root, "titleset"), "titles")
    ET.SubElement(ts, "video", format=std, aspect=aspect,
                  **({"widescreen": "nopanscan"} if aspect == "16:9" else {}))
    ET.SubElement(ts, "audio", format="ac3", lang="en")
    for n, (mpg, secs) in enumerate(titles, 1):
        pgc = ET.SubElement(ts, "pgc")
        ET.SubElement(pgc, "vob", file=str(mpg), chapters=chapters(secs, chapter_min))
        if n < len(titles):
            ET.SubElement(pgc, "post").text = f"jump title {n + 1};"
    ET.indent(root)
    return ET.tostring(root, encoding="unicode")


def author(xml_path: Path, dest: Path, std: str) -> None:
    runner.run(["dvdauthor", "-x", xml_path], env=_env(std))


def _env(std: str) -> dict:
    import os
    return {**os.environ, "VIDEO_FORMAT": std.upper()}


def volume_id(title: str) -> str:
    keep = "".join(c if c.isalnum() else "_" for c in title.upper())
    return keep[:32] or "DVD"


def build_iso(video_dir: Path, iso: Path, title: str) -> int:
    """`video_dir` holds VIDEO_TS (and an empty AUDIO_TS); returns the ISO size in bytes."""
    runner.run(["genisoimage", "-dvd-video", "-udf", "-V", volume_id(title), "-o", iso, video_dir])
    return iso.stat().st_size
