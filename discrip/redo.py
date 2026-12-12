"""A disc folder that already exists: inspect its info.json and fold re-read tracks back into it."""
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from mutagen.flac import FLAC

from . import archive

BAD = ("skipped", "best-read")  # statuses that deserve another try


@dataclass
class Existing:
    dest: Path
    data: dict | None        # parsed info.json (None: not a discrip folder, or unreadable)
    flacs: dict[int, Path]   # track number -> FLAC currently in the folder

    @property
    def bad(self) -> list[int]:
        """Tracks that were skipped, are only a best-guess read, or whose FLAC has gone missing."""
        if not self.data:
            return []
        return sorted(t["track"] for t in self.data["tracks"]
                      if t["status"] in BAD or t["track"] not in self.flacs)

    def same_disc(self, ids) -> bool:
        return bool(self.data) and self.data.get("disc_ids", {}).get("freedb") == ids.freedb

    def status(self, number: int) -> str:
        return next((t["status"] for t in self.data["tracks"] if t["track"] == number), "")

    def describe(self) -> list[str]:
        if not self.data:
            return ["no readable info.json (not a discrip rip?)"]
        lines = [f"ripped {self.data.get('ripped', '?')}, {self.data.get('verify', 'unknown verification')}"]
        for t in self.data["tracks"]:
            if t["track"] in self.bad:
                what = "no FLAC in the folder" if t["track"] not in self.flacs and t["status"] not in BAD else t["status"]
                lines.append(f"  track {t['track']:2} {t['title']}: {what}")
        return lines


def flacs_by_track(dest: Path) -> dict[int, Path]:
    found = {}
    for p in sorted(dest.glob("*.flac")):
        try:
            found[int(FLAC(p)["TRACKNUMBER"][0])] = p
        except Exception:  # damaged or untagged: leave it to `discrip verify`
            continue
    return found


def load(dest: Path) -> Existing:
    try:
        data = json.loads((dest / "info.json").read_text())
        data["tracks"]  # noqa: B018  (must at least have a track list)
    except (OSError, ValueError, KeyError):
        data = None
    return Existing(dest, data, flacs_by_track(dest) if data else {})


def improves(old_status: str, new_status: str) -> bool:
    """Replace the old result only with a better one: a verified read, or any read of a skipped track."""
    if new_status in ("verified", "majority"):
        return True
    return old_status == "skipped" and new_status == "best-read"


def update_info(existing: Existing, accepted, info, now: datetime) -> None:
    """Write the re-read tracks' new results into info.json and refresh the overall verdict."""
    data = existing.data
    entries = {t["track"]: t for t in data["tracks"]}
    for r in accepted:
        entries[r.number] = archive.track_entry(r, info)
    data["tracks"] = [entries[n] for n in sorted(entries)]
    data["verify"] = archive.verify_label({n: t["status"] for n, t in entries.items()})
    data.setdefault("reread", []).append({"date": now.isoformat(timespec="seconds"),
                                          "tracks": [r.number for r in accepted]})
    (existing.dest / "info.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
