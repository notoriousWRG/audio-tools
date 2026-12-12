"""Classify the disc in the drive; read TOC + CD-Text via cdrdao; compute disc IDs."""
import tempfile
from dataclasses import dataclass
from pathlib import Path

import discid

from . import drive, runner
from .metadata.cdtext import LEADIN, Toc, parse_toc

AUDIO_CD = "audio CD"
ENHANCED_CD = "enhanced CD (audio + data session)"
VIDEO_DVD = "video DVD"
DATA_AUDIO = "data disc with audio files"
DATA = "data disc"
AUDIO_EXT = {".mp3", ".flac", ".wav", ".m4a", ".m4b", ".ogg", ".opus", ".wma", ".aac"}


@dataclass
class DiscIds:
    freedb: str
    musicbrainz: str
    mb_toc: str  # discid "1 28 357514 150 809 ..." string


def freedb_id(starts: list[int], leadout: int) -> str:
    """Classic CDDB id from track start LBAs (without the 150 lead-in) and the leadout LBA."""
    def digit_sum(n):
        return sum(int(c) for c in str(n))
    secs = [(s + LEADIN) // 75 for s in starts]
    n = sum(digit_sum(s) for s in secs)
    t = (leadout + LEADIN) // 75 - secs[0]
    return f"{((n % 255) << 24) | (t << 8) | len(starts):08x}"


def disc_ids(toc: Toc) -> DiscIds:
    audio = toc.audio_tracks
    starts = [t.start for t in audio]
    last_audio_end = audio[-1].start + audio[-1].length
    offsets = [s + LEADIN for s in starts]
    leadout = last_audio_end + LEADIN
    d = discid.put(1, len(audio), leadout, offsets)
    toc_str = " ".join(map(str, [1, len(audio), leadout, *offsets]))
    return DiscIds(freedb_id(starts, last_audio_end), d.id, toc_str)


def read_toc(device: str, fast: bool = True) -> tuple[Toc, str]:
    """Run cdrdao read-toc; returns the parsed TOC and its raw text."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "disc.toc"
        cmd = ["cdrdao", "read-toc"] + (["--fast-toc"] if fast else []) + ["--device", device, out]
        runner.run(cmd)
        raw = out.read_text(encoding="latin-1")
    return parse_toc(raw), raw


def classify(st: drive.DriveStatus) -> str:
    """Classify the loaded disc. Data discs are only mounted to look for VIDEO_TS / audio files."""
    if st.disc_code == drive.CDS_AUDIO:
        return AUDIO_CD
    if st.disc_code == drive.CDS_MIXED:
        return ENHANCED_CD
    return _classify_data(st.device)


def _classify_data(device: str) -> str:
    r = runner.run(["udisksctl", "mount", "-b", device], check=False)
    mount = ""
    if r.returncode == 0:
        mount = r.stdout.split(" at ")[-1].strip().rstrip(".")
    else:
        for line in Path("/proc/mounts").read_text().splitlines():
            if line.startswith(Path(device).resolve().as_posix() + " "):
                mount = line.split()[1].encode().decode("unicode_escape")
    if not mount:
        return DATA
    root = Path(mount)
    if (root / "VIDEO_TS").exists():
        return VIDEO_DVD
    if any(p.suffix.lower() in AUDIO_EXT for p in root.rglob("*") if p.is_file()):
        return DATA_AUDIO
    return DATA
