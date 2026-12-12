"""Drive discovery, status ioctl, gvfs release, eject."""
import fcntl
import glob
import os
import time
from dataclasses import dataclass

from . import runner

CDROM_DRIVE_STATUS = 0x5326
CDROM_DISC_STATUS = 0x5327
DRIVE = {0: "unknown", 1: "no disc", 2: "tray open", 3: "not ready", 4: "disc loaded"}
# CDROM_DISC_STATUS results
CDS_AUDIO, CDS_DATA_1, CDS_DATA_2, CDS_XA_2_1, CDS_XA_2_2, CDS_MIXED = 100, 101, 102, 103, 104, 105


@dataclass
class DriveStatus:
    device: str
    state: str  # key of DRIVE values
    disc_code: int = 0


def find_drives() -> list[str]:
    return sorted(glob.glob("/dev/sr*"))


def status(device: str) -> DriveStatus:
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as e:
        raise RuntimeError(f"Cannot open {device}: {e.strerror}") from e
    try:
        code = fcntl.ioctl(fd, CDROM_DRIVE_STATUS, 0)
        state = DRIVE.get(code, "unknown")
        disc = fcntl.ioctl(fd, CDROM_DISC_STATUS, 0) if code == 4 else 0
    finally:
        os.close(fd)
    return DriveStatus(device, state, disc)


def wait_for_disc(device: str, timeout: float = 60, poll: float = 2) -> DriveStatus:
    end = time.monotonic() + timeout
    while True:
        st = status(device)
        if st.state == "disc loaded" or time.monotonic() > end:
            return st
        time.sleep(poll)


def release_gvfs(device: str):
    """GNOME may hold an audio CD open via gvfs; unmount it (errors are fine)."""
    name = os.path.basename(device)
    runner.run(["gio", "mount", "-u", f"cdda://{name}"], check=False)


def eject(device: str):
    runner.run(["eject", device], check=False)
