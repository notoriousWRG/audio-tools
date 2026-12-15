"""Title / album normalisation suggestions (#66). Read-only; stdlib only.

Finds junk and inconsistencies in the title and album tags and *suggests* the clean spelling; nothing is applied
(accept a suggestion on the page, or by running the `fix` command, a dry run until you add --apply; `rune tags --undo` reverts it):
  junk       '(Official Video)', '[Explicit]', '(Remastered 2011)', '- 2011 Remaster', '(HD)', '(Lyrics)'
  feat       'ft.' / 'featuring' / 'feat' / a bare 'feat. X' -> '(feat. X)'
  numprefix  '01 - Title' left in the title tag
  space      leading/trailing/double spaces
  casing     a track in ALL CAPS or all lower case while the rest of its album is not (a whole album in one style is left alone)
"""
import re
from collections import Counter, defaultdict

import scanutil as su

I = re.I
OPEN, CLOSE = r"[\(\[]", r"[\)\]]"
JUNK = [re.compile(p, I) for p in (
    OPEN + r"\s*album version\s*(?:" + OPEN + r"\s*explicit\s*" + CLOSE + r"\s*)?" + CLOSE,      # '(Album Version)' / '(Album Version (Explicit))'
    OPEN + r"\s*(?:official\s+)?(?:(?:music|lyric|lyrics|hd|hq|4k)\s+)?(?:video|audio|lyrics?|visuali[sz]er|video clip)\s*(?:version)?\s*" + CLOSE,
    OPEN + r"\s*(?:official|explicit|clean|hd|hq|4k)\s*" + CLOSE,
    OPEN + r"\s*(?:\d{4}\s+)?(?:digital(?:ly)?\s+)?remaster(?:ed)?(?:\s+(?:version\s+)?(?:\d{4})?)?\s*" + CLOSE,
    r"\s+[-–]\s+(?:\d{4}\s+)?(?:digital(?:ly)?\s+)?remaster(?:ed)?(?:\s+(?:version\s+)?\d{4})?\s*$",
)]
ALBUM_JUNK = JUNK[1:3]                       # an album's (Remastered)/(Deluxe) is an edition: albumcheck (#70) owns that
FEAT = re.compile(r"\s*[\(\[]?\s*\b(?:feat\.?|ft\.?|featuring)\s+([^\)\]]+?)\s*[\)\]]?\s*$", I)
FEAT_MID = re.compile(r"\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring)\s+([^\)\]]+?)\s*[\)\]]", I)
NUMPREFIX = re.compile(r"^\d{1,3}\s*[-.–]\s+(?=\S)")


def prefix_num(title):
    """The track number a '01 - Title' prefix spells out, or 0."""
    m = NUMPREFIX.match(title or "")
    return int(re.match(r"\d+", m.group()).group()) if m else 0
SMALL = {"a", "an", "the", "and", "but", "or", "for", "nor", "on", "at", "to", "from", "by", "of", "in", "with", "vs", "vs."}


def title_case(s):
    words = s.split(" ")
    out = []
    for i, w in enumerate(words):
        lw = w.lower()
        core = w.lstrip("([\"'")
        lead = w[:len(w) - len(core)]
        if "." in core.rstrip(".") or re.fullmatch(r"[IVX]{1,5}\.?", core):     # R.U.T.S. and roman numerals stay
            out.append(w)
        else:
            out.append(lw if 0 < i < len(words) - 1 and lw in SMALL else lead + core[:1].upper() + core[1:].lower())
    return " ".join(out)


STYLED = re.compile(r"[A-Za-z][0-9@$¥€£]|[0-9@$¥€£][A-Za-z]")


def styled(s):
    """Leetspeak / spaced-out titles are a deliberate look, not a casing slip."""
    w = s.split()
    return bool(STYLED.search(s)) or (len(w) > 2 and sum(len(x) for x in w) / len(w) < 2)


def case_class(s):
    letters = [c for c in s if c.isalpha()]
    if len(letters) < 4:
        return "n/a"
    return "upper" if all(c.isupper() for c in letters) else "lower" if all(c.islower() for c in letters) else "mixed"


def clean(text, patterns, feat=True):
    """-> (suggested, [reasons]); suggested == text when there is nothing to do."""
    s, why = text, []
    if (m := NUMPREFIX.match(s)) and feat:
        s, why = s[m.end():], why + ["numprefix"]
    for p in patterns:
        n = p.sub("", s)
        if n != s:
            s, why = n, why + ["junk"] if "junk" not in why else why
    if feat:
        m = FEAT.search(s) or FEAT_MID.search(s)
        if m:
            n = (s[:m.start()] + f" (feat. {m.group(1).strip()})" + s[m.end():]).strip()
            if n != s:
                s, why = n, why + ["feat"]
    n = " ".join(re.sub(r"([\(\[])\s+|\s+([\)\]])", r"\1\2", re.sub(r"[\(\[]\s*[\)\]]", "", s)).split())
    if n != s or text != text.strip():
        s, why = n, why + ["space"]
    return s, why


def report(index, canon=None):
    items, total = [], 0
    albums = defaultdict(list)
    for rel, info in su.tracks(index, canon):
        total += 1
        albums[su.album_dir(rel)].append((rel, info))
    for folder, tr in albums.items():
        classes = Counter(case_class(su.tagged(i, "title")) for _, i in tr if case_class(su.tagged(i, "title")) != "n/a")
        major = classes.most_common(1)[0][0] if classes else None
        for rel, info in tr:
            title = su.tagged(info, "title")
            if not title:
                continue
            new, why = clean(title, JUNK)
            cc = case_class(title)
            odd = sum(v for k, v in classes.items() if k != major)       # a lone outlier in an otherwise consistent album, not a styled one
            if len(tr) >= 4 and major == "mixed" and cc in ("upper", "lower") and odd <= max(1, len(tr) // 10) and len(title.split()) >= 2 and not styled(title):
                new, why = title_case(new), why + ["casing"]
            if new and new != title:
                item = {"kind": why[0], "reasons": why, "where": rel, "what": f"title '{title}'", "suggest": f"'{new}'",
                        "fix": su.tags_cmd([rel], title=new),
                        "field": "title", "old": title, "new": new, "files": [rel]}
                n = prefix_num(title) if "numprefix" in why else 0
                if n and not (info.get("tags") or {}).get("track"):
                    item["track"] = n          # the number leaves the title: apply keeps it in the track tag
                items.append(item)
        by_name = defaultdict(list)
        for rel, info in tr:
            if su.tagged(info, "album"):
                by_name[su.tagged(info, "album")].append(rel)
        for alb, rels in by_name.items():
            new, why = clean(alb, ALBUM_JUNK, feat=False)
            if new and new != alb:
                items.append({"kind": why[0], "reasons": why, "where": folder, "what": f"album '{alb}' ({len(rels)} tracks)",
                              "suggest": f"'{new}'", "fix": su.tags_cmd(sorted(rels), album=new),
                              "field": "album", "old": alb, "new": new, "files": sorted(rels)})
    items.sort(key=lambda i: (i["kind"], i["where"]))
    return su.counted(items, total)


def format_text(rep, limit=25):
    return su.format_items(rep, "title and album tidying", limit)
