"""Pack files onto discs. Pure arithmetic: no video access, no drive."""
from dataclasses import dataclass, field

SL_BYTES = 2_295_104 * 2048  # DVD-R 4.7 GB
DL_BYTES = 4_171_712 * 2048  # DVD+R DL 8.5 GB
OVERHEAD = 0.04  # mux overhead, IFO files, menu
AUDIO_KBPS = 192
MIN_VBR = 4000
MAX_VBR = 8000  # DVD allows 9.8 Mbps total; stay clear of player trouble spots


class PackError(ValueError):
    pass


@dataclass
class Item:
    key: object  # path or any id
    title: str
    duration: float
    aspect: str = "4:3"


@dataclass
class Disc:
    items: list[Item] = field(default_factory=list)
    vbr: int = MAX_VBR  # video kbps for every file on the disc

    @property
    def seconds(self) -> float:
        return sum(i.duration for i in self.items)


def video_kbps(seconds: float, capacity: int, overhead: float = OVERHEAD, audio_kbps: int = AUDIO_KBPS) -> int:
    """Video bitrate that makes `seconds` of video + audio fill the usable part of the disc."""
    if seconds <= 0:
        raise PackError("no duration")
    usable_bits = capacity * (1 - overhead) * 8
    return int(usable_bits / seconds / 1000 - audio_kbps)


def pack(items: list[Item], capacity: int = SL_BYTES, min_vbr: int = MIN_VBR, max_vbr: int = MAX_VBR,
         overhead: float = OVERHEAD, audio_kbps: int = AUDIO_KBPS) -> list[Disc]:
    """Fill discs in order without splitting an item. Close a disc when the next item
    would push its video bitrate below `min_vbr`."""
    discs: list[Disc] = []
    cur: list[Item] = []
    for it in items:
        alone = video_kbps(it.duration, capacity, overhead, audio_kbps)
        if alone < min_vbr:
            raise PackError(
                f"{it.title!r} ({it.duration / 60:.0f} min) would need {alone} kbps video alone, below the "
                f"{min_vbr} kbps floor. Lower --min-vbr, use a dual-layer disc, or split the file.")
        trial = sum(i.duration for i in cur) + it.duration
        if cur and video_kbps(trial, capacity, overhead, audio_kbps) < min_vbr:
            discs.append(_close(cur, capacity, max_vbr, overhead, audio_kbps))
            cur = []
        cur.append(it)
    if cur:
        discs.append(_close(cur, capacity, max_vbr, overhead, audio_kbps))
    return discs


def _close(cur, capacity, max_vbr, overhead, audio_kbps) -> Disc:
    d = Disc(list(cur))
    d.vbr = min(max_vbr, video_kbps(d.seconds, capacity, overhead, audio_kbps))
    return d


def disc_aspect(d: Disc) -> str:
    """The aspect holding the most running time on the disc."""
    secs: dict[str, float] = {}
    for i in d.items:
        secs[i.aspect] = secs.get(i.aspect, 0) + i.duration
    return max(secs, key=secs.get)
