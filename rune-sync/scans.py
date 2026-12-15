"""Registry of the read-only cleanup scans: `rune check duplicates|albums|albumartists` and /api/check/<kind>."""
import json

import albumartists, albumcheck, covers, dupecheck, integrity, loudness, namecheck, orphans, rulecheck, titlecheck, tracknumbers, wanted

KINDS = {"duplicates": dupecheck, "albums": albumcheck, "albumartists": albumartists,
         "titles": titlecheck, "tracknumbers": tracknumbers, "names": namecheck, "rules": rulecheck,
         "covers": covers, "integrity": integrity, "loudness": loudness, "orphans": orphans, "wanted": wanted}
DISMISSABLE = {"titles", "tracknumbers", "rules"}     # checks whose skipped suggestions are remembered (cleanapply)
CTX = {}              # set by runesync: {"src": library folder}; checks that read the disk (NEEDS_CTX) get it


def item_key(item):
    """Stable identity of a suggestion (for dismissing it): where | what | suggest."""
    return " | ".join(str(item.get(k, "")) for k in ("where", "what", "suggest"))


def report(kind, index, canon, include_dismissed=False, **kw):
    mod = KINDS[kind]
    if getattr(mod, "NEEDS_CTX", False):
        kw = {**CTX, **kw}
    rep = mod.report(index, canon, **kw)
    if not include_dismissed and rep.get("items") and kind in DISMISSABLE:
        import cleanapply
        gone = cleanapply.load_dismissed().get(kind) or {}
        keep = [i for i in rep["items"] if item_key(i) not in gone]
        if len(keep) != len(rep["items"]):
            from collections import Counter
            rep = {**rep, "items": keep, "counts": {"items": len(keep), **Counter(i["kind"] for i in keep)}, "dismissed": len(rep["items"]) - len(keep)}
    return rep


def headline(kind, rep):
    c = rep["counts"]
    return {"duplicates": lambda: c["songs_duplicated"], "albums": lambda: c["edition_variants"] + c["split_albums"] + c["mixed_folders"],
            "albumartists": lambda: c["albums"]}.get(kind, lambda: c["items"])()


def report_all(index, canon):
    return {k: report(k, index, canon) for k in KINDS}


def cli(kind, index, canon, as_json=False, everything=False, tracks=False, deep=False):
    lim = 0 if everything else 25
    if kind == "all":                                  # every check in one go (#76): a count line per check, then each report
        reps = report_all(index, canon)
        if as_json:
            return json.dumps(reps, indent=1)
        summary = ["checks: " + ", ".join(f"{k} {headline(k, r)}" for k, r in reps.items())]
        return "\n\n".join(summary + [f"######## {k}\n" + (KINDS[k].format_text(r, lim, tracks) if k == "duplicates" else KINDS[k].format_text(r, lim)) for k, r in reps.items()])
    rep = report(kind, index, canon, **({"deep": True, "progress": lambda d, n: print(f"  decoded {d}/{n}", file=__import__("sys").stderr)} if deep and kind == "integrity" else {}))
    if as_json:
        return json.dumps(rep, indent=1)
    return KINDS[kind].format_text(rep, lim, tracks) if kind == "duplicates" else KINDS[kind].format_text(rep, lim)
