"""Import new music into the library (#84). Dry run by default; tags go through tagwrite.write_tags (journalled).

Flow:  scan(folder)  ->  plan  (albums with proposed tag fixes, destination paths, duplicate flags)
       apply(plan)   ->  copy each file into the library (temp name, size check, rename), write the approved tag
                         fixes into the *library copy*, then (move mode) delete the source. The source is never
                         edited, and is only removed after its copy is verified.
Library layout: <Artist>/<Album>/<NN Title>.<ext>; multi-disc: <Album>/CD NN/<NN Title>.<ext>.
Every import is journalled in data/import-journal.jsonl (batch, src, dest) so `--undo` can put it back.

Stdlib + mutagen (via tagwrite). Nothing here knows about the web page; runesync.py serves it.
"""
import argparse, json, os, re, shutil, sys, time, uuid
from collections import Counter, defaultdict
from pathlib import Path

import cleanup, tagwrite
import scanutil as su

HERE = Path(__file__).resolve().parent
JOURNAL = HERE / "data" / "import-journal.jsonl"
AUDIO = {".flac", ".m4a", ".mp3", ".opus", ".ogg", ".aac", ".wav"}
IMAGES = {".jpg", ".jpeg", ".png", ".webp"}
COVER_NAMES = ("cover", "folder", "front", "albumart", "album")
VA = "Various Artists"
BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
LEAD_NO = re.compile(r"^\s*(?:(\d+)[-.](\d{1,3})|(\d{1,3}))\s*[-._)\s]\s*(.*)$")     # "1-05 x", "05 - x", "05. x", "05 x"
ARTIST_TITLE = re.compile(r"^(.+?)\s+-\s+(.+)$")


# ---------- names ----------
def safe(name, fallback="Unknown"):
    """One path component, in the library's style: ':' '/' etc. become '_', no trailing dots/spaces."""
    n = BAD.sub("_", (name or "").strip()).strip(" .")
    return n or fallback


def _first(v):
    return (v[0] if v else "") if isinstance(v, list) else (v or "")


def _num(s):
    m = re.match(r"\s*(\d+)", str(s or ""))
    return int(m.group(1)) if m else 0


# ---------- reading ----------
MAGIC = {".flac": (b"fLaC",), ".mp3": (b"ID3", b"\xff"), ".ogg": (b"OggS",), ".opus": (b"OggS",), ".wav": (b"RIFF",)}


def looks_broken(path):
    """True when the file's first bytes cannot be its format: all zeros / pre-allocated by a torrent client that is still
    downloading or never finished, truncated to nothing, or a different file renamed. M4A/AAC are not checked by magic."""
    p = Path(path)
    try:
        if p.stat().st_size == 0:
            return True
        head = p.read_bytes()[:16] if p.stat().st_size < 16 else open(p, "rb").read(16)
    except OSError:
        return True
    if not any(head):
        return True
    magic = MAGIC.get(p.suffix.lower())
    return bool(magic) and not head.startswith(magic)


def read_file(path):
    """-> {"tags": {field: str|list}, "duration", "ext"} for one candidate file, or {"error": ...}."""
    p = Path(path)
    if looks_broken(p):
        return {"path": str(p), "ext": p.suffix.lower(), "tags": {k: [] for k in tagwrite.FIELDS}, "size": p.stat().st_size if p.exists() else 0,
                "error": "unreadable: the file is empty or not valid audio (unfinished or corrupt download?)", "broken": True}
    try:
        t = tagwrite.read_tags(p)
    except tagwrite.TagError as e:
        t, err = {k: [] for k in tagwrite.FIELDS}, str(e)
    else:
        err = ""
    return {"path": str(p), "ext": p.suffix.lower(), "tags": t, "error": err, "size": p.stat().st_size}


def find_files(root):
    root = Path(root)
    if root.is_file():
        return [root] if root.suffix.lower() in AUDIO else []
    out = []
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if not d.startswith((".", "$")))
        out += [Path(dp) / f for f in sorted(fn) if Path(f).suffix.lower() in AUDIO and not f.startswith(".")]
    return out


def guess_from_name(path):
    """(disc, track, artist, title) guessed from 'NN - Title', 'NN Artist - Title', '1-05 Title' file names."""
    stem = Path(path).stem
    m = LEAD_NO.match(stem)
    disc = track = 0
    rest = stem
    if m:
        if m.group(1):
            disc, track = int(m.group(1)), int(m.group(2))
        else:
            track = int(m.group(3))
        rest = m.group(4)
    artist, title = "", rest
    am = ARTIST_TITLE.match(rest)
    if am:
        artist, title = am.group(1).strip(), am.group(2).strip()
    return disc or disc_from_folder(path), track, artist, title.strip()


JUNK = re.compile(r"\s*[\[\(](?:flac|mp3|m4a|alac|aac|ogg|opus|wav|lossless|web|cd|vinyl|\d{2,3}\s*k(?:bps)?|v0|320|24[- ]?bit|16[- ]?bit)[^\]\)]*[\]\)]\s*", re.I)
DISC_FOLDER = re.compile(r"^(?:cd|disc|disk)\s*0*(\d+)$", re.I)


def clean_album(name):
    """'The Asch Recordings, Vol. 1-4 [FLAC]' -> 'The Asch Recordings, Vol. 1-4' (format/source tags from folder names only)."""
    return JUNK.sub(" ", name or "").strip(" -_") or (name or "")


def disc_from_folder(path):
    m = DISC_FOLDER.match(Path(path).parent.name.strip())
    return int(m.group(1)) if m else 0


def guess_from_folder(folder):
    """'Artist - Album (2003)' -> (artist, album, year); otherwise ('', folder name, year)."""
    n = Path(folder).name
    year = 0
    ym = re.search(r"[\(\[]((?:19|20)\d\d)[\)\]]\s*$", n)
    if ym:
        year, n = int(ym.group(1)), n[:ym.start()].strip()
    am = ARTIST_TITLE.match(n)
    n = clean_album(n)
    am = ARTIST_TITLE.match(n)
    return (am.group(1).strip(), clean_album(am.group(2).strip()), year) if am else ("", n, year)


# ---------- library knowledge ----------
class Known:
    """What the library already holds: artist folder spellings, albums, track titles. Built from the runesync index."""

    def __init__(self, index=None, canon=None, root=None):
        self.root = Path(root) if root else None     # also look on disk: the index may predate an earlier import
        self.artist_dirs = {}          # artist_key -> folder spelling used on disk
        self.albums = defaultdict(dict)    # artist folder -> {album_key: album folder}
        self.titles = defaultdict(set)     # (artist folder, album folder) -> {title_key}
        self.files = set()
        for rel, info in (index or {}).items():
            parts = Path(rel).parts
            if len(parts) < 3:
                continue
            self.files.add(rel)
            a, al = parts[0], parts[1]
            self.artist_dirs.setdefault(cleanup.artist_key(a), a)
            self.albums[a].setdefault(su.album_key(al), al)
            tt = (info.get("tags") or {}).get("title") or Path(rel).stem
            self.titles[(a, al)].add(su.title_key(re.sub(r"^\d+\s*[-._]?\s*", "", tt)))

    def artist_dir(self, name):
        return self.artist_dirs.get(cleanup.artist_key(name), safe(name))

    def album_dir(self, artist_dir, album):
        return self.albums.get(artist_dir, {}).get(su.album_key(album)) or safe(album)


# ---------- planning ----------
def _album_artist(items):
    """Proposed album artist for a group of file records: existing tag if consistent, else the main/primary artist or VA."""
    aas = Counter(_first(i["tags"]["albumartist"]) for i in items)
    aas.pop("", None)
    if len(aas) == 1:
        return next(iter(aas)), "tag"
    arts = [_first(i["tags"]["artist"]) or i["guess"][2] for i in items]
    prim = Counter(su.primary_artist(a) for a in arts if a)
    if not prim:
        return "", "unknown"
    top, c = prim.most_common(1)[0]
    if su.is_va(top) or (len(prim) > 1 and c / len(arts) < 0.6):
        return VA, "compilation"
    shown = Counter(su.FEAT.sub("", a).strip() for a in arts if a and su.primary_artist(a) == top)
    return shown.most_common(1)[0][0], "artist"


def scan(source, known=None, genres_map=None):
    """Read everything under `source` and propose a clean-up. Returns {"source", "albums": [...], "skipped": [...]}.
    Each album: {key, artist, album, year, discs, issues, status, tracks: [{src, dest, changes, status, note}]}.
    Nothing is written. Destination paths are relative to the library root."""
    known = known or Known()
    recs, skipped = [], []
    for p in find_files(source):
        r = read_file(p)
        if r["error"] and "unsupported" in r["error"]:
            skipped.append({"path": str(p), "reason": r["error"]})     # e.g. WAV: no tags to fix, still importable by name
        r["guess"] = guess_from_name(p)
        recs.append(r)
    groups = defaultdict(list)
    for r in recs:
        # a Disc/CD sub-folder belongs with its parent album (and is named after it when the files carry no album tag)
        folder = Path(su.album_dir(str(Path(r["path"]))) if su.DISC_DIR.search(Path(r["path"]).parent.name) else str(Path(r["path"]).parent))
        fa, fal, fy = guess_from_folder(folder)
        al = _first(r["tags"]["album"]) or fal
        key = (str(folder), su.album_key(al))
        groups[key].append(r)
    albums = [_plan_album(k, items, known) for k, items in sorted(groups.items())]
    return {"source": str(source), "albums": albums, "skipped": skipped, "files": len(recs)}


def _plan_album(key, items, known):
    fa, fal, fy = guess_from_folder(Path(key[0]))
    issues = []
    album = Counter(_first(i["tags"]["album"]) for i in items)
    album.pop("", None)
    album = album.most_common(1)[0][0] if album else fal
    if not any(_first(i["tags"]["album"]) for i in items):
        issues.append("no album tag: using the folder name")
    aa, how = _album_artist(items)
    if not aa:
        aa = fa
        how = "folder"
    if not aa:
        aa = "Unknown Artist"
        issues.append("no artist anywhere: set one before importing")
    if how in ("artist", "compilation", "folder") and not any(_first(i["tags"]["albumartist"]) for i in items):
        issues.append(f"no album artist tag: proposing {aa!r}")
    adir = known.artist_dir(aa)
    aldir = known.album_dir(adir, album)
    years = Counter(_num(i["tags"]["year"][0] if i["tags"]["year"] else 0) for i in items)
    years.pop(0, None)
    year = years.most_common(1)[0][0] if years else fy
    discs = {_num(i["tags"]["disc"][0] if i["tags"]["disc"] else 0) or i["guess"][0] for i in items}
    multi = len(discs - {0}) > 1
    in_lib = aldir in known.albums.get(adir, {}).values()
    broken = [i for i in items if i.get("broken")]
    if broken:
        issues.insert(0, f"{len(broken)} of {len(items)} files are unreadable (empty/zeroed: download unfinished or corrupt?): "
                         "this album is held back until they are replaced")
    tracks, used = [], Counter()
    ordered = sorted(items, key=lambda i: ((_num(i["tags"]["disc"][0]) if i["tags"]["disc"] else 0) or i["guess"][0],
                                           (_num(i["tags"]["track"][0]) if i["tags"]["track"] else 0) or i["guess"][1], i["path"]))
    for n, r in enumerate(ordered, 1):
        t = r["tags"]
        disc = (_num(t["disc"][0]) if t["disc"] else 0) or r["guess"][0]
        track = (_num(t["track"][0]) if t["track"] else 0) or r["guess"][1]
        note = []
        if not track:
            track = n
            note.append("track number from file order")
        title = _first(t["title"]) or r["guess"][3] or Path(r["path"]).stem
        artist = _first(t["artist"]) or r["guess"][2] or aa
        want = {"album": album, "albumartist": aa, "title": title, "artist": artist, "track": str(track)}
        if year:
            want["year"] = str(year)
        if multi and disc:
            want["disc"] = str(disc)
        changes = {}
        for f, v in want.items():
            cur = t[f] if f in t else []
            curv = _first(cur)
            if f in ("track", "disc", "year"):
                if _num(curv) != _num(v):
                    changes[f] = v
            elif f == "title" and curv == v:
                pass
            elif curv != v and not (f == "artist" and curv):
                changes[f] = v          # only fill an artist that is empty; never rewrite one that is set
        name = f"{track:02d} {safe(title)}{r['ext']}"
        sub = f"CD {disc:02d}" if multi and disc else ""
        dest = "/".join(x for x in (adir, aldir, sub, name) if x)
        status = "new"
        if r["error"] and "unsupported" not in r["error"]:
            status, note = "error", note + [r["error"]]
            if r.get("broken"):
                note = [r["error"]]
        elif Path(dest).stem.lower() in {Path(u).stem.lower() for u in used}:
            status = "conflict"
            note.append("two files in this import land on the same name")
        elif dest in known.files or (known.root and (known.root / dest).exists()):
            status = "exists"
            note.append("a file with this name is already in the library")
        elif su.title_key(title) in known.titles.get((adir, aldir), set()):
            status = "duplicate"
            note.append("a track with this title is already on this album")
        used[dest] += 1
        if "unsupported" in r["error"]:
            changes = {}
            note.append("no tags in this format: imported as named")
        tracks.append({"src": r["path"], "dest": dest, "changes": changes, "status": status, "note": "; ".join(note)})
    status = "new" if not in_lib else "in library"
    if broken:
        status = "incomplete"
    elif all(t["status"] in ("exists", "duplicate") for t in tracks):
        status = "already imported"
    covers = _covers(Path(key[0]))
    if not covers:
        issues.append("no cover image next to the files")
    return {"key": "|".join(key), "source": key[0], "artist": adir, "album": aldir, "tagged_album": album, "year": year,
            "multi_disc": multi, "status": status, "issues": issues, "cover": str(covers[0]) if covers else "", "tracks": tracks}


def _covers(folder):
    folder = Path(folder)
    cands = [folder, folder.parent] if su.DISC_DIR.search(folder.name) else [folder]
    for d in cands:
        try:
            hit = [d / n for n in sorted(os.listdir(d)) if Path(n).suffix.lower() in IMAGES and Path(n).stem.lower() in COVER_NAMES]
        except OSError:
            hit = []
        if hit:
            return hit
    return []


# ---------- applying ----------
def _journal(rows, journal=JOURNAL):
    journal.parent.mkdir(parents=True, exist_ok=True)
    with open(journal, "a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def apply(plan, root, albums=None, move=True, allow_partial=False, apply_tags=True, journal=JOURNAL, tag_journal=tagwrite.JOURNAL, progress=None):
    """Carry out a plan. `albums` = keys to import (default: every album that is not 'already imported').
    Per file: copy to <dest>.part, check size, rename, write tags into the copy, then delete the source if `move`.
    An 'incomplete' album (some files unreadable) is held back unless allow_partial: then only its readable files go and the
    unreadable ones stay where they are, so a later run adds the rest.
    Returns {"batch", "done", "skipped", "held": [albums held back], "errors": [...]}. Stops short on nothing: a bad file is reported, the rest go on."""
    root = Path(root)
    batch = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    res = {"batch": batch, "done": 0, "skipped": 0, "held": [], "errors": []}
    wanted = [a for a in plan["albums"] if (albums is None and a["status"] != "already imported") or (albums is not None and a["key"] in albums)]
    res["held"] = [f"{a['artist']}/{a['album']}" for a in wanted if a["status"] == "incomplete" and not allow_partial]
    todo = [a for a in wanted if allow_partial or a["status"] != "incomplete"]
    total = sum(len(a["tracks"]) for a in todo)
    n = 0
    for a in todo:
        for t in a["tracks"]:
            n += 1
            if progress:
                progress(n, total, t["dest"])
            if t["status"] != "new":
                res["skipped"] += 1
                continue
            src, dst = Path(t["src"]), root / t["dest"]
            try:
                if dst.exists():
                    raise OSError("destination appeared since the scan")
                dst.parent.mkdir(parents=True, exist_ok=True)
                part = dst.with_name(dst.name + ".part")
                shutil.copy2(src, part)
                if part.stat().st_size != src.stat().st_size:
                    part.unlink()
                    raise OSError("copy is the wrong size")
                part.rename(dst)
                _journal([{"batch": batch, "ts": tagwrite.now(), "src": str(src), "dest": t["dest"], "move": move, "status": "copied"}], journal)
                if apply_tags and t["changes"]:
                    edits = tagwrite.plan_edits(root, [{"file": t["dest"], **t["changes"]}])
                    for r in tagwrite.write_tags(root, edits, apply=True, journal=tag_journal, batch=batch):
                        if r["status"] in ("error", "refused"):
                            raise tagwrite.TagError("tags: " + r["reason"])
                if move:
                    src.unlink()
                    _journal([{"batch": batch, "ts": tagwrite.now(), "src": str(src), "dest": t["dest"], "status": "source-removed"}], journal)
                res["done"] += 1
            except Exception as e:
                res["errors"].append({"src": str(src), "dest": t["dest"], "error": f"{type(e).__name__}: {e}"})
        _copy_cover(a, root, move)
        if move:
            _prune_empty(Path(a["source"]), plan["source"])
    return res


def _copy_cover(a, root, move):
    if not a.get("cover") or not a["tracks"]:
        return
    adir = (root / a["tracks"][0]["dest"]).parent
    if a["multi_disc"]:
        adir = adir.parent
    c = Path(a["cover"])
    dst = adir / ("cover" + c.suffix.lower())
    if c.is_file() and not any((adir / ("cover" + e)).exists() or (adir / ("folder" + e)).exists() for e in (".jpg", ".jpeg", ".png", ".webp")):
        shutil.copy2(c, dst)
        if move:
            c.unlink()


def _prune_empty(folder, stop):
    """Remove the (now empty) source folders up to, not including, the folder that was scanned."""
    stop = Path(stop).resolve()
    p = Path(folder).resolve()
    while p != stop and stop in p.parents:
        try:
            p.rmdir()
        except OSError:
            return
        p = p.parent


# ---------- undo ----------
def undo(root, batch="last", journal=JOURNAL, apply_=False):
    """Move a batch back: files whose source was removed go back to where they came from; copied-only files are deleted
    from the library. Tags written into the copies went with them (the tag journal still lists them)."""
    rows = []
    try:
        rows = [json.loads(l) for l in Path(journal).read_text(encoding="utf-8").splitlines() if l.strip()]
    except FileNotFoundError:
        pass
    done_b = {r["batch"] for r in rows if r.get("status") == "undone"}
    batches = [b for b in dict.fromkeys(r["batch"] for r in rows) if b not in done_b]
    if not batches:
        raise ValueError("nothing to undo")
    b = batches[-1] if batch == "last" else batch
    if b not in batches:
        raise ValueError(f"no such batch {b}")
    removed = {r["dest"] for r in rows if r["batch"] == b and r["status"] == "source-removed"}
    out = []
    for r in rows:
        if r["batch"] != b or r["status"] != "copied":
            continue
        dst = Path(root) / r["dest"]
        if not dst.is_file():
            out.append((r["dest"], "missing"))
            continue
        if apply_:
            if r["dest"] in removed:
                Path(r["src"]).parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), r["src"])
            else:
                dst.unlink()
        out.append((r["dest"], "restored to " + r["src"] if r["dest"] in removed else "removed from library"))
    if apply_:
        _journal([{"batch": b, "ts": tagwrite.now(), "status": "undone"}], journal)
    return b, out


# ---------- CLI ----------
def format_text(plan, limit=0):
    lines = [f"{plan['files']} audio files in {len(plan['albums'])} albums under {plan['source']}"]
    for a in plan["albums"]:
        lines += ["", f"== {a['artist']}/{a['album']}  [{a['status']}]  {len(a['tracks'])} tracks" + (f"  ({a['year']})" if a["year"] else "")]
        lines += [f"   ! {i}" for i in a["issues"]]
        for t in (a["tracks"] if not limit else a["tracks"][:limit]):
            lines.append(f"   {t['status']:9} {t['src']}\n             -> {t['dest']}" + (f"   [{t['note']}]" if t["note"] else ""))
            lines += [f"             {k}: {v}" for k, v in t["changes"].items()]
    for s in plan["skipped"]:
        lines.append(f"note: {s['path']}: {s['reason']}")
    c = Counter(t["status"] for a in plan["albums"] for t in a["tracks"])
    lines += ["", ", ".join(f"{v} {k}" for k, v in c.items()) or "nothing found"]
    return "\n".join(lines)


def main(argv=None, index=None, canon=None):
    ap = argparse.ArgumentParser(prog="rune import", description="Import new music: check tags, propose fixes, file into the library. Dry run unless --apply.")
    ap.add_argument("source", nargs="?", help="folder (or file) of new music")
    ap.add_argument("--src", default=tagwrite.DEFAULT_SRC, help="library root")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--copy", action="store_true", help="keep the originals (default: move, after each copy is verified)")
    ap.add_argument("--allow-partial", action="store_true", help="import the readable files of an album that has unreadable ones (unfinished download); the rest stay put for a later run")
    ap.add_argument("--no-tags", action="store_true", help="file the music but do not write tag fixes")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--undo", nargs="?", const="last", metavar="BATCH")
    a = ap.parse_args(argv)
    if a.undo:
        try:
            b, res = undo(a.src, a.undo, apply_=a.apply)
        except ValueError as e:
            print("error:", e)
            return 2
        print("undoing batch", b)
        for d, what in res:
            print(f"  {d}: {what}")
        if not a.apply:
            print("dry run: nothing changed. Add --apply.")
        return 0
    if not a.source:
        ap.error("give a folder to import, or --undo")
    if not Path(a.source).exists():
        print("error: not found:", a.source)
        return 2
    if index is None:                       # CLI: the index runesync cached at its last start (no re-probe)
        try:
            index = json.loads((Path.home() / ".cache" / "rune-sync" / "index.json").read_text())
        except Exception:
            index = {}
    plan = scan(a.source, Known(index, canon, a.src))
    print(json.dumps(plan, indent=1) if a.json else format_text(plan))
    if not a.apply:
        print("\ndry run: nothing copied or written. Add --apply to import.")
        return 0
    r = apply(plan, a.src, move=not a.copy, allow_partial=a.allow_partial, apply_tags=not a.no_tags, progress=lambda n, t, d: print(f"[{n}/{t}] {d}", file=sys.stderr))
    print(f"\nbatch {r['batch']}: {r['done']} imported, {r['skipped']} skipped, {len(r['errors'])} errors")
    for h in r["held"]:
        print(f"  held back: {h} has unreadable files (finish the download, or use --allow-partial to import the readable ones)")
    for e in r["errors"]:
        print("  ERROR", e["src"], e["error"])
    return 1 if r["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
