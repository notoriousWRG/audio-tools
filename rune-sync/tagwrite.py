"""Write tag fixes into the music files (#64). Tags only: the audio stream is never rewritten.

Hybrid with cleanup.py: plain tag fixes (title, artist, album, albumartist, track, disc, year, genre) go into the
files; things that are not tags (album_order, album_art, display aliases) stay as rules in data/cleanup.json.

Every change goes through ONE function, write_tags():
  * dry run unless apply=True (CLI: --apply);
  * each field change is appended to a journal (data/tag-journal.jsonl, tracked in git): file, field, old value,
    new value, timestamp, batch id. `--undo` replays the old values;
  * refuses a file that changed since it was read (size/mtime fingerprint, and the old value we planned from must
    still be what is in the file), so an edit never clobbers a tag changed by another tool (beets, Picard, ...).

Genre (and artist) are multi-value: genre=["Rock", "Pop"] writes two GENRE comments / a multi-value TCON / two
©gen atoms. Formats: FLAC, Ogg Opus/Vorbis, MP3 (ID3), M4A/ALAC/AAC. WAV carries no usable tags (use the overlay).

Extra (non-standard) tags, e.g. SOURCE=youtube or MUSICBRAINZ_ALBUMID, are edited through the same path under the field
name "x:NAME" (journalled and undoable like any field). They are Vorbis comments (FLAC/Opus/Ogg), TXXX frames (MP3) and
"----:com.apple.iTunes:NAME" freeform atoms (M4A), i.e. the same places Picard and friends put them.

Needs mutagen (a project dependency).
"""
import argparse, json, os, shutil, sys, time, uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
JOURNAL = HERE / "data" / "tag-journal.jsonl"
DEFAULT_SRC = "/mnt/greenmedia/music"   # fstab mount of the Green Media drive (see /mnt/gm)

# field -> mutagen "easy" key
FIELDS = {"title": "title", "artist": "artist", "album": "album", "albumartist": "albumartist",
          "track": "tracknumber", "disc": "discnumber", "year": "date", "genre": "genre"}
SINGLE = {"track", "disc", "year", "title", "album"}      # one value; the rest may hold several


class TagError(Exception):
    pass


def _open(path):
    import mutagen
    try:
        f = mutagen.File(str(path), easy=True)
    except Exception as e:
        raise TagError(f"cannot read tags: {e}")
    if f is None or not hasattr(f, "save"):
        raise TagError("unsupported format")
    if type(f).__name__ == "WAVE":
        raise TagError("unsupported format (WAV has no tags; use the album_order overlay)")
    if f.tags is None:
        f.add_tags()
    return f


def _vals(f, key):
    try:
        v = f.tags.get(key) if f.tags is not None else None
    except Exception:
        v = None
    return [str(x) for x in (v or [])]


XPREFIX = "x:"


def _is_x(field):
    return field.startswith(XPREFIX) and len(field) > len(XPREFIX)


def _raw(path):
    import mutagen
    try:
        f = mutagen.File(str(path))
    except Exception as e:
        raise TagError(f"cannot read tags: {e}")
    if f is None or not hasattr(f, "save"):
        raise TagError("unsupported format")
    if f.tags is None:
        f.add_tags()
    return f


def _xkind(f):
    n = type(f).__name__
    if n == "MP4":
        return "mp4"
    if n == "MP3" or type(f.tags).__name__ == "ID3":
        return "id3"
    return "vorbis"


def _xvals(f, name):
    """Values of an extra tag from a non-easy mutagen file."""
    k, tags = _xkind(f), f.tags
    try:
        if k == "mp4":
            return [bytes(v).decode("utf-8", "replace") for v in tags.get("----:com.apple.iTunes:" + name, [])]
        if k == "id3":
            fr = tags.get("TXXX:" + name)
            return [str(x) for x in fr.text] if fr is not None else []
        return [str(x) for x in (tags.get(name) or [])]
    except Exception:
        return []


def _xset(f, name, values):
    k, tags = _xkind(f), f.tags
    if k == "mp4":
        from mutagen.mp4 import MP4FreeForm
        key = "----:com.apple.iTunes:" + name
        if values:
            tags[key] = [MP4FreeForm(v.encode("utf-8")) for v in values]
        else:
            tags.pop(key, None)
    elif k == "id3":
        from mutagen.id3 import TXXX
        tags.delall("TXXX:" + name)
        if values:
            tags.add(TXXX(encoding=3, desc=name, text=values))
    else:
        if values:
            tags[name] = values
        else:
            tags.pop(name, None)


def read_extra(path, name):
    """Values of the extra tag `name` in a file ([] when absent)."""
    return _xvals(_raw(path), name)


def fingerprint(path):
    st = os.stat(path)
    return [st.st_size, st.st_mtime_ns]


def read_tags(path):
    """-> {field: [values]} for the supported fields (empty list = absent)."""
    f = _open(path)
    return {k: _vals(f, v) for k, v in FIELDS.items()}


def _norm_value(field, value):
    if isinstance(value, (str, int)):
        value = [value]
    out = [str(v).strip() for v in value if str(v).strip()]
    if field in SINGLE and len(out) > 1:
        raise TagError(f"{field} takes one value")
    return out


def _with_total(field, old, new):
    """track/disc: '5' written over '3/12' keeps the '/12'."""
    if field in ("track", "disc") and new and "/" not in new[0] and old and "/" in old[0]:
        return [new[0] + "/" + old[0].split("/", 1)[1]]
    return new


def _same(field, a, b):
    if field in ("track", "disc"):
        return [x.split("/")[0].lstrip("0") for x in a] == [x.split("/")[0].lstrip("0") for x in b]
    return a == b


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _journal_append(journal, rows):
    journal.parent.mkdir(parents=True, exist_ok=True)
    with open(journal, "a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def read_journal(journal=JOURNAL):
    rows = []
    try:
        for line in Path(journal).read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    except FileNotFoundError:
        pass
    return rows


def plan_edits(root, changes):
    """changes: [{"file": rel, field: value, ...}] (one dict per file, any of FIELDS) -> edit list for write_tags,
    each carrying the fingerprint and old value read now (the 'file has not changed since it was read' guard)."""
    edits = []
    for ch in changes:
        rel = ch["file"]
        p = Path(root) / rel
        fp = fingerprint(p)
        cur = read_tags(p)
        raw = None
        for field, value in ch.items():
            if field == "file":
                continue
            if _is_x(field):
                raw = raw or _raw(p)
                edits.append({"file": rel, "field": field, "value": value, "expect_old": _xvals(raw, field[len(XPREFIX):]), "fp": fp})
                continue
            if field not in FIELDS:
                raise TagError(f"unknown field {field!r}")
            edits.append({"file": rel, "field": field, "value": value, "expect_old": cur[field], "fp": fp})
    return edits


def write_tags(root, edits, apply=False, journal=JOURNAL, batch=None, verify_audio=False, undo_of=None, backup_dir=None):
    """The one write path. edits: [{"file": rel, "field": f, "value": str|list, "expect_old": [..]?, "fp": [size, mtime_ns]?}].
    Returns one result per file: {"file", "status": planned|written|unchanged|refused|error, "changes": [{field, old, new}], "reason"}.
    Nothing is touched unless apply=True. With apply, the journal entries are appended BEFORE the file is saved."""
    batch = batch or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    by_file = {}
    for e in edits:
        by_file.setdefault(e["file"], []).append(e)
    results = []
    for rel, group in by_file.items():
        res = {"file": rel, "status": "planned", "changes": [], "reason": ""}
        results.append(res)
        p = Path(root) / rel
        try:
            if not p.is_file():
                raise TagError("file not found")
            fp_now = fingerprint(p)
            fps = [e["fp"] for e in group if e.get("fp")]
            if any(list(fp) != fp_now for fp in fps):
                res.update(status="refused", reason="file changed since it was read")
                continue
            f = _open(p)
            xf = _raw(p) if any(_is_x(e["field"]) for e in group) else None
            changes = []
            for e in group:
                field = e["field"]
                if not _is_x(field) and field not in FIELDS:
                    raise TagError(f"unknown field {field!r}")
                old = _xvals(xf, field[len(XPREFIX):]) if _is_x(field) else _vals(f, FIELDS[field])
                if "expect_old" in e and e["expect_old"] is not None and not _same(field, old, list(e["expect_old"])):
                    res.update(status="refused", reason=f"{field} changed since it was read ({old!r} != {e['expect_old']!r})")
                    changes = None
                    break
                new = _with_total(field, old, _norm_value(field, e["value"]))
                if _same(field, old, new):
                    continue
                changes.append({"field": field, "old": old, "new": new})
            if changes is None:
                continue
            res["changes"] = changes
            if not changes:
                res["status"] = "unchanged"
                continue
            if not apply:
                continue
            if backup_dir and not undo_of:        # whole-file copy first: tags may force a full rewrite of the file
                dst = Path(backup_dir) / batch / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)
            audio_before = audio_hash(p) if verify_audio else None
            ts = now()
            _journal_append(journal, [{"batch": batch, "ts": ts, "file": rel, "field": c["field"], "old": c["old"],
                                       "new": c["new"], "status": "pending", **({"undo_of": undo_of} if undo_of else {})}
                                      for c in changes])
            for c in changes:
                if _is_x(c["field"]):
                    continue
                if c["new"]:
                    f[FIELDS[c["field"]]] = c["new"]
                elif f.tags is not None and FIELDS[c["field"]] in f.tags:
                    del f[FIELDS[c["field"]]]
            if any(not _is_x(c["field"]) for c in changes):
                f.save()
            if xf is not None and any(_is_x(c["field"]) for c in changes):
                if any(not _is_x(c["field"]) for c in changes):
                    xf = _raw(p)               # re-read: the easy save above rewrote the file's tags
                for c in changes:
                    if _is_x(c["field"]):
                        _xset(xf, c["field"][len(XPREFIX):], c["new"])
                xf.save()
            if verify_audio and audio_hash(p) != audio_before:
                raise TagError("AUDIO CHANGED after tag write - undo this batch immediately")
            _journal_append(journal, [{"batch": batch, "ts": now(), "file": rel, "status": "done", "fp": fingerprint(p)}])
            res["status"] = "written"
        except TagError as e:
            res.update(status="error", reason=str(e))
        except Exception as e:      # mutagen/OS errors: report per file, keep going
            res.update(status="error", reason=f"{type(e).__name__}: {e}")
    return results


def audio_hash(path):
    """md5 of the decoded-container audio packets (ffmpeg -c copy), unaffected by tags. For verification only."""
    import subprocess
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a", "-c", "copy", "-f", "md5", "-"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise TagError("ffmpeg could not hash the audio: " + r.stderr.strip()[-200:])
    return r.stdout.strip()


# ---------- undo ----------
def batches(journal=JOURNAL):
    """[(batch id, number of field changes, undone?)] oldest first."""
    rows = read_journal(journal)
    undone = {r["undo_of"] for r in rows if r.get("undo_of")}
    seen, out = {}, []
    for r in rows:
        if r.get("status") == "pending" and not r.get("undo_of"):
            if r["batch"] not in seen:
                seen[r["batch"]] = [r["batch"], 0, r["batch"] in undone]
                out.append(seen[r["batch"]])
            seen[r["batch"]][1] += 1
    return out


def undo_edits(batch, journal=JOURNAL):
    """The edits that put a batch back, newest first. expect_old = the value the batch wrote, so a file edited
    since is refused rather than overwritten."""
    rows = [r for r in read_journal(journal) if r.get("batch") == batch and r.get("status") == "pending"
            and not r.get("undo_of")]
    return [{"file": r["file"], "field": r["field"], "value": r["old"], "expect_old": r["new"]} for r in reversed(rows)]


def undo(root, batch="last", apply=False, journal=JOURNAL):
    bs = [b for b in batches(journal) if not b[2]]
    if batch == "last":
        if not bs:
            raise TagError("nothing to undo")
        batch = bs[-1][0]
    elif batch not in {b[0] for b in batches(journal)}:
        raise TagError(f"no such batch {batch}")
    return batch, write_tags(root, undo_edits(batch, journal), apply=apply, journal=journal, undo_of=batch)


# ---------- CLI ----------
def _show(results, apply):
    n = {}
    for r in results:
        n[r["status"]] = n.get(r["status"], 0) + 1
        print(f"{r['status']:9} {r['file']}" + (f"  ({r['reason']})" if r["reason"] else ""))
        for c in r["changes"]:
            print(f"            {c['field']}: {c['old']} -> {c['new']}")
    print(", ".join(f"{v} {k}" for k, v in n.items()) or "nothing to do")
    if not apply and any(r["changes"] for r in results):
        print("dry run: nothing written. Add --apply to write.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rune tags", description="Write tag fixes into music files (tags only, dry run unless --apply).")
    ap.add_argument("files", nargs="*", help="files, relative to --src (or absolute)")
    ap.add_argument("--src", default=DEFAULT_SRC)
    ap.add_argument("--journal", default=str(JOURNAL))
    ap.add_argument("--apply", action="store_true", help="really write (default is a dry run)")
    ap.add_argument("--backup-dir", metavar="DIR", help="copy each file to DIR/<batch>/<path> before its tags are written (optional; the journal already restores tags)")
    ap.add_argument("--verify-audio", action="store_true", help="hash the audio stream before/after each write (slow)")
    ap.add_argument("--from-json", metavar="FILE", help='bulk changes: [{"file": "A/B/01 x.flac", "genre": ["Rock","Pop"]}, ...]')
    ap.add_argument("--undo", nargs="?", const="last", metavar="BATCH", help="put a journal batch back (default: the last one)")
    ap.add_argument("--list-batches", action="store_true")
    for k in FIELDS:
        ap.add_argument("--" + k, action="append", help=f"set {k}" + (" (repeat for several)" if k not in SINGLE else ""))
    a = ap.parse_args(argv)
    journal = Path(a.journal)
    if a.list_batches:
        for b, n, u in batches(journal):
            print(b, n, "changes", "(undone)" if u else "")
        return 0
    try:
        if a.undo:
            batch, res = undo(a.src, a.undo, a.apply, journal)
            print("undoing batch", batch)
        else:
            changes = []
            if a.from_json:
                changes += json.loads(Path(a.from_json).read_text())
            vals = {k: getattr(a, k) for k in FIELDS if getattr(a, k)}
            for f in a.files:
                p = Path(f)
                rel = str(p.relative_to(a.src)) if p.is_absolute() else f
                changes.append({"file": rel, **vals})
            if not changes:
                ap.error("give files and --field values, --from-json, or --undo")
            res = write_tags(a.src, plan_edits(a.src, changes), apply=a.apply, journal=journal, verify_audio=a.verify_audio, backup_dir=a.backup_dir)
    except TagError as e:
        print("error:", e)
        return 2
    _show(res, a.apply)
    return 1 if any(r["status"] in ("error", "refused") for r in res) else 0


if __name__ == "__main__":
    sys.exit(main())
