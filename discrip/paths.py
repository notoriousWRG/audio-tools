"""Path/filename template rendering and sanitizing.

Template fields look like {name}, {name:02} or {name<suffix>}: the suffix (e.g. '{year - }' or
'{series/}') is dropped together with the value when the value is empty.
"""
import re
from pathlib import Path

_FIELD = re.compile(r"\{(\w+)(?::(\d+))?([^}]*)\}")
_BAD = re.compile(r'[/\\:*?"<>|\x00-\x1f]')
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})
MAX_BYTES = 120


def sanitize(name: str, max_bytes: int = MAX_BYTES) -> str:
    name = name.translate(_QUOTES)
    name = _BAD.sub("-", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    while len(name.encode()) > max_bytes:
        name = name[:-1]
    return name.strip(" .")


def template_vars(values: dict, root: Path, track: int | None = None, title: str = "") -> dict:
    v = {k: ("" if x is None else x) for k, x in values.items()}
    v["root"] = str(root)
    v["author"] = v["albumartist"] = v.get("artist", "")
    v["album"] = v.get("title", "")
    total = v.get("disc_total") or 0
    v["discdir"] = f"Disc {int(v['disc']):02}" if v.get("disc") and int(total or 0) > 1 else ""
    if track is not None:
        v["track"], v["title"] = track, title
    return v


def render(template: str, vars: dict) -> str:
    def sub(m):
        name, fmt, suffix = m.groups()
        val = vars.get(name, "")
        if val in ("", None):
            return ""
        if name == "root":
            return str(val) + suffix
        text = format(int(val), f"0{fmt}d") if fmt else str(val)
        return sanitize(text) + suffix
    return _FIELD.sub(sub, template)


def render_dir(template: str, vars: dict) -> Path:
    """Render a directory template; empty fields drop out without leaving empty path parts."""
    s = render(template, vars)
    parts = [p for p in s.split("/") if p.strip()]
    return Path("/" + "/".join(parts)) if s.startswith("/") else Path(*parts)


def disc_dir(cfg: dict, values: dict, override: str | None = None) -> Path:
    from . import config
    root = config.root(cfg)
    if override:
        return Path(override).expanduser()
    key = "audiobook_path" if values.get("type") == "audiobook" else "music_path"
    return render_dir(cfg[key], template_vars(values, root))


def track_filename(cfg: dict, values: dict, number: int, title: str) -> str:
    from . import config
    return render(cfg["track_filename"], template_vars(values, config.root(cfg), number, title))
