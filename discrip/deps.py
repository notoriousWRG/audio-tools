"""Check external binaries and print the exact apt line when some are missing."""
import shutil

# binary -> apt package
PACKAGES = {
    "cdparanoia": "cdparanoia",
    "flac": "flac",
    "cd-discid": "cd-discid",
    "cdrdao": "cdrdao",
    "wodim": "wodim",
    "notify-send": "libnotify-bin",
    "ffmpeg": "ffmpeg",
    "eject": "eject",
    "gio": "libglib2.0-bin",
    "lsdvd": "lsdvd",
    "ffprobe": "ffmpeg",
    "dvdauthor": "dvdauthor",
    "genisoimage": "genisoimage",
    "growisofs": "dvd+rw-tools",
    "HandBrakeCLI": "handbrake-cli",
}
SCAN = ["cdrdao"]
BURN = ["cdrdao", "flac", "eject"]
RIP = ["cdrdao", "cdparanoia", "flac", "eject"]  # notify-send is best effort


class MissingTools(RuntimeError):
    pass


def apt_line(missing: list[str]) -> str:
    pkgs = sorted({PACKAGES[b] for b in missing})
    if any(b in ("cdrdao", "cdparanoia") for b in missing):
        pkgs = sorted(set(pkgs) | {"libdiscid0"})
    return "sudo apt install " + " ".join(pkgs)


def check(binaries: list[str]):
    missing = [b for b in binaries if not shutil.which(b)]
    try:
        import discid  # noqa: F401  (needs libdiscid0)
    except (ImportError, OSError):
        missing_lib = True
    else:
        missing_lib = False
    if missing or missing_lib:
        line = apt_line(missing or ["cdrdao"]) if not missing_lib else apt_line(missing + ["cdrdao"])
        raise MissingTools(
            f"Missing: {', '.join(missing) or 'libdiscid0'}.\nInstall with:\n  {line}"
        )
