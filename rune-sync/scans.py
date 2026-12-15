"""Registry of the read-only cleanup scans: `rune check duplicates|albums|albumartists` and /api/check/<kind>."""
import json

import albumartists, albumcheck, dupecheck, namecheck, rulecheck, titlecheck, tracknumbers

KINDS = {"duplicates": dupecheck, "albums": albumcheck, "albumartists": albumartists,
         "titles": titlecheck, "tracknumbers": tracknumbers, "names": namecheck, "rules": rulecheck}


def report(kind, index, canon):
    return KINDS[kind].report(index, canon)


def headline(kind, rep):
    c = rep["counts"]
    return {"duplicates": lambda: c["songs_duplicated"], "albums": lambda: c["edition_variants"] + c["split_albums"] + c["mixed_folders"],
            "albumartists": lambda: c["albums"]}.get(kind, lambda: c["items"])()


def report_all(index, canon):
    return {k: report(k, index, canon) for k in KINDS}


def cli(kind, index, canon, as_json=False, everything=False, tracks=False):
    lim = 0 if everything else 25
    if kind == "all":                                  # every check in one go (#76): a count line per check, then each report
        reps = report_all(index, canon)
        if as_json:
            return json.dumps(reps, indent=1)
        summary = ["checks: " + ", ".join(f"{k} {headline(k, r)}" for k, r in reps.items())]
        return "\n\n".join(summary + [f"######## {k}\n" + (KINDS[k].format_text(r, lim, tracks) if k == "duplicates" else KINDS[k].format_text(r, lim)) for k, r in reps.items()])
    rep = report(kind, index, canon)
    if as_json:
        return json.dumps(rep, indent=1)
    return KINDS[kind].format_text(rep, lim, tracks) if kind == "duplicates" else KINDS[kind].format_text(rep, lim)
