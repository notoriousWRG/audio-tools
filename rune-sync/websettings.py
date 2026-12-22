"""Settings of the web page itself (#126): the chosen theme and when the checks last ran.
Device and card-sync settings are not here (autosync.py / the Devices drawer)."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
THEMES = HERE / "themes"
SETTINGS = Path.home() / ".cache" / "rune-sync" / "web-settings.json"
DEFAULT_THEME = "aurora"          # what the page was hardcoded to before there was a picker


def themes(root=None):
    """Names of the folders under themes/ that hold a theme.json, sorted."""
    return sorted(p.name for p in Path(root or THEMES).iterdir() if (p / "theme.json").is_file()) if Path(root or THEMES).is_dir() else []


def load(path=None, root=None):
    """Saved settings over the defaults; an unreadable file or an unknown theme falls back to the default."""
    try:
        cur = json.loads(Path(path or SETTINGS).read_text())
    except (OSError, ValueError):
        cur = {}
    if not isinstance(cur, dict):
        cur = {}
    avail = themes(root)
    theme = cur.get("theme") if cur.get("theme") in avail else (DEFAULT_THEME if DEFAULT_THEME in avail else (avail[0] if avail else DEFAULT_THEME))
    run = cur.get("checks_run")
    return {"theme": theme, "themes": avail, "checks_run": run if isinstance(run, (int, float)) and not isinstance(run, bool) else None}


def save(change, path=None, root=None):
    """Apply {theme, checks_run}; returns (settings, error). Unknown keys are ignored, an unknown theme is refused."""
    p = Path(path or SETTINGS)
    cur = load(p, root)
    if "theme" in change:
        if change["theme"] not in cur["themes"]:
            return cur, "no such theme: " + str(change["theme"])
        cur["theme"] = change["theme"]
    if "checks_run" in change:
        v = change["checks_run"]
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            return cur, "checks_run must be a time"
        cur["checks_run"] = v
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({k: cur[k] for k in ("theme", "checks_run")}))
    return cur, None
