"""Remembered answers: ~/.cache/discrip/<discid>.json, plus the last disc for session memory."""
import json
from pathlib import Path

from .. import config

CARRY = ("type", "artist", "narrator", "publisher", "year", "series", "disc_total", "genre")


def _path(key: str) -> Path:
    return config.CACHE_DIR / f"{key}.json"


def load(key: str) -> dict:
    try:
        return json.loads(_path(key).read_text())
    except (OSError, ValueError):
        return {}


def save(key: str, data: dict):
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _path(key).write_text(json.dumps(data, indent=1, ensure_ascii=False))


def load_last() -> dict:
    return load("_last")


def save_last(values: dict):
    save("_last", {k: v for k, v in values.items() if v not in (None, "")})
