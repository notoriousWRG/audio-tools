"""growisofs: write a finished DVD-Video ISO and check it afterwards."""
import re
import subprocess
from pathlib import Path

from .. import runner


class DiscMedia:
    def __init__(self, state: str, kind: str):
        self.state, self.kind = state, kind  # state: blank, appendable, complete, none

    @property
    def rewritable(self) -> bool:
        return self.kind in ("DVD_RW", "DVD_RAM", "DVD_PLUS_RW")


def parse_udev(text: str) -> DiscMedia:
    props = dict(re.findall(r"E: (ID_CDROM_\w+)=(.*)", text))
    if props.get("ID_CDROM_MEDIA") != "1":
        return DiscMedia("none", "")
    state = props.get("ID_CDROM_MEDIA_STATE", "")
    kind = next((k[len("ID_CDROM_MEDIA_"):] for k, v in props.items()
                 if k.startswith("ID_CDROM_MEDIA_DVD") and v == "1"), "")
    return DiscMedia(state, kind)


def media(device: str) -> DiscMedia:
    return parse_udev(runner.run(["udevadm", "info", device], check=False).stdout)


def preflight(iso_bytes: int, device: str) -> None:
    m = media(device)
    if m.state == "none":
        raise RuntimeError(f"No disc in {device}.")
    if m.state != "blank" and not m.rewritable:
        raise RuntimeError(f"The disc in {device} is not blank ({m.state}) and cannot be erased.")
    if m.state != "blank":
        raise RuntimeError("The rewritable disc is not blank. Erase it first with: dvd+rw-format -force "
                           f"{device}")


def write_cmd(iso: Path, device: str, speed: int | None) -> list:
    cmd = ["growisofs", "-dvd-compat"]
    if speed:
        cmd.append(f"-speed={speed}")
    return cmd + ["-Z", f"{device}={iso}"]


def run_live(cmd) -> None:
    cmd = [str(c) for c in cmd]
    runner.log("$ " + " ".join(cmd))
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        raise runner.RunError(cmd, rc, "(see output above)")


def verify(iso: Path, device: str) -> str | None:
    """Compare the written disc against the ISO, byte for byte, over the ISO's length.
    Returns None when identical, else a message saying why not (unreadable disc vs. real difference)."""
    from .. import drive
    for _ in range(3):  # the drive reloads the tray after writing and may not be ready at once
        if drive.wait_for_disc(device, timeout=90).state == "disc loaded":
            break
    else:
        return f"the drive reports no readable disc in {device}"
    p = runner.run(["cmp", "-n", iso.stat().st_size, iso, device], check=False)
    return None if p.returncode == 0 else (p.stdout.strip() or p.stderr.strip() or f"cmp exit {p.returncode}")
