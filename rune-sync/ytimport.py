"""Single-song YouTube import (#103, part of the YouTube import #107).

  prepare(url, artist, title, album=None, release=None, edits=None)  -> plan   (downloads into staging; writes nothing to the library)
  apply_plan(plan, root)                                              -> {"batch", "done", "errors", "dest"}   (journalled, undoable)
  import_song(url, ..., root, apply="auto"|True|False)                -> (plan, result|None)   prepare + apply in one call
  discard(plan)                                                       drop the staged download of a plan that will not be applied

Metadata comes from what we already know, never from the video title: the song identity (artist, title, album: a Spotify CSV row)
resolved through MusicBrainz (mbz.resolve). MusicBrainz is the truth for track data (title, artist, album, album artist, year,
track/disc, MBIDs, cover from the Cover Art Archive); when it has nothing, the CSV data is used and the file is tagged UNMATCHED=1.

Confidence (plan["confidence"]):
  "high"       a MusicBrainz track was found and the video's duration is within DURATION_TOLERANCE seconds of its length: goes straight in
  "review"     MusicBrainz matched but the duration differs a lot (live cut, 9-minute upload), has no length, or the song is not on the chosen release
  "unmatched"  MusicBrainz has no match: CSV data is used, the file is tagged UNMATCHED=1
review/unmatched plans are shown, not applied, unless the caller says so (CLI --yes). The caller may fix fields (`edits`) or pick another
release (`release` = MBID from plan["candidates"]) and prepare again.

Tags written (besides title, artist, album, albumartist, year, track, disc): SOURCE=youtube, SOURCE_URL=<link>, UNMATCHED=1 (only when
unmatched), MUSICBRAINZ_TRACKID (recording), MUSICBRAINZ_RELEASETRACKID, MUSICBRAINZ_ALBUMID, MUSICBRAINZ_RELEASEGROUPID,
MUSICBRAINZ_ARTISTID, MUSICBRAINZ_ALBUMARTISTID. The native stream is never transcoded; a .webm Opus download is only re-wrapped
(ffmpeg -c copy) to .opus so it can carry tags. The file is placed by importer.apply (copy, size check, journal) and removed from staging
afterwards, so `rune import --undo` takes it out of the library again.

Stdlib; network only through mbz and ytfetch (tests replace both).
"""
import argparse, json, shutil, subprocess, sys
from pathlib import Path

import importer, mbz, tagwrite, ytfetch

DURATION_TOLERANCE = 5.0        # seconds: "within a few seconds" goes straight in
EDITABLE = ("title", "artist", "album", "albumartist", "year", "track", "disc")
DEFAULT_ALBUM = "Singles"       # folder (and album tag) for an unmatched song whose CSV row names no album
SOURCE = "youtube"


class YtImportError(Exception):
    pass


def fmt_dur(sec):
    sec = int(round(sec or 0))
    return f"{sec // 60}:{sec % 60:02d}"


# ---------- fetching ----------
def _default_fetch(url, root=None):
    job = ytfetch.Job.create(Path(root or ytfetch.STAGING), url)
    got = list(job.run())
    if not got:
        failed = job.status()["failed"]
        raise ytfetch.FetchError(failed[0].get("kind", "unknown") if failed else "unknown",
                                 (failed[0].get("error") if failed else "") or "nothing was downloaded")
    return got


def _rewrap(path):
    """.webm (Opus in a Matroska box) -> .opus by stream copy so it can be tagged. Anything else is returned as is."""
    p = Path(path)
    if p.suffix.lower() != ".webm":
        return p
    out = p.with_suffix(".opus")
    r = subprocess.run([ytfetch.FFMPEG, "-nostdin", "-v", "error", "-y", "-i", str(p), "-vn", "-c:a", "copy", str(out)], capture_output=True, text=True)
    if r.returncode != 0 or not out.exists():
        raise YtImportError("could not re-wrap the .webm download as .opus (stream copy): " + (r.stderr.strip()[-200:] or "ffmpeg failed"))
    p.unlink()
    return out


# ---------- planning ----------
def _first_credit(artist):
    import re
    return re.split(r"\s*[;,]\s*", artist or "")[0].strip()


def _summary(c):
    t = c.get("track") or {}
    return {"mbid": c["mbid"], "title": c["title"], "artist": c["artist"], "year": c.get("year", ""), "date": c.get("date", ""),
            "type": c.get("primary_type", ""), "secondary_types": c.get("secondary_types", []), "status": c.get("status", ""),
            "country": c.get("country", ""), "album_match": bool(c.get("album_match")), "default": bool(c.get("default")),
            "track": t.get("number") or 0, "disc": t.get("disc") or 1, "length_ms": t.get("length_ms")}


def choose_release(cands, release=None, title=""):
    """-> (release dict|None, reasons). `release` = a chosen MBID (from plan["candidates"], or any release: it is looked up)."""
    if not release:
        return (cands[0] if cands else None), []
    for c in cands:
        if c["mbid"] == release:
            return c, []
    rel = mbz.lookup_release(release)
    if not rel:
        raise YtImportError(f"MusicBrainz has no release {release}")
    tr = mbz._find_track(rel, mbz.norm(title), None)
    rel.update(track=tr, recording_mbid=(tr or {}).get("recording_mbid", ""), album_match=False, default=False)
    return rel, []


def _matched_tags(rel, tr, artist, title, album):
    """Tags and marker tags from a chosen release (and the wanted song's track on it)."""
    tags = {"album": rel["title"], "albumartist": rel["artist"]}
    if rel.get("year"):
        tags["year"] = rel["year"]
    extras = {"MUSICBRAINZ_ALBUMID": rel["mbid"], "MUSICBRAINZ_RELEASEGROUPID": rel.get("rg_mbid", "")}
    if rel.get("artist_mbids"):
        extras["MUSICBRAINZ_ALBUMARTISTID"] = list(rel["artist_mbids"])
    if tr:
        tags.update(title=tr["title"], artist=tr["artist"], track=str(tr["number"]))
        if rel.get("disc_total", 1) > 1:
            tags["disc"] = str(tr["disc"])
        extras["MUSICBRAINZ_TRACKID"] = tr.get("recording_mbid", "")
        extras["MUSICBRAINZ_RELEASETRACKID"] = tr.get("track_mbid", "")
    else:
        tags.update(title=title, artist=artist)
    return tags, extras


def dest_for(tags, ext, known):
    """<Artist>/<Album>/NN Title.ext (multi-disc: <Album>/CD NN/...) in the library's own spelling of artist and album."""
    aa = tags.get("albumartist") or _first_credit(tags.get("artist")) or "Unknown Artist"
    adir = known.artist_dir(aa)
    aldir = known.album_dir(adir, tags.get("album") or DEFAULT_ALBUM)
    track = importer._num(tags.get("track"))
    disc = importer._num(tags.get("disc"))
    sub = f"CD {disc:02d}" if disc > 1 else ""
    return "/".join(x for x in (adir, aldir, sub, f"{track:02d} {importer.safe(tags.get('title'))}{ext}") if x), adir, aldir


def prepare(url, artist, title, album=None, release=None, edits=None, *, root=None, known=None,
            fetcher=None, resolver=None, cover_fetcher=None, staging=None):
    """Download `url` (one video) and work out how it would be filed. Nothing is written to the library.

    Returns a plan dict (JSON-able except nothing exotic): url, identity, staged (file), info (video title/uploader/duration, for
    display only), confidence, reasons, candidates (releases to pick from), release (the chosen MBID or ""), matched, tags, extras,
    dest (relative to the library), cover (file in staging or ""), duration {video, mbz, diff}.
    root = library root (to spot an existing file and to reuse its folder spellings through `known`)."""
    if not (artist or "").strip() or not (title or "").strip():
        raise YtImportError("need the song's artist and title (from the Spotify CSV row or typed in): they are never read from the video")
    staged = list((fetcher or _default_fetch)(url, staging))
    if len(staged) != 1:
        for s in staged:
            shutil.rmtree(Path(s.path).parent, ignore_errors=True)
        raise YtImportError(f"{url} holds {len(staged)} tracks: this imports a single song (a playlist is an album import)")
    st = staged[0]
    path = _rewrap(st.path)
    info = dict(st.info or {})
    ext = path.suffix.lower()
    if ext not in importer.AUDIO:
        raise YtImportError(f"unsupported download format {ext}")
    cands = (resolver or mbz.resolve)(artist, title, album or None)
    rel, reasons = choose_release(cands, release, title)
    tr = (rel or {}).get("track")
    if rel:
        tags, extras = _matched_tags(rel, tr, artist, title, album)
    else:
        tags = {"title": title, "artist": artist, "album": album or DEFAULT_ALBUM, "albumartist": _first_credit(artist)}
        extras = {"UNMATCHED": "1"}
    extras = {"SOURCE": SOURCE, "SOURCE_URL": info.get("webpage_url") or url, **extras}
    for k, v in (edits or {}).items():
        if k not in EDITABLE:
            raise YtImportError(f"cannot edit {k!r} (editable: {', '.join(EDITABLE)})")
        tags[k] = str(v)
    tags = {k: v for k, v in tags.items() if str(v).strip()}
    extras = {k: v for k, v in extras.items() if v}

    # confidence
    dur = {"video": info.get("duration"), "mbz": None, "diff": None}
    if not rel:
        conf = "unmatched"
        reasons.append("MusicBrainz has no match for this song: using the CSV data, tagged UNMATCHED")
    else:
        conf = "high"
        if not tr:
            conf = "review"
            reasons.append(f"the song is not on release {rel['title']!r}: pick another release or fix the fields")
        elif not tr.get("length_ms"):
            conf = "review"
            reasons.append("MusicBrainz has no length for this track: cannot check the duration")
        elif not info.get("duration"):
            conf = "review"
            reasons.append("the download reports no duration: cannot check it")
        else:
            dur["mbz"] = tr["length_ms"] / 1000
            dur["diff"] = round(info["duration"] - dur["mbz"], 1)
            if abs(dur["diff"]) > DURATION_TOLERANCE:
                conf = "review"
                reasons.append(f"duration mismatch: the video is {fmt_dur(info['duration'])}, MusicBrainz says {fmt_dur(dur['mbz'])} "
                               "(live version, extended cut or wrong upload?)")
    if conf == "unmatched" and not album:
        reasons.append(f"no album named: filing under {DEFAULT_ALBUM!r}")
    if conf == "unmatched" and not importer._num(tags.get("track")):
        reasons.append("no track number known: file name starts with 00 (set one with edits={'track': ...})")

    known = known or importer.Known(root=root)
    dest, adir, aldir = dest_for(tags, ext, known)
    note = ""
    if root and (Path(root) / dest).exists() or dest in known.files:
        note = "a file with this name is already in the library"
        conf = "review" if conf == "high" else conf
        reasons.append(note + ": importing would be skipped")
    cover = ""
    if rel and cover_fetcher is not False:
        data, _ = (cover_fetcher or mbz.fetch_cover)(rel)
        if data:
            cover_p = path.parent / ("cover.png" if data[:4] == b"\x89PNG" else "cover.jpg")
            cover_p.write_bytes(data)
            cover = str(cover_p)
    return {"url": url, "identity": {"artist": artist, "title": title, "album": album or ""}, "staged": str(path), "info": info,
            "confidence": conf, "reasons": reasons, "candidates": [_summary(c) for c in cands], "release": (rel or {}).get("mbid", ""),
            "matched": bool(rel), "tags": tags, "extras": extras, "dest": dest, "exists": bool(note), "cover": cover, "duration": dur}


# ---------- applying ----------
def as_import_plan(plan):
    """The plan in importer.scan's shape, so importer.apply does the filing (copy, size check, journal, cover)."""
    p = Path(plan["staged"])
    adir, aldir = plan["dest"].split("/")[:2]
    t = {"src": str(p), "dest": plan["dest"], "changes": {}, "status": "exists" if plan.get("exists") else "new", "note": ""}
    return {"source": str(p.parent), "files": 1, "skipped": [], "albums": [{
        "key": "yt|" + plan["url"], "source": str(p.parent), "artist": adir, "album": aldir, "tagged_album": plan["tags"].get("album", ""),
        "year": importer._num(plan["tags"].get("year")), "multi_disc": plan["dest"].count("/") > 2, "status": "new", "issues": [],
        "cover": plan.get("cover", ""), "tracks": [t]}]}


def apply_plan(plan, root, *, journal=importer.JOURNAL, tag_journal=tagwrite.JOURNAL, keep_staged=False):
    """File the staged download in the library at plan["dest"], then write tags (and marker tags) into the library copy.
    One importer batch (undo with `rune import --undo` / importer.undo(root)); tag changes are in the tag journal under the same batch.
    The staged file is removed afterwards. Returns {"batch", "done", "errors", "dest"}."""
    root = Path(root)
    ip = as_import_plan(plan)
    if ip["albums"][0]["tracks"][0]["status"] != "new":
        return {"batch": "", "done": 0, "errors": [{"src": plan["staged"], "dest": plan["dest"], "error": "a file with this name is already in the library"}], "dest": plan["dest"]}
    res = importer.apply(ip, root, move=False, apply_tags=False, journal=journal, tag_journal=tag_journal)
    res["dest"] = plan["dest"]
    if res["done"]:
        change = {"file": plan["dest"], **plan["tags"], **{tagwrite.XPREFIX + k: v for k, v in plan["extras"].items()}}
        try:
            edits = tagwrite.plan_edits(root, [change])
            for r in tagwrite.write_tags(root, edits, apply=True, journal=tag_journal, batch=res["batch"]):
                if r["status"] in ("error", "refused"):
                    raise tagwrite.TagError("tags: " + r["reason"])
        except Exception as e:           # a half-tagged file must not stay: take the copy out again and say so
            res["errors"].append({"src": plan["staged"], "dest": plan["dest"], "error": f"{type(e).__name__}: {e}"})
            res["done"] = 0
            try:
                importer.undo(root, res["batch"], journal=journal, apply_=True)
            except Exception:
                pass
    if not keep_staged and res["done"]:
        discard(plan)
    return res


def discard(plan):
    """Remove the staged download (and its cover) of a plan. Safe to call twice."""
    p = Path(plan["staged"])
    for f in (p, Path(plan["cover"]) if plan.get("cover") else None):
        if f:
            f.unlink(missing_ok=True)
    try:
        if not any(x for x in p.parent.iterdir() if x.suffix not in (".json",)):
            shutil.rmtree(p.parent, ignore_errors=True)
    except OSError:
        pass


def import_song(url, artist, title, album=None, release=None, edits=None, *, root, apply="auto", **kw):
    """prepare + apply. apply="auto": file it when confidence is "high", otherwise stop (plan returned, result None, staged file
    kept for apply_plan). apply=True: file it whatever the confidence (the caller reviewed it). apply=False: plan only (staged
    file discarded). -> (plan, result|None). journal/tag_journal/known/fetcher/resolver/cover_fetcher pass through to the parts."""
    jk = {k: kw.pop(k) for k in ("journal", "tag_journal") if k in kw}
    plan = prepare(url, artist, title, album, release, edits, root=root, **kw)
    go = apply is True or (apply == "auto" and plan["confidence"] == "high")
    if not go:
        if apply is False:
            discard(plan)
        return plan, None
    return plan, apply_plan(plan, root, **jk)


# ---------- CLI ----------
def format_plan(plan):
    t, i, d = plan["tags"], plan["info"], plan["duration"]
    L = [f"{plan['identity']['artist']} - {plan['identity']['title']}" + (f"  [{plan['identity']['album']}]" if plan["identity"]["album"] else ""),
         f"video: {i.get('uploader', '')!r} {i.get('title', '')!r} ({fmt_dur(d['video']) if d['video'] else 'duration unknown'}, {Path(plan['staged']).suffix})",
         f"match: " + (f"MusicBrainz release {t.get('album')!r} ({plan['release']})" if plan["matched"] else "none"),
         f"confidence: {plan['confidence']}"]
    L += [f"   ! {r}" for r in plan["reasons"]]
    L += [f"-> {plan['dest']}"] + [f"   {k}: {v}" for k, v in t.items()] + [f"   {k}: {v}" for k, v in plan["extras"].items()]
    L.append("   cover: " + ("from Cover Art Archive" if plan["cover"] else "none found"))
    if len(plan["candidates"]) > 1:
        L.append("releases (pick one with --release MBID):")
        for c in plan["candidates"]:
            L.append(f"   {'*' if c['mbid'] == plan['release'] else ' '} {c['mbid']}  {c['title']} - {c['artist']} ({c['year']}) {c['type']}"
                     + ("  [named album]" if c["album_match"] else ""))
    return "\n".join(L)


def main(argv=None, **kw):
    ap = argparse.ArgumentParser(prog="rune yt", description="Import one song from a YouTube link. Tags come from the song identity you give "
                                 "(Spotify CSV row) and MusicBrainz, never from the video title. Files it when the match is high-confidence; "
                                 "otherwise shows the plan, and --yes files it anyway.")
    ap.add_argument("url")
    ap.add_argument("--artist", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--album", help="album the CSV row names (makes it the default release)")
    ap.add_argument("--release", metavar="MBID", help="use this MusicBrainz release (see the list in the plan)")
    ap.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE", help="override a tag (" + ", ".join(EDITABLE) + "); repeatable")
    ap.add_argument("--yes", action="store_true", help="file it even when the match is low-confidence or unmatched")
    ap.add_argument("--dry-run", action="store_true", help="show the plan only, never file it")
    ap.add_argument("--src", default=tagwrite.DEFAULT_SRC, help="library root")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    edits = {}
    for s in a.set:
        k, _, v = s.partition("=")
        if not v:
            ap.error(f"--set wants FIELD=VALUE, got {s!r}")
        edits[k.strip()] = v.strip()
    try:
        index = json.loads((Path.home() / ".cache" / "rune-sync" / "index.json").read_text())
    except Exception:
        index = {}
    try:
        plan, res = import_song(url=a.url, artist=a.artist, title=a.title, album=a.album, release=a.release, edits=edits, root=a.src,
                                apply=False if a.dry_run else (True if a.yes else "auto"), known=importer.Known(index, None, a.src), **kw)
    except (YtImportError, ytfetch.FetchError, mbz.MbzError) as e:
        print("error:", e, file=sys.stderr)
        return 2
    print(json.dumps({"plan": plan, "result": res}, indent=1) if a.json else format_plan(plan))
    if res is None:
        if not a.dry_run:
            discard(plan)
            print(f"\nnot filed ({plan['confidence']}): review the plan, fix with --set / --release, or add --yes to file it as shown.")
        else:
            print("\ndry run: nothing filed.")
        return 0
    print(f"\nbatch {res['batch']}: {res['done']} imported, {len(res['errors'])} errors  (undo: rune import --undo)")
    for e in res["errors"]:
        print("  ERROR", e["error"])
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
