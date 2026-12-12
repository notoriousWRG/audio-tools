"""ffmpeg: one source file to a DVD-compliant MPEG-2/AC-3 program stream."""
from pathlib import Path

from .. import runner
from .probe import Media

# standard -> (width, height, frame rate)
STANDARDS = {"ntsc": (720, 480, "30000/1001"), "pal": (720, 576, "25")}
TARGET_DAR = {"4:3": 4 / 3, "16:9": 16 / 9}
MAX_VBR = 8000


def pick_standard(files: list[Media]) -> str:
    """PAL when most running time is at 25 fps (or 50), otherwise NTSC."""
    pal = sum(m.duration for m in files if abs(m.fps - 25) < 0.5 or abs(m.fps - 50) < 0.5)
    return "pal" if pal > sum(m.duration for m in files) / 2 else "ntsc"


def _even(n: float) -> int:
    return max(2, int(round(n / 2)) * 2)


def geometry(src_dar: float, aspect: str, std: str) -> tuple[int, int]:
    """Size of the picture inside the DVD frame; the rest is padded black."""
    W, H, _ = STANDARDS[std]
    target = TARGET_DAR[aspect]
    if src_dar > target:  # wider than the frame: bars top and bottom
        return W, min(H, _even(H * target / src_dar))
    return min(W, _even(W * src_dar / target)), H  # narrower: bars at the sides


def video_filter(m: Media, aspect: str, std: str) -> str:
    W, H, rate = STANDARDS[std]
    w, h = geometry(m.dar, aspect, std)
    x, y = (W - w) // 2 // 2 * 2, (H - h) // 2 // 2 * 2
    crop = f"crop={m.crop[0]}:{m.crop[1]}:{m.crop[2]}:{m.crop[3]}," if m.crop else ""
    return f"{crop}scale={w}:{h}:flags=lanczos,pad={W}:{H}:{x}:{y}:black,setsar=1,fps={rate},format=yuv420p"


def encode_cmd(m: Media, out: Path, vbr: int, aspect: str, std: str, audio_kbps: int = 192) -> list:
    return [
        "ffmpeg", "-y", "-v", "error", "-stats", "-i", m.path,
        "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
        "-vf", video_filter(m, aspect, std),
        "-c:v", "mpeg2video", "-b:v", f"{vbr}k", "-maxrate", f"{MAX_VBR}k", "-minrate", "1500k",
        "-bufsize", "1835k", "-g", "15" if std == "ntsc" else "12", "-bf", "2",
        "-aspect", aspect, "-c:a", "ac3", "-b:a", f"{audio_kbps}k", "-ar", "48000", "-ac", "2",
        "-f", "dvd", out,
    ]


def encode(m: Media, out: Path, vbr: int, aspect: str, std: str) -> None:
    runner.run(encode_cmd(m, out, vbr, aspect, std))


def shrink_plan(sizes: dict, usable: int, vbr: int) -> tuple[object, int] | None:
    """If the encoded files overshoot `usable` bytes, name the biggest and the lower bitrate to redo it at."""
    total = sum(sizes.values())
    if total <= usable:
        return None
    biggest = max(sizes, key=sizes.get)
    excess = total - usable
    new = int(vbr * (1 - (excess / sizes[biggest]) * 1.1))  # 10% margin
    return biggest, max(new, 1500)
