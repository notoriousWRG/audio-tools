"""ffprobe a video file into the few facts DVD packing and encoding need."""
import dataclasses
import json
import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .. import runner

VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".m4v", ".mpg", ".mpeg", ".ts", ".wmv", ".webm", ".flv"}
ASPECT_CUTOFF = 1.555  # midway between 4:3 and 16:9


@dataclass
class Media:
    path: Path
    title: str
    duration: float
    width: int
    height: int
    dar: float  # display aspect ratio of the picture
    fps: float
    interlaced: bool
    audio_tracks: int
    size: int
    crop: tuple | None = None  # (w, h, x, y) of the real picture when the file has baked-in black bars

    @property
    def aspect(self) -> str:
        return "4:3" if self.dar < ASPECT_CUTOFF else "16:9"


def title_from_name(path: Path) -> str:
    return re.sub(r"\s+", " ", path.stem.replace("_", " ")).strip()


def _frac(s: str) -> Fraction:
    try:
        f = Fraction(s.replace(":", "/"))
    except (ValueError, ZeroDivisionError):
        return Fraction(0)
    return f


def parse(path: Path, data: dict) -> Media:
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise ValueError(f"{path}: no video stream")
    w, h = int(video["width"]), int(video["height"])
    sar = _frac(video.get("sample_aspect_ratio", "1:1")) or Fraction(1)
    dar = float(Fraction(w, h) * sar)
    fps = float(_frac(video.get("avg_frame_rate", "0")) or _frac(video.get("r_frame_rate", "0")) or 0)
    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or video.get("duration") or 0)
    if duration <= 0:
        raise ValueError(f"{path}: unknown duration")
    return Media(
        path=path, title=title_from_name(path), duration=duration, width=w, height=h, dar=dar,
        fps=fps, interlaced=video.get("field_order", "progressive") not in ("progressive", "unknown"),
        audio_tracks=sum(1 for s in data["streams"] if s.get("codec_type") == "audio"),
        size=int(fmt.get("size") or path.stat().st_size))


def probe(path: Path) -> Media:
    out = runner.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path])
    return parse(path, json.loads(out.stdout))


def parse_crop(text: str) -> list[tuple[int, int, int, int]]:
    return [tuple(map(int, m)) for m in re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", text)]


def detect_crop(m: Media, samples=(0.2, 0.5, 0.8), min_gain=0.04) -> tuple | None:
    """Find black bars baked into the picture (e.g. a 4:3 image inside a 16:9 frame).
    Samples a few moments and keeps the union, so dark scenes cannot crop away real picture."""
    boxes = []
    for frac in samples:
        p = runner.run(["ffmpeg", "-v", "info", "-ss", f"{m.duration * frac:.1f}", "-i", m.path, "-t", "4",
                        "-an", "-vf", "cropdetect=limit=32:round=2:reset=0", "-f", "null", "-"], check=False)
        found = parse_crop(p.stderr)
        if found:
            boxes.append(found[-1])
    if not boxes:
        return None
    x0 = min(b[2] for b in boxes)
    y0 = min(b[3] for b in boxes)
    x1 = max(b[2] + b[0] for b in boxes)
    y1 = max(b[3] + b[1] for b in boxes)
    w, h = x1 - x0, y1 - y0
    if w < m.width * 0.5 or h < m.height * 0.5:
        return None  # implausible: leave the picture alone
    if (m.width - w) / m.width < min_gain and (m.height - h) / m.height < min_gain:
        return None
    return (w, h, x0, y0)


def apply_crop(m: Media, crop: tuple | None) -> Media:
    """Return m with the crop set and its display aspect recomputed for the cropped picture."""
    if not crop:
        return m
    w, h, _, _ = crop
    sar = m.dar / (m.width / m.height)
    return dataclasses.replace(m, crop=crop, dar=w / h * sar)


def find_videos(inputs: list[Path]) -> list[Path]:
    files = []
    for p in inputs:
        if p.is_dir():
            files += [f for f in p.rglob("*") if f.is_file() and f.suffix.lower() in VIDEO_EXTS]
        elif p.is_file():
            files.append(p)
        else:
            raise FileNotFoundError(p)
    return files


def natural_key(p: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(p))]


def sort_files(files: list[Path], how: str) -> list[Path]:
    if how == "input":
        return list(files)
    if how == "name":
        return sorted(files, key=lambda p: str(p).lower())
    if how == "mtime":
        return sorted(files, key=lambda p: p.stat().st_mtime)
    return sorted(files, key=natural_key)  # natural
