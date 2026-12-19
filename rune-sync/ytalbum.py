"""Album YouTube import (#104, part of the YouTube import #107): a playlist (or one link per track) as an album.

  prepare_album(urls, artist, album, release=None, mapping=None, kind=None, ...)  -> plan   (lists the links, resolves the release, matches; downloads nothing)
  download_album(plan, ...)                    downloads what the plan will file, one video at a time; failures are recorded, call again to retry them
  apply_album(plan, root)                      -> {"batch", "done", "errors", "failed", "owned", "cover", "dest"}   one importer batch, cover saved once
  import_album(urls, ..., root, apply="auto"|True|False)  -> (plan, result|None)   all of it
  discard_album(plan)                          drop whatever is staged for a plan that will not be applied
  match(videos, tracks, pins)                  the pure alignment (no I/O) the web page can call again after the user corrects a mapping

The MusicBrainz track list is the truth: tracks, numbers, discs, titles and artists come from the release (mbz), never from video titles.
Videos are aligned to it by order first and duration second (a sequence alignment, so an intro video or a missing track does not shift
everything after it). Anything that is not a clean 1:1 match is reported in plan["reasons"] and stops the import for review:

  extra video       a video no track claims (intro, bonus upload, duplicate): plan["extras"]
  missing video     a track nobody has a video for (and not already in the library)
  duration off      a matched video more than DURATION_TOLERANCE s away from the MusicBrainz length (checked again after the download)
  looks like a mix  different uploaders or artist prefixes: choose `kind` = "album" | "various" (Various Artists) | "songs" (one by one)
  no release        MusicBrainz has no such album: confidence "unmatched", nothing can be filed

The caller corrects with `mapping` {video: track}: video = playlist position (1-based) or video id; track = "N" (disc 1), "D-N", or "skip"
to leave a video out; prepare again (pass videos=plan["videos"] to skip listing again). confidence "high" goes straight in; "review"/"unmatched"
plans are shown, not applied, unless the caller says so (CLI --yes).

Tracks already in the library are not downloaded or filed. A track present only as a SOURCE=youtube copy counts as present but is listed in
plan["tracks"][i]["status"] == "owned-youtube". Re-running the same import after a partial failure therefore fetches only what is still
missing. Files get the same tags as singles (ytimport): SOURCE=youtube, SOURCE_URL, MusicBrainz ids. Stdlib; network only through mbz and ytfetch.
"""
import argparse, json, re, shutil, sys, uuid
from collections import Counter
from pathlib import Path

import importer, mbz, tagwrite, ytfetch, ytimport
import scanutil as su
from ytimport import YtImportError, DURATION_TOLERANCE, fmt_dur

KINDS = ("album", "various", "songs")
VA = importer.VA
MIX_SHARE = 0.7                 # the biggest uploader / artist prefix must cover at least this share, or it looks like a mix
GAP = -4.0                      # alignment cost of leaving a video or a track unmatched
SKIP_WORDS = ("skip", "-", "none", "")


# ---------- the pure part: aligning videos to the MusicBrainz track list ----------
def _score(video, track, tol=DURATION_TOLERANCE):
    d, ln = video.get("duration"), track.get("length_ms")
    if not d or not ln:
        return 3.0                                   # nothing to compare: order alone decides
    diff = abs(d - ln / 1000)
    return 10.0 - diff if diff <= tol else max(-6.0, 4.0 - diff / 5)    # closer is better even inside the tolerance: ties must not shift tracks     # off by a lot still beats two gaps (-8): shown as "duration off", not dropped


def _align(vs, ts, tol):
    """Best order-preserving pairing of vs and ts (lists of (index, dict)) -> {track index: video index}."""
    n, m = len(vs), len(ts)
    S = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        S[i][0] = i * GAP
    for j in range(1, m + 1):
        S[0][j] = j * GAP
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            S[i][j] = max(S[i - 1][j - 1] + _score(vs[i - 1][1], ts[j - 1][1], tol), S[i - 1][j] + GAP, S[i][j - 1] + GAP)
    out, i, j = {}, n, m
    while i > 0 and j > 0:
        if abs(S[i][j] - (S[i - 1][j - 1] + _score(vs[i - 1][1], ts[j - 1][1], tol))) < 1e-9:
            out[ts[j - 1][0]] = vs[i - 1][0]
            i, j = i - 1, j - 1
        elif abs(S[i][j] - (S[i - 1][j] + GAP)) < 1e-9:
            i -= 1
        else:
            j -= 1
    return out


def match(videos, tracks, pins=None, tol=DURATION_TOLERANCE):
    """videos, tracks: lists of dicts (duration in s / length_ms). pins: {video index: track index | None (= leave this video out)}.
    -> ({track index: video index}, {left-out video indexes}). Pinned pairs are taken as given; the rest is aligned by order and duration."""
    pins = pins or {}
    pairs = {t: v for v, t in pins.items() if t is not None}
    left_out = {v for v, t in pins.items() if t is None}
    vs = [(i, v) for i, v in enumerate(videos) if i not in pins]
    ts = [(i, t) for i, t in enumerate(tracks) if i not in pairs]
    pairs.update(_align(vs, ts, tol))
    return pairs, left_out


def _track_ref(t, multi):
    return f"{t['disc']}-{t['number']}" if multi else str(t["number"])


def parse_mapping(mapping, videos, tracks):
    """{video ref: track ref} -> {video index: track index | None}. Raises YtImportError on an unknown or doubly-claimed ref."""
    pins, claimed = {}, {}
    for k, v in (mapping or {}).items():
        vi = next((i for i, x in enumerate(videos) if str(x["pos"]) == str(k).strip() or x["id"] == str(k).strip()), None)
        if vi is None:
            raise YtImportError(f"mapping: no video {k!r} in the playlist (use its position 1..{len(videos)} or its video id)")
        if str(v).strip().lower() in SKIP_WORDS:
            pins[vi] = None
            continue
        m = re.fullmatch(r"\s*(\d+)(?:[-.:](\d+))?\s*", str(v))
        if not m:
            raise YtImportError(f"mapping: track {v!r} is not N, D-N or skip")
        disc, num = (int(m.group(1)), int(m.group(2))) if m.group(2) else (1, int(m.group(1)))
        ti = next((i for i, t in enumerate(tracks) if (t["disc"], t["number"]) == (disc, num)), None)
        if ti is None:
            raise YtImportError(f"mapping: the release has no track {disc}-{num}")
        if ti in claimed:
            raise YtImportError(f"mapping: videos {videos[claimed[ti]]['pos']} and {videos[vi]['pos']} both claim track {disc}-{num}")
        claimed[ti] = vi
        pins[vi] = ti
    return pins


# ---------- mix detection ----------
def _who(name):
    n = mbz.norm(re.sub(r"\s*[-–]\s*topic\s*$|\s*vevo\s*$|\s*official\s*$", "", name or "", flags=re.I))
    return n


def detect_mix(videos, artist=""):
    """-> list of reasons why the playlist looks like a mix of artists (empty: looks like one album).
    Titles are read as 'Artist - Song' or 'Song - Artist': the side that is the same on most videos (or that names the album's
    artist) is the artist, so uploads of one album in either style are not a mix."""
    out = []
    ups = Counter(_who(v.get("uploader")) for v in videos if v.get("uploader"))
    ups.pop("", None)
    if len(ups) > 1 and max(ups.values()) / sum(ups.values()) < MIX_SHARE:
        out.append("different uploaders: " + ", ".join(f"{k} ({c})" for k, c in ups.most_common(4)))
    parts = [m.groups() for v in videos for m in [re.match(r"^(.{2,60}?)\s+[-–]\s+(\S.*)$", v.get("title") or "")] if m]
    if sum(1 for _ in parts) < max(3, len(videos) // 2):
        return out
    def side(x):                                            # 'Radiohead (Official Video)' and 'Radiohead [HD]' are the same artist
        return _who(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", x))
    pre = Counter(side(l) for l, r in parts)
    suf = Counter(side(r) for l, r in parts)
    pre.pop("", None); suf.pop("", None)
    a = _who(artist)

    def one_artist(side, counts):                           # this side is the artist for most videos
        if a and sum(1 for x in side if a in _who(x)) / len(side) >= MIX_SHARE:
            return True
        return bool(counts) and max(counts.values()) / sum(counts.values()) >= MIX_SHARE
    if one_artist([l for l, r in parts], pre) or one_artist([r for l, r in parts], suf):
        return out
    if len(pre) > 1 and sum(pre.values()) >= max(3, len(videos) // 2):
        out.append("video titles name different artists: " + ", ".join(f"{k} ({c})" for k, c in pre.most_common(4)))
    return out


# ---------- listing and release ----------
def list_videos(urls, lister=None):
    """One or more links (playlist, or one link per track) -> [{pos, id, url, title, uploader, duration}] in order."""
    out = []
    for url in ([urls] if isinstance(urls, str) else urls):
        try:
            lst = (lister or ytfetch.list_entries)(url.strip())
        except ytfetch.FetchError as e:
            raise YtImportError(f"could not list {url}: {e}")
        for e in lst["entries"]:
            out.append({"pos": len(out) + 1, "id": e["id"], "url": e["url"], "title": e.get("title") or "",
                        "uploader": e.get("uploader") or "", "duration": e.get("duration")})
    if not out:
        raise YtImportError("no videos found at that link")
    return out


def album_variants(artist, album):
    """Names to search MusicBrainz for. Spotify and video titles often put the artist in front of the album
    ('The Family Force 5 Christmas Pageant'); MusicBrainz lists it as 'Christmas Pageant'."""
    out, album = [album], (album or "").strip()
    a = mbz.norm(artist)
    words = album.split()
    for i in range(1, min(len(words), 8)):                  # drop the leading words that spell the artist's name
        if a and mbz.norm(" ".join(words[:i])) == a and len(words) > i:
            out.append(" ".join(words[i:]))
            break
    return out


def find_release(artist, album, n_videos=0, release=None, search=None, lookup=None):
    """-> (release dict | None, candidates [brief dicts]). With no MBID: releases titled `album` by `artist`, one per release group, the best
    first (track count equal to the number of videos, then proper albums, official, earliest)."""
    lookup = lookup or mbz.lookup_release
    if release:
        rel = lookup(release)
        if not rel:
            raise YtImportError(f"MusicBrainz has no release {release}")
        return rel, [_brief(rel)]
    first = re.split(r"\s*[;,]\s*", artist or "")[0]
    seen, rels = set(), []
    for variant in album_variants(first, album):           # the name as given, then without the artist's name in front of it
        want = mbz.norm(variant)
        for b in sorted((search or mbz.search_releases)(first, variant, 25), key=lambda b: -b.get("score", 0)):
            if mbz.norm(b["title"]) != want or 0 < (b.get("score") or 0) < 80:
                continue
            key = b.get("rg_mbid") or b["mbid"]
            if key in seen:
                continue
            seen.add(key)
            rel = lookup(b["mbid"])
            if rel:
                rels.append(rel)
            if len(rels) >= 5:
                break
        if rels:
            break
    rels.sort(key=lambda r: (r["track_total"] != n_videos, r.get("primary_type") != "Album", r.get("status") != "Official", r.get("year") or "9999"))
    return (rels[0] if rels else None), [_brief(r) for r in rels]


def _brief(r):
    return {"mbid": r["mbid"], "title": r["title"], "artist": r["artist"], "year": r.get("year", ""), "type": r.get("primary_type", ""),
            "status": r.get("status", ""), "country": r.get("country", ""), "tracks": r.get("track_total", len(r.get("tracks", []))),
            "discs": r.get("disc_total", 1)}


# ---------- what the library already holds ----------
def owned_tracks(root, known, adir, aldir, tracks):
    """{track index: {"path": library-relative path or "", "youtube": bool}} for the album folder, by title (or disc+number)."""
    out = {}
    d = Path(root) / adir / aldir if root else None
    files = []
    if d and d.is_dir():
        for f in importer.find_files(d):
            try:
                t = tagwrite.read_tags(f)
            except Exception:
                t = {}
            title = (t.get("title") or [""])[0] or re.sub(r"^\d+\s*[-._]?\s*", "", f.stem)
            num = importer._num((t.get("track") or [""])[0]) or importer.guess_from_name(f)[1]
            disc = importer._num((t.get("disc") or [""])[0]) or importer.disc_from_folder(f) or 1
            try:
                yt = any(str(x).lower() == "youtube" for x in tagwrite.read_extra(f, "SOURCE"))
            except Exception:
                yt = False
            files.append((su.title_key(title), (disc, num), f.relative_to(root).as_posix(), yt))
    for i, t in enumerate(tracks):
        tk = su.title_key(t["title"])
        hit = next((f for f in files if f[0] == tk), None) or next((f for f in files if f[1] == (t["disc"], t["number"]) and f[1][1]), None)
        if hit:
            out[i] = {"path": hit[2], "youtube": hit[3]}
        elif tk in known.titles.get((adir, aldir), set()):
            out[i] = {"path": "", "youtube": False}
    return out


# ---------- planning ----------
def _dest(tags, ext, known, multi):
    aa = tags.get("albumartist") or "Unknown Artist"
    adir = known.artist_dir(aa)
    aldir = known.album_dir(adir, tags.get("album") or ytimport.DEFAULT_ALBUM)
    sub = f"CD {importer._num(tags.get('disc')):02d}" if multi else ""
    name = f"{importer._num(tags.get('track')):02d} {importer.safe(tags.get('title'))}{ext}"
    return "/".join(x for x in (adir, aldir, sub, name) if x), adir, aldir


def prepare_album(urls, artist, album, release=None, mapping=None, kind=None, *, root=None, known=None, videos=None, lister=None,
                  releaser=None, staging=None, tolerance=DURATION_TOLERANCE):
    """Work out how the playlist would be filed. Nothing is downloaded or written. `videos` = a previous plan["videos"] (skips listing).
    `releaser(artist, album, n_videos, release)` -> (release dict|None, candidates) replaces the MusicBrainz lookup. Returns the plan dict."""
    if not (artist or "").strip() or not (album or "").strip():
        raise YtImportError("need the album's artist and title (from the Spotify CSV or typed in): they are never read from the videos")
    if kind not in (None, *KINDS):
        raise YtImportError(f"kind must be one of {', '.join(KINDS)}")
    videos = videos or list_videos(urls, lister)
    rel, cands = (releaser or find_release)(artist, album, len(videos), release)
    known = known or importer.Known(root=root)
    plan = {"urls": [urls] if isinstance(urls, str) else list(urls or []), "identity": {"artist": artist, "album": album}, "kind": kind or "album",
            "kind_chosen": bool(kind), "videos": videos, "release": (rel or {}).get("mbid", ""), "candidates": cands, "matched": bool(rel),
            "mapping": dict(mapping or {}), "tracks": [], "extras": [], "cover": "", "rg_mbid": (rel or {}).get("rg_mbid", ""),
            "has_front": bool((rel or {}).get("has_front")), "staging": str(Path(staging or ytfetch.STAGING) / ("album-" + uuid.uuid4().hex[:8])),
            "tolerance": tolerance, "mix": detect_mix(videos, artist), "album": {}}
    if not rel:
        plan.update(confidence="unmatched", reasons=[f"MusicBrainz has no release {album!r} by {artist!r}: nothing to take the track list from "
                                                       "(give --release MBID); this import needs it"])
        return plan
    tracks = rel["tracks"]
    multi = rel.get("disc_total", 1) > 1
    pins = parse_mapping(mapping, videos, tracks)
    pairs, left_out = match(videos, tracks, pins, tolerance)
    va = plan["kind"] == "various"
    tags_album = {"album": rel["title"], "albumartist": VA if va else rel["artist"], "year": rel.get("year", ""), "multi_disc": multi}
    plan["album"] = {**tags_album, "title": rel["title"], "artist": rel["artist"], "disc_total": rel.get("disc_total", 1)}
    rows = []
    for i, t in enumerate(tracks):
        tags, extras = ytimport._matched_tags(rel, t, t["artist"], t["title"], rel["title"])
        if va:
            tags["albumartist"] = VA
            extras.pop("MUSICBRAINZ_ALBUMARTISTID", None)
        vi = pairs.get(i)
        v = videos[vi] if vi is not None else None
        extras = {"SOURCE": ytimport.SOURCE, "SOURCE_URL": (v or {}).get("url", ""), **extras}
        tags = {k: x for k, x in tags.items() if str(x).strip()}
        dest, adir, aldir = _dest(tags, ".m4a", known, multi)
        rows.append({"index": i, "disc": t["disc"], "number": t["number"], "ref": _track_ref(t, multi), "title": t["title"], "artist": t["artist"],
                     "length_ms": t.get("length_ms"), "video": v, "diff": _diff(v, t), "owned": None, "status": "", "state": "", "tags": tags,
                     "extras": {k: x for k, x in extras.items() if x}, "dest": dest, "staged": "", "error": "", "kind": ""})
    if rows:
        own = owned_tracks(root, known, *(rows[0]["dest"].split("/")[:2]), tracks)
        for r in rows:
            r["owned"] = own.get(r["index"])
            r["status"] = ("owned-youtube" if r["owned"]["youtube"] else "owned") if r["owned"] else ("new" if r["video"] else "no-video")
            r["state"] = "pending" if r["status"] == "new" else "skipped"
    plan["tracks"] = rows
    plan["extras"] = [{**videos[i], "why": ("left out by the mapping" if i in left_out else "no track on the release claims it"),
                       "left_out": i in left_out} for i in range(len(videos)) if i not in set(pairs.values())]
    _assess(plan)
    return plan


def _diff(video, track):
    if video and video.get("duration") and track.get("length_ms"):
        return round(video["duration"] - track["length_ms"] / 1000, 1)
    return None


def _assess(plan):
    """(Re)compute plan["reasons"], plan["failed"] and plan["confidence"] from the rows: also used after a download."""
    reasons, tol = [], plan["tolerance"]
    rows = plan["tracks"]
    if not plan["matched"]:
        return
    for e in plan["extras"]:
        if not e["left_out"]:
            reasons.append(f"extra video {e['pos']} ({e['title']!r}, {fmt_dur(e['duration']) if e['duration'] else 'length unknown'}) matches no track"
                           + (": an intro, or a track the playlist repeats?" if e["pos"] == 1 else ""))
    miss = [r for r in rows if r["status"] == "no-video"]
    for r in miss:
        reasons.append(f"track {r['ref']} {r['title']!r} has no video in the playlist")
    off = [r for r in rows if r["video"] and r["diff"] is not None and abs(r["diff"]) > tol]
    for r in off:
        reasons.append(f"duration off for track {r['ref']} {r['title']!r}: video {r['video']['pos']} is {fmt_dur(r['video']['duration'])}, "
                       f"MusicBrainz says {fmt_dur(r['length_ms'] / 1000)}")
    unknown = [r for r in rows if r["video"] and r["diff"] is None]
    notes = []
    if unknown and any(r["state"] != "done" for r in unknown):
        notes.append(f"{sum(r['state'] != 'done' for r in unknown)} matched video(s) have no known duration yet: matched by order only, checked after the download")
    for r in unknown:
        if r["state"] == "done":
            reasons.append(f"cannot check the duration of track {r['ref']} {r['title']!r} (MusicBrainz has no length, or the download reports none)")
    plan["notes"] = notes
    if plan["mix"] and not plan["kind_chosen"]:
        reasons.append("this looks like a mix, not one album (" + "; ".join(plan["mix"]) + "): choose kind = album, various (Various Artists) or songs")
    plan["reasons"] = [x for x in reasons if x]
    plan["failed"] = [{"ref": r["ref"], "title": r["title"], "url": r["video"]["url"], "kind": r["kind"], "error": r["error"]}
                      for r in rows if r["state"] == "failed"]
    plan["confidence"] = "review" if plan["reasons"] else "high"
    plan["counts"] = {"tracks": len(rows), "new": sum(r["status"] == "new" for r in rows), "owned": sum(r["status"] == "owned" for r in rows),
                      "owned_youtube": sum(r["status"] == "owned-youtube" for r in rows), "missing": len(miss), "extra": sum(not e["left_out"] for e in plan["extras"]),
                      "downloaded": sum(r["state"] == "done" for r in rows), "failed": len(plan["failed"])}


# ---------- downloading ----------
def download_album(plan, *, fetcher=None, cover_fetcher=None, progress=None):
    """Download the videos the plan will file (not the owned ones), one at a time through the fetch layer. A failure is recorded on its
    row (state "failed", kind, error) and the rest carry on; call again to retry only the failed (or still pending) ones. Downloaded
    durations are checked against MusicBrainz: a mismatch lands in plan["reasons"] and the confidence drops to "review"."""
    if not plan["matched"]:
        raise YtImportError("no MusicBrainz release: nothing to download for")
    stage = Path(plan["staging"])
    todo = [r for r in plan["tracks"] if r["state"] in ("pending", "failed")]
    for n, r in enumerate(todo, 1):
        if progress:
            progress(n, len(todo), r)
        try:
            got = list((fetcher or ytimport._default_fetch)(r["video"]["url"], stage))
            if len(got) != 1:
                for s in got:
                    shutil.rmtree(Path(s.path).parent, ignore_errors=True)
                raise ytfetch.FetchError("unknown", f"{r['video']['url']} holds {len(got)} tracks, expected one video")
            path = ytimport._rewrap(got[0].path)
            if path.suffix.lower() not in importer.AUDIO:
                raise ytfetch.FetchError("unknown", f"unsupported download format {path.suffix}")
        except (ytfetch.FetchError, YtImportError) as e:
            r.update(state="failed", kind=getattr(e, "kind", "unknown"), error=str(e))
            continue
        info = got[0].info or {}
        if info.get("duration"):
            r["video"]["duration"] = info["duration"]
        r["diff"] = _diff(r["video"], {"length_ms": r["length_ms"]})
        if info.get("webpage_url"):
            r["extras"]["SOURCE_URL"] = info["webpage_url"]
        r["staged"], r["state"], r["error"], r["kind"] = str(path), "done", "", ""
        r["dest"] = r["dest"].rsplit(".", 1)[0] + path.suffix.lower()
    if plan["tracks"] and not plan["cover"] and cover_fetcher is not False and any(r["state"] == "done" for r in plan["tracks"]):
        data, _ = (cover_fetcher or mbz.fetch_cover)({"mbid": plan["release"], "rg_mbid": plan["rg_mbid"],
                                                      "has_front": plan["has_front"]})
        if data:
            stage.mkdir(parents=True, exist_ok=True)
            p = stage / ("cover.png" if data[:4] == b"\x89PNG" else "cover.jpg")
            p.write_bytes(data)
            plan["cover"] = str(p)
    _assess(plan)
    return plan


# ---------- applying ----------
def apply_album(plan, root, *, journal=importer.JOURNAL, tag_journal=tagwrite.JOURNAL, keep_staged=False):
    """File every downloaded track in the library as ONE importer batch (undo: `rune import --undo` / importer.undo), write tags and marker
    tags into the library copies (same batch in the tag journal), save the cover once. Tracks that failed to download are reported, not
    filed. Staged files of filed tracks are removed. -> {"batch", "done", "errors", "failed", "owned", "cover", "dest"}."""
    if not plan["matched"]:
        raise YtImportError("no MusicBrainz release: nothing can be filed")
    root = Path(root)
    rows = [r for r in plan["tracks"] if r["state"] == "done" and r["staged"] and Path(r["staged"]).is_file()]
    ts = [{"src": r["staged"], "dest": r["dest"], "changes": {}, "status": "exists" if (root / r["dest"]).exists() else "new", "note": ""} for r in rows]
    adir, aldir = (rows[0]["dest"].split("/")[:2]) if rows else ("", "")
    ip = {"source": plan["staging"], "files": len(ts), "skipped": [], "albums": [{
        "key": "yt|" + ",".join(plan["urls"]), "source": plan["staging"], "artist": adir, "album": aldir, "tagged_album": plan["album"]["album"],
        "year": importer._num(plan["album"]["year"]), "multi_disc": plan["album"]["multi_disc"], "status": "new", "issues": [],
        "cover": plan["cover"], "tracks": ts}]}
    res = importer.apply(ip, root, move=False, apply_tags=False, journal=journal, tag_journal=tag_journal) if ts else \
        {"batch": "", "done": 0, "skipped": 0, "held": [], "errors": []}
    bad = {e["dest"] for e in res["errors"]}
    filed = []
    for r, t in zip(rows, ts):
        if t["status"] != "new":
            res["errors"].append({"src": r["staged"], "dest": r["dest"], "error": "a file with this name is already in the library"})
            continue
        if r["dest"] in bad:
            continue
        try:
            change = {"file": r["dest"], **r["tags"], **{tagwrite.XPREFIX + k: v for k, v in r["extras"].items()}}
            for x in tagwrite.write_tags(root, tagwrite.plan_edits(root, [change]), apply=True, journal=tag_journal, batch=res["batch"]):
                if x["status"] in ("error", "refused"):
                    raise tagwrite.TagError("tags: " + x["reason"])
            filed.append(r)
        except Exception as e:                     # a half-tagged file must not stay in the library
            (root / r["dest"]).unlink(missing_ok=True)
            res["errors"].append({"src": r["staged"], "dest": r["dest"], "error": f"{type(e).__name__}: {e}"})
    res["done"] = len(filed)
    if not filed:
        res["batch"] = ""
    for r in filed:
        r["state"] = "filed"
        if not keep_staged:
            Path(r["staged"]).unlink(missing_ok=True)
            try:
                Path(r["staged"]).parent.rmdir()
            except OSError:
                pass
    _assess(plan)
    if not keep_staged and not any(r["state"] == "done" for r in plan["tracks"]):
        discard_album(plan)
    cover = bool(filed) and any((root / adir / aldir).glob("cover.*"))
    res.update(failed=plan["failed"], owned=[{"ref": r["ref"], "title": r["title"], "youtube": r["status"] == "owned-youtube"}
                                           for r in plan["tracks"] if r["status"].startswith("owned")],
               cover=cover, dest=f"{adir}/{aldir}" if rows else "")
    return res


def discard_album(plan):
    """Remove everything staged for a plan (downloads and cover). Safe to call twice."""
    for r in plan["tracks"]:
        if r.get("staged"):
            Path(r["staged"]).unlink(missing_ok=True)
            try:
                Path(r["staged"]).parent.rmdir()
            except OSError:
                pass
            r["staged"] = ""
            if r["state"] == "done":
                r["state"] = "pending"
    shutil.rmtree(plan["staging"], ignore_errors=True)
    plan["cover"] = ""


def import_album(urls, artist, album, release=None, mapping=None, kind=None, *, root, apply="auto", fetcher=None, cover_fetcher=None,
                 progress=None, journal=importer.JOURNAL, tag_journal=tagwrite.JOURNAL, **kw):
    """prepare + download + apply. apply="auto": go ahead only when the plan is "high" confidence (a clean 1:1 match) and nothing downloaded
    disagrees with MusicBrainz; otherwise stop (plan returned, result None; downloads, if any, stay staged for apply_album).
    apply=True: file what downloaded, whatever the confidence (the caller reviewed the plan). apply=False: plan only, nothing downloaded.
    A track that fails to download is recorded, never stops the others; the rest is filed and the failure is in result["failed"].
    kind="songs": each matched track is imported on its own through ytimport.import_song (one batch each; result["songs"]).
    -> (plan, result|None). kw: known, lister, releaser, staging, videos, tolerance pass to prepare_album."""
    plan = prepare_album(urls, artist, album, release, mapping, kind, root=root, **kw)
    if apply is False or not plan["matched"] or (apply == "auto" and plan["confidence"] != "high"):
        return plan, None
    if plan["kind"] == "songs":
        return plan, _import_songs(plan, root, apply, fetcher, journal, tag_journal, kw.get("known"))
    download_album(plan, fetcher=fetcher, cover_fetcher=cover_fetcher, progress=progress)
    if apply == "auto" and plan["confidence"] != "high":
        return plan, None                            # a download disagreed with MusicBrainz: stop for review
    return plan, apply_album(plan, root, journal=journal, tag_journal=tag_journal)


def _import_songs(plan, root, apply, fetcher, journal, tag_journal, known):
    out = []
    for r in plan["tracks"]:
        if r["status"] != "new":
            continue
        p, res = ytimport.import_song(r["video"]["url"], r["artist"], r["title"], plan["album"]["title"], plan["release"], root=root,
                                      apply=apply, fetcher=fetcher, journal=journal, tag_journal=tag_journal, known=known, cover_fetcher=False)
        out.append({"ref": r["ref"], "title": r["title"], "confidence": p["confidence"], "result": res})
        if res is None:
            ytimport.discard(p)
    return {"songs": out, "done": sum(bool(o["result"] and o["result"]["done"]) for o in out)}


# ---------- CLI ----------
def format_plan(plan):
    a = plan["identity"]
    L = [f"{a['artist']} - {a['album']}   ({len(plan['videos'])} videos)"]
    if not plan["matched"]:
        L.append("match: none")
    else:
        al = plan["album"]
        L.append(f"match: MusicBrainz release {al['title']!r} by {al['artist']} ({plan['release']}), {plan['counts']['tracks']} tracks"
                 + (f", {al['disc_total']} discs" if al["disc_total"] > 1 else "") + f"; filing as {plan['kind']}")
    L.append(f"confidence: {plan['confidence']}")
    L += [f"   ! {r}" for r in plan["reasons"]] + [f"   . {n}" for n in plan.get("notes", [])]
    for r in plan["tracks"]:
        v = r["video"]
        mark = {"new": "new", "owned": "have", "owned-youtube": "have (YouTube copy)", "no-video": "NO VIDEO"}[r["status"]]
        L.append(f"  {r['ref']:>5} {r['title'][:38]:38} {fmt_dur((r['length_ms'] or 0) / 1000):>5}  "
                 + (f"<- video {v['pos']:<3} {fmt_dur(v['duration']) if v['duration'] else '?':>5}" + (f" ({r['diff']:+.0f}s)" if r["diff"] is not None and abs(r["diff"]) > plan["tolerance"] else "")
                    if v else "<- (none)") + f"   [{mark}]" + (f"  FAILED {r['kind']}: {r['error']}" if r["state"] == "failed" else ""))
    for e in plan["extras"]:
        L.append(f"  extra video {e['pos']:<3} {e['title'][:38]!r} {fmt_dur(e['duration']) if e['duration'] else '?'}  [{'left out' if e['left_out'] else 'EXTRA'}]")
    if plan["mix"]:
        L.append("mix signals: " + "; ".join(plan["mix"]) + "   (--as album | various | songs)")
    if len(plan["candidates"]) > 1:
        L.append("releases (pick one with --release MBID):")
        for c in plan["candidates"]:
            L.append(f"   {'*' if c['mbid'] == plan['release'] else ' '} {c['mbid']}  {c['title']} - {c['artist']} ({c['year']}) {c['tracks']} tracks")
    c = plan.get("counts")
    if c:
        L.append(f"to import: {c['new']}; already in library: {c['owned'] + c['owned_youtube']}" + (f" ({c['owned_youtube']} only as a YouTube copy)" if c["owned_youtube"] else ""))
    return "\n".join(L)


def main(argv=None, **kw):
    ap = argparse.ArgumentParser(prog="rune yt-album", description="Import an album from a YouTube playlist (or one link per track). The MusicBrainz "
                                 "track list is the truth: videos are matched to it by order and duration, tags never come from video titles. "
                                 "A clean match is filed; anything else is shown for review, and --yes files what matches anyway.")
    ap.add_argument("url", nargs="+", help="playlist link, or one link per track in order")
    ap.add_argument("--artist", required=True)
    ap.add_argument("--album", required=True)
    ap.add_argument("--release", metavar="MBID", help="use this MusicBrainz release (see the list in the plan)")
    ap.add_argument("--map", action="append", default=[], metavar="VIDEO=TRACK",
                    help="match a video (playlist position or video id) to a track (N, D-N) or leave it out (skip); repeatable")
    ap.add_argument("--as", dest="kind", choices=KINDS, help="when the playlist looks like a mix: one album, Various Artists, or songs one by one")
    ap.add_argument("--yes", action="store_true", help="file what matches even when the plan needs review")
    ap.add_argument("--dry-run", action="store_true", help="show the plan only: nothing is downloaded or filed")
    ap.add_argument("--src", default=tagwrite.DEFAULT_SRC, help="library root")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    mapping = {}
    for s in a.map:
        k, _, v = s.partition("=")
        if not k.strip():
            ap.error(f"--map wants VIDEO=TRACK, got {s!r}")
        mapping[k.strip()] = v.strip()
    try:
        index = json.loads((Path.home() / ".cache" / "rune-sync" / "index.json").read_text())
    except Exception:
        index = {}
    kw.setdefault("known", importer.Known(index, None, a.src))
    prog = lambda n, t, r: print(f"[{n}/{t}] downloading {r['ref']} {r['title']}", file=sys.stderr)
    try:
        plan, res = import_album(a.url, a.artist, a.album, a.release, mapping, a.kind, root=a.src, progress=prog,
                                 apply=False if a.dry_run else (True if a.yes else "auto"), **kw)
    except (YtImportError, ytfetch.FetchError, mbz.MbzError) as e:
        print("error:", e, file=sys.stderr)
        return 2
    print(json.dumps({"plan": plan, "result": res}, indent=1) if a.json else format_plan(plan))
    if res is None:
        if not a.dry_run:
            discard_album(plan)
            print(f"\nnot filed ({plan['confidence']}): fix with --map VIDEO=TRACK / --release / --as, or add --yes to file what matches.")
        else:
            print("\ndry run: nothing downloaded or filed.")
        return 0
    if "songs" in res:
        print(f"\n{res['done']} songs imported one by one (undo each: rune import --undo BATCH)")
        return 0
    print(f"\nbatch {res['batch'] or '-'}: {res['done']} imported, {len(res['owned'])} already in the library, {len(res['failed'])} failed, "
          f"{len(res['errors'])} errors  (undo: rune import --undo)")
    for f in res["failed"]:
        print(f"  FAILED {f['ref']} {f['title']}: {f['kind']}: {f['error']}")
    if res["failed"]:
        print("  run the same command again to retry only those.")
    for e in res["errors"]:
        print("  ERROR", e["error"])
    return 1 if res["errors"] or res["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
