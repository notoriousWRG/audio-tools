"""Registry of the read-only cleanup scans: `rune check duplicates|albums|albumartists` and /api/check/<kind>."""
import json

import albumartists, albumcheck, dupecheck

KINDS = {"duplicates": dupecheck, "albums": albumcheck, "albumartists": albumartists}


def report(kind, index, canon):
    return KINDS[kind].report(index, canon)


def cli(kind, index, canon, as_json=False, everything=False, tracks=False):
    rep = report(kind, index, canon)
    if as_json:
        return json.dumps(rep, indent=1)
    lim = 0 if everything else 25
    return KINDS[kind].format_text(rep, lim, tracks) if kind == "duplicates" else KINDS[kind].format_text(rep, lim)
