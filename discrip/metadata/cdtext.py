"""Parse cdrdao TOC files (CD-Text, track lengths, pregaps) and clean up CD-Text titles."""
import re
from dataclasses import dataclass, field

FRAMES = 75  # sectors per second
LEADIN = 150  # sectors before LBA 0 on the disc


def msf(s: str) -> int:
    """'MM:SS:FF' -> sectors."""
    m, sec, f = (int(x) for x in s.split(":"))
    return (m * 60 + sec) * FRAMES + f


def fmt_msf(sectors: int) -> str:
    m, rest = divmod(sectors, 60 * FRAMES)
    s, f = divmod(rest, FRAMES)
    return f"{m:02}:{s:02}.{f:02}"


@dataclass
class TocTrack:
    number: int
    kind: str = "AUDIO"
    start: int = 0  # LBA of index 1 (cdparanoia's "begin" sector)
    length: int = 0  # sectors, from index 1 to the next track
    pregap: int = 0  # sectors of INDEX 0 gap at the start of the track
    text: dict[str, str] = field(default_factory=dict)  # TITLE, PERFORMER, ...


@dataclass
class Toc:
    tracks: list[TocTrack]
    text: dict[str, str]  # disc-level CD-Text

    @property
    def audio_tracks(self) -> list[TocTrack]:
        return [t for t in self.tracks if t.kind == "AUDIO"]

    @property
    def leadout(self) -> int:
        last = self.tracks[-1]
        return last.start + last.length

    @property
    def total_sectors(self) -> int:
        return self.leadout


_ESC = re.compile(r'\\(?:([0-7]{3})|(.))')


def _unescape(s: str) -> str:
    # cdrdao writes non-printable/non-ASCII bytes as octal escapes (CD-Text is latin-1)
    out, buf = [], bytearray()

    def flush():
        if buf:
            out.append(bytes(buf).decode("latin-1"))
            buf.clear()

    i = 0
    while i < len(s):
        m = _ESC.match(s, i)
        if m and m.group(1):
            buf.append(int(m.group(1), 8))
        elif m:
            flush()
            out.append(m.group(2))
        else:
            flush()
            out.append(s[i])
            i += 1
            continue
        i = m.end()
    flush()
    return "".join(out)


_TEXT_LINE = re.compile(r'^\s*(TITLE|PERFORMER|SONGWRITER|COMPOSER|ARRANGER|MESSAGE|DISC_ID|UPC_EAN|ISRC)\s+"((?:[^"\\]|\\.)*)"')


def parse_toc(text: str) -> Toc:
    tracks: list[TocTrack] = []
    disc_text: dict[str, str] = {}
    cur: TocTrack | None = None
    in_text = False
    for line in text.splitlines():
        s = line.strip()
        if m := re.match(r"TRACK\s+(\w+)", s):
            cur = TocTrack(len(tracks) + 1, kind=m.group(1))
            tracks.append(cur)
            continue
        if s.startswith("CD_TEXT"):
            in_text = True
            continue
        if in_text and (m := _TEXT_LINE.match(line)):
            val = _unescape(m.group(2)).strip()
            (cur.text if cur else disc_text)[m.group(1)] = val
            continue
        if cur is None:
            continue
        if m := re.match(r'(?:AUDIO)?FILE\s+"[^"]*"\s+\S+\s+(\S+)', s) or re.match(r'DATAFILE\s+"[^"]*"\s+(\S+)', s):
            cur.length = msf(m.group(1))
        elif m := re.match(r"START\s+(\S+)", s):
            cur.pregap = msf(m.group(1))
        elif m := re.match(r"PREGAP\s+(\S+)", s):
            cur.pregap = msf(m.group(1))
    # cdrdao read-toc writes each track as a slice of one data file: lengths are cumulative
    pos = 0
    for t in tracks:
        t.start = pos + t.pregap
        pos += t.length
        t.length -= t.pregap
    return Toc(tracks, disc_text)


_PREFIX = re.compile(r"^\s*(\d{1,3})\s*(?:[-.:)]\s*|\s+)(?=\S)")


def clean_titles(titles: list[str]) -> list[str]:
    """Strip numeric prefixes ('000 ', '01.', '1 -') when the disc consistently uses them."""
    hits = [bool(_PREFIX.match(t)) for t in titles]
    explicit = [bool(re.match(r"^\s*\d{1,3}\s*[-.:)]", t)) for t in titles]
    if titles and (sum(hits) >= 0.6 * len(titles) or all(explicit)):
        return [_PREFIX.sub("", t, count=1).strip() for t in titles]
    return [t.strip() for t in titles]


_DISC_SUFFIX = re.compile(
    r"^(?P<title>.*?)\s*(?:[-–—:,]\s*)?[(\[]?\s*\b(?:disc|disk|cd)\s*(?P<n>\d+)\s*[)\]]?\s*$", re.I
)


def split_disc_number(album: str) -> tuple[str, int | None]:
    """'Action Bible - Disc 1' -> ('Action Bible', 1)."""
    m = _DISC_SUFFIX.match(album.strip())
    if m and m.group("title"):
        return m.group("title").strip(), int(m.group("n"))
    return album.strip(), None
