"""~/.config/discrip/config.toml, written with defaults on first run."""
import tomllib
from pathlib import Path

import tomli_w

CONFIG_PATH = Path.home() / ".config/discrip/config.toml"
CACHE_DIR = Path.home() / ".cache/discrip"

DEFAULTS = {
    "root": "~/Music",
    "device": "/dev/sr0",
    "audiobook_path": "{root}/Audio Books/{author}/{series/}{title}/Disc {disc:02}/",
    "music_path": "{root}/Music/{albumartist}/{year - }{album}/{discdir}",
    "track_filename": "{track:02} - {title}.flac",
    "flac_level": 8,
    "verify": "double",
    "read_timeout_factor": 4,  # one read may take this many times the track length ...
    "read_timeout_min": 180,  # ... but at least this many seconds
    "stall_timeout": 90,  # seconds with no cdparanoia output
    "burn_speed": 16,  # moderate speed plays better in old CD players
    "burn_driver": "generic-mmc:0x10",  # cdrdao driver; "" = auto-detect
    "extras": [],
}


def load(path: Path = CONFIG_PATH) -> dict:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(tomli_w.dumps(DEFAULTS))
        return dict(DEFAULTS)
    return {**DEFAULTS, **tomllib.loads(path.read_text())}


def root(cfg: dict) -> Path:
    return Path(cfg["root"]).expanduser()
