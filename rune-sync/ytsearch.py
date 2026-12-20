"""Find the YouTube link for a recording or an album (#109, part of the YouTube import #107): ranked SUGGESTIONS, never a pick.

  find_links(target, n=4, ...)  -> {"kind", "candidates": [...], "fallback": {...}|None, "queries": [...], "errors": [...]}
  recording(artist, title, length_s=None, album="")  -> a target for a song     (length from MusicBrainz, in seconds)
  release(artist, album, tracks)                     -> a target for an album   (tracks: mbz.lookup_release(...)["tracks"])
  release_from_mbz(mbid)                             -> the same, looked up through mbz

Search is yt-dlp's flat search (`ytsearchN:` for videos, YouTube's playlist-filtered results page for playlists), nothing is downloaded,
and the base arguments are ytfetch's (--ignore-config --no-cookies): no personal detail goes into a request, only the artist/title/album words.

Candidate (what the page can rely on; every key is always present):
  kind        "video" | "playlist" | "album-video" (one video that is the whole album)
  url, id, title, uploader, duration (s, or None)
  score       number, higher is better (roughly -100 .. 100; only the order and the label matter)
  confidence  "high" | "medium" | "low"
  reasons     [str]  plain sentences, good and bad: "length 4:01, 0 s off MusicBrainz (4:01)", "uploader is 'X - Topic' (auto-generated)",
                     "title says 'live', MusicBrainz's does not"
  delta_s     video: duration - MusicBrainz length (None when either is unknown); playlist/album-video: duration of the whole minus the sum of the track lengths
  channel_kind "topic" | "artist" | "vevo" | "other"
  penalties   [str]  the penalty words found (live, cover, slowed ...)
  playlist only: tracks [{ref, title, length_s, video_pos, video_title, duration, diff_s, quality}] with quality "ok" | "off" | "unknown" | "no-video",
                 extras [{pos, title, duration}] (videos no track claims), counts {tracks, ok, off, unknown, missing, extra, videos}, importable True
  album-video: importable False (ytalbum imports a playlist, one link per track, or songs: a single long video is not split)

Ranking, recording: duration against MusicBrainz's length is the strong signal (within DURATION_TOLERANCE s, the same tolerance the import
uses); then the title after "(Official Video)", "lyrics", "HD", "Audio" and the artist prefix are stripped; then the uploader ("Artist - Topic"
auto-generated channels, the artist's own channel and VEVO rank higher; a verified channel helps a little); then penalty words (live, cover,
remix, slowed, sped up, reverb, karaoke, instrumental, 8D, nightcore ...) unless MusicBrainz's own title or album says so.
Ranking, album: for each of the best few playlists, the videos are aligned to the MusicBrainz track list with ytalbum.match (the same
alignment the album import uses), so the per-track quality here is what the import will see. A single video that is as long as the whole
album (sum of the track lengths) is offered too, flagged not importable.

Confidence: "high" needs a duration within tolerance (every track, for a playlist) with a matching title, no penalty word and (for a song) an
artist / Topic / VEVO uploader; "medium" is a
plausible match with one thing off or unknown; "low" is a guess. It is a label for the page, not permission: nothing here ever picks or imports,
the user confirms the pick, and the import confidence rule in ytimport/ytalbum applies again after the download.

Where it is known to fail (KNOWN_FAILURES, returned as `fallback` so the page can offer paste-a-link instead):
  - obscure tracks: nothing on YouTube, or only a wrong song / a fan re-upload with another length; the best guess then ranks "low"
  - region blocks and removed or age-restricted videos: the flat listing cannot tell; the failure shows at download time (ytfetch kind geo/age-gate/removed)
  - playlists that are not the album: fan "best of" lists, other editions (bonus tracks, deluxe) or mixes: the mismatches are flagged per track
  - titles in another script or a translated title: the title check goes quiet and only duration and uploader decide
  - empty results, rate limits or a yt-dlp that needs an update: `errors` says which, and the page should offer paste-a-link
Stdlib; yt-dlp is an external program (tests point ytfetch.YTDLP at a stub).
"""
import argparse, json, re, subprocess, sys
from difflib import SequenceMatcher
from urllib.parse import quote_plus

import mbz, ytalbum, ytfetch
from ytimport import DURATION_TOLERANCE, fmt_dur

PLAYLIST_FILTER = "&sp=EgIQAw%253D%253D"            # YouTube's results-page filter: playlists only
SEARCH_URL = "https://www.youtube.com/results?search_query="
SEARCH_TIMEOUT = 90
MAX_PLAYLISTS = 3               # playlists listed (one request each) per album search
ALBUM_SLACK = 20.0              # s: a single-video album may differ from the track-length sum by this much (+ 1 %)

KNOWN_FAILURES = (
    "obscure tracks: nothing on YouTube, or only a wrong song or a fan re-upload with a different length",
    "region blocks, removed and age-restricted videos cannot be seen in the search listing; they fail at download time",
    "a playlist may be another edition of the album, a best-of list or a mix: check the per-track matches",
    "titles in another script or translated: only duration and uploader are then reliable",
    "empty results, rate limits (HTTP 429) or an out-of-date yt-dlp: update it, wait, or paste a link yourself",
)

# penalty words: (label, regex). Applied to the video title only when MusicBrainz's title/album does not carry the same word.
PENALTIES = (
    ("live", r"\blive\b|\bin concert\b|\bunplugged\b|\bsession\b"), ("cover", r"\bcovers?\b|\bcovered by\b|\btribute\b"),
    ("remix", r"\bremix(ed)?\b|\bbootleg\b|\bmashup\b|\bedit\b"), ("slowed", r"\bslowed\b|\bslow(ed)? ?(\+|and|n)? ?reverb\b"),
    ("sped up", r"\bsped ?up\b|\bspeed ?up\b|\bfast version\b"), ("reverb", r"\breverb\b"), ("karaoke", r"\bkaraoke\b|\bsing along\b|\bbacking track\b"),
    ("instrumental", r"\binstrumental\b"), ("8D", r"\b8d\b|\b16d\b"), ("nightcore", r"\bnightcore\b"), ("acoustic", r"\bacoustic\b"),
    ("reaction", r"\breaction\b|\breacts?\b"), ("bass boosted", r"\bbass ?boost(ed)?\b"),
)
PENALTY_POINTS = {"karaoke": 40, "cover": 35, "slowed": 35, "nightcore": 35, "instrumental": 35, "live": 30, "sped up": 30, "8D": 30,
                  "remix": 25, "reverb": 25, "reaction": 40}
DEFAULT_PENALTY = 20
# noise stripped from a video title before comparing it with the song title
NOISE = re.compile(r"[\(\[][^)\]]*\b(official|video|audio|lyrics?|lyric video|hd|hq|4k|remaster(ed)?|visuali[sz]er|music video|mv|explicit|"
                   r"full|album version|provided to youtube)\b[^)\]]*[\)\]]|\b(official (music )?video|official audio|lyrics?|lyric video|hd|hq|4k|"
                   r"audio only|music video|with lyrics)\b", re.I)


# ---------- targets ----------
def recording(artist, title, length_s=None, album=""):
    return {"kind": "recording", "artist": artist or "", "title": title or "", "length_s": length_s, "album": album or ""}


def release(artist, album, tracks):
    return {"kind": "release", "artist": artist or "", "album": album or "", "tracks": list(tracks or [])}


def release_from_mbz(mbid, lookup=None):
    rel = (lookup or mbz.lookup_release)(mbid)
    if not rel:
        raise ValueError(f"MusicBrainz has no release {mbid}")
    return release(rel["artist"], rel["title"], rel["tracks"])


# ---------- yt-dlp ----------
def _run(args):
    try:
        p = subprocess.run(ytfetch._base_args() + args, capture_output=True, text=True, timeout=SEARCH_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ytfetch.FetchError("network", f"yt-dlp could not run: {e}")
    if p.returncode != 0:
        raise ytfetch.FetchError(ytfetch.classify(p.stderr), ytfetch._last_error(p.stderr))
    try:
        return json.loads(p.stdout)
    except ValueError:
        raise ytfetch.FetchError("unknown", "yt-dlp returned no usable search result")


def _entry(e):
    vid = e.get("id") or ""
    url = e.get("url") if str(e.get("url", "")).startswith("http") else f"https://www.youtube.com/watch?v={vid}"
    return {"id": vid, "url": url, "title": e.get("title") or "", "duration": e.get("duration"),
            "uploader": e.get("channel") or e.get("uploader") or "", "verified": bool(e.get("channel_is_verified")),
            "live": e.get("live_status") in ("is_live", "is_upcoming")}


def search_videos(query, n=8):
    """Flat video search, no download -> [{id, url, title, duration, uploader, verified, live}]."""
    d = _run(["--flat-playlist", "--dump-single-json", "--", f"ytsearch{n}:{query}"])
    return [_entry(e) for e in (d.get("entries") or []) if e and e.get("id") and e.get("ie_key", "Youtube") == "Youtube"]


def search_playlists(query, n=6):
    """Playlist-filtered search -> [{id, url, title, uploader}] (no counts: list the playlist to see its videos)."""
    d = _run(["--flat-playlist", "--playlist-end", str(n), "--dump-single-json", "--", SEARCH_URL + quote_plus(query) + PLAYLIST_FILTER])
    out = []
    for e in d.get("entries") or []:
        if e and e.get("id") and str(e["id"]).startswith(("PL", "OLAK5uy", "RD", "UU")):
            out.append({"id": e["id"], "url": f"https://www.youtube.com/playlist?list={e['id']}", "title": e.get("title") or "",
                        "uploader": e.get("channel") or e.get("uploader") or "", "verified": bool(e.get("channel_is_verified"))})
    return out


# ---------- text and channel helpers ----------
def _first(artist):
    return re.split(r"\s*[;,]\s*", artist or "")[0]


def clean_title(video_title, artist="", title=""):
    """The video title with 'Artist -' in front and '(Official Video)'-style tags removed. Returns the cleaned title."""
    t = NOISE.sub(" ", video_title or "")
    a = mbz.norm(_first(artist))
    m = re.match(r"^\s*(.{1,60}?)\s*[-–—:|]\s+(.+)$", t)
    if m and a and (mbz.norm(m.group(1)) == a or a in mbz.norm(m.group(1))):
        t = m.group(2)
    elif a and mbz.norm(t).startswith(a + " ") and title and mbz.norm(title) in mbz.norm(t):
        t = re.sub(re.escape(_first(artist)), " ", t, count=1, flags=re.I)
    return re.sub(r"\s+", " ", t).strip(" -–—|:")


def title_similarity(video_title, artist, title):
    """0..1: how much the (cleaned) video title looks like the song title."""
    want, got = mbz.norm(title), mbz.norm(clean_title(video_title, artist, title))
    if not want or not got:
        return 0.0
    if got == want:
        return 1.0
    if want in got or (len(got) > 3 and got in want):
        return 0.8
    return SequenceMatcher(None, want, got).ratio() * 0.7


_CHANNEL_TAIL = re.compile(r"(official|music|band|channel|tv|hq|vevo)+$")


def _chan_key(s):
    """Channel/artist comparison key: spaces dropped and trailing 'music'/'official'/'band' words ignored ('JJHellermusic' = 'JJ Heller')."""
    k = mbz.norm(s).replace(" ", "")
    return _CHANNEL_TAIL.sub("", k) or k


def channel_kind(uploader, artist, verified=False):
    """'topic' (auto-generated 'Artist - Topic'), 'vevo', 'artist' (the artist's own channel) or 'other'."""
    up, a = (uploader or "").strip(), mbz.norm(_first(artist))
    low = up.lower()
    base = mbz.norm(re.sub(r"\s*[-–]\s*topic\s*$|\s*vevo\s*$|\s*official\s*$", "", up, flags=re.I))
    if re.search(r"[-–]\s*topic\s*$", low):
        return "topic" if base == a else "other"
    if low.endswith("vevo"):
        return "vevo" if base == a or a.replace(" ", "") == base.replace(" ", "") else "other"
    if base == a or (a and _chan_key(base) == _chan_key(a)):
        return "artist"
    return "other"


def penalty_words(video_title, *known):
    """Penalty words in the video title that MusicBrainz's own titles (`known`) do not carry."""
    t, own = (video_title or "").lower(), " ".join(k or "" for k in known).lower()
    out = []
    for label, rx in PENALTIES:
        if re.search(rx, t) and not re.search(rx, own):
            out.append(label)
    if "slowed" in out and "reverb" in out:
        out.remove("reverb")
    return out


def _label(score, strong, unknown=False):
    """high needs `strong` (duration, title and no penalty all fine); an unknown duration caps at medium."""
    if strong and not unknown and score >= 70:
        return "high"
    return "medium" if score >= 40 else "low"


def consensus_length(lengths_s):
    """MusicBrainz often has many recordings of one song (album cut, live, a 3 s-different compilation master): the length most of them agree
    with (within 3 s) is the studio cut. Ties go to the earlier one in the list (the search's best score). -> seconds | None."""
    ls = [x for x in lengths_s if x]
    if not ls:
        return None
    return max(ls, key=lambda x: (sum(abs(x - y) <= 3 for y in ls), -ls.index(x)))


# ---------- ranking: one recording ----------
def score_video(v, target):
    """-> candidate dict for video v (an entry from search_videos) against a recording target."""
    artist, title, length, album = target["artist"], target["title"], target.get("length_s"), target.get("album", "")
    score, reasons = 0.0, []
    delta, dur = None, v.get("duration")
    if dur and length:
        delta = round(dur - length, 1)
        d = abs(delta)
        if d <= 2:
            score += 45; reasons.append(f"length {fmt_dur(dur)}, {d:g} s off MusicBrainz ({fmt_dur(length)})")
        elif d <= DURATION_TOLERANCE:
            score += 35; reasons.append(f"length {fmt_dur(dur)}, {d:g} s off MusicBrainz ({fmt_dur(length)}): within {DURATION_TOLERANCE:g} s")
        elif d <= 10:
            score += 8; reasons.append(f"length {fmt_dur(dur)} is {d:g} s {'longer' if delta > 0 else 'shorter'} than MusicBrainz ({fmt_dur(length)})")
        elif d <= 30:
            score -= 12; reasons.append(f"length {fmt_dur(dur)} is {d:g} s {'longer' if delta > 0 else 'shorter'} than MusicBrainz ({fmt_dur(length)}): another cut?")
        else:
            score -= 35; reasons.append(f"length {fmt_dur(dur)} is far from MusicBrainz ({fmt_dur(length)})")
    elif dur:
        reasons.append(f"length {fmt_dur(dur)}; MusicBrainz has no length for this recording to compare")
    else:
        reasons.append("the search listing gives no duration")
    sim = title_similarity(v["title"], artist, title)
    if sim >= 1.0:
        score += 25; reasons.append("title matches" + (" (after removing the artist and tags like 'Official Video')" if clean_title(v["title"], artist, title) != v["title"].strip() else ""))
    elif sim >= 0.8:
        score += 15; reasons.append("title contains the song title")
    elif sim >= 0.55:
        score += 3; reasons.append("title is similar to the song title")
    else:
        score -= 20; reasons.append("title does not look like the song title")
    ck = channel_kind(v["uploader"], artist, v.get("verified"))
    if ck == "topic":
        score += 25; reasons.append(f"uploader is {v['uploader']!r} (auto-generated from the label's audio)")
    elif ck in ("artist", "vevo"):
        score += 15; reasons.append(f"uploader {v['uploader']!r} is the artist's own channel" if ck == "artist" else f"uploader {v['uploader']!r} is the artist's VEVO channel")
    elif v.get("verified"):
        score += 3; reasons.append(f"uploader {v['uploader']!r} is a verified channel")
    else:
        reasons.append(f"uploader {v['uploader']!r} is not the artist's channel")
    pens = penalty_words(v["title"], title, album)
    if v.get("live"):
        pens.append("live stream")
    for w in pens:
        score -= PENALTY_POINTS.get(w, DEFAULT_PENALTY)
        reasons.append(f"title says {w!r}, MusicBrainz's does not" if w != "live stream" else "this is a live stream")
    if re.search(r"\blyrics?\b|lyric video", v["title"], re.I):
        score -= 3; reasons.append("lyric video (usually the studio audio, with text on screen)")
    strong = delta is not None and abs(delta) <= DURATION_TOLERANCE and sim >= 0.8 and not pens and ck != "other"   # a re-upload by a stranger is at best medium
    return {"kind": "video", "url": v["url"], "id": v["id"], "title": v["title"], "uploader": v["uploader"], "duration": dur,
            "score": round(score, 1), "confidence": _label(score, strong, unknown=delta is None), "reasons": reasons, "delta_s": delta,
            "channel_kind": ck, "penalties": pens}


# ---------- ranking: one album ----------
def _tracks_of(target):
    return [t for t in target.get("tracks") or []]


def _album_title_sim(video_title, artist, album):
    want, got = mbz.norm(album), mbz.norm(NOISE.sub(" ", video_title or ""))
    a = mbz.norm(_first(artist))
    if a and got.startswith(a + " "):
        got = got[len(a) + 1:]
    if not want or not got:
        return 0.0
    if got == want:
        return 1.0
    if want in got:
        return 0.85
    return SequenceMatcher(None, want, got).ratio() * 0.7


def score_playlist(pl, videos, target):
    """pl: a search_playlists entry; videos: its ytalbum.list_videos rows -> candidate dict (kind playlist) with per-track matching."""
    artist, album, tracks = target["artist"], target["album"], _tracks_of(target)
    multi = max((t["disc"] for t in tracks), default=1) > 1
    pairs, _ = ytalbum.match(videos, tracks)
    claimed = set(pairs.values())
    rows, ok = [], 0
    for ti, t in enumerate(tracks):
        vi = pairs.get(ti)
        v = videos[vi] if vi is not None else None
        diff = ytalbum._diff(v, t) if v else None
        if v is None:
            q = "no-video"
        elif diff is None:
            q = "unknown"
        else:
            q = "ok" if abs(diff) <= DURATION_TOLERANCE else "off"
        ok += q == "ok"
        rows.append({"ref": ytalbum._track_ref(t, multi), "title": t["title"], "length_s": round(t["length_ms"] / 1000, 1) if t.get("length_ms") else None,
                     "video_pos": v["pos"] if v else None, "video_title": v["title"] if v else "", "duration": v["duration"] if v else None,
                     "diff_s": diff, "quality": q})
    extras = [{"pos": v["pos"], "title": v["title"], "duration": v["duration"]} for i, v in enumerate(videos) if i not in claimed]
    n = len(tracks) or 1
    counts = {"tracks": len(tracks), "ok": ok, "off": sum(r["quality"] == "off" for r in rows), "unknown": sum(r["quality"] == "unknown" for r in rows),
              "missing": sum(r["quality"] == "no-video" for r in rows), "extra": len(extras), "videos": len(videos)}
    reasons = [f"{len(videos)} videos for {len(tracks)} MusicBrainz tracks; {ok} of {len(tracks)} within {DURATION_TOLERANCE:g} s of the track length"]
    for r in rows:
        if r["quality"] == "off":
            reasons.append(f"track {r['ref']} {r['title']!r}: video {r['video_pos']} is {fmt_dur(r['duration'])}, MusicBrainz says {fmt_dur(r['length_s'])}")
        elif r["quality"] == "no-video":
            reasons.append(f"track {r['ref']} {r['title']!r} has no video in this playlist")
    for e in extras:
        reasons.append(f"extra video {e['pos']} ({e['title']!r}) matches no track")
    score = 60.0 * ok / n - 8 * counts["off"] - 12 * counts["missing"] - 6 * len(extras) - 3 * counts["unknown"]
    sim = _album_title_sim(pl["title"], artist, album)
    if sim >= 0.85:
        score += 12; reasons.append("playlist title is the album title")
    elif sim >= 0.55:
        score += 4; reasons.append("playlist title is similar to the album title")
    else:
        score -= 10; reasons.append(f"playlist title {pl['title']!r} does not look like the album title")
    ck = channel_kind(pl["uploader"], artist, pl.get("verified"))
    if ck == "topic":
        score += 20; reasons.append(f"playlist is by {pl['uploader']!r} (auto-generated from the label's audio)")
    elif ck in ("artist", "vevo"):
        score += 12; reasons.append(f"playlist is by the artist's own channel ({pl['uploader']!r})")
    else:
        reasons.append(f"playlist uploader {pl['uploader']!r} is not the artist's channel")
    # ytalbum.detect_mix also reads "Song - Artist" titles as artist prefixes, which flags ordinary uploads of one album; only a mix of
    # *uploaders* counts against a playlist here (the title-prefix signal is reported, not scored). The import still applies its own check.
    mix = ytalbum.detect_mix(videos)
    hard = [m for m in mix if m.startswith("different uploaders")]
    if hard:
        score -= 15; reasons.append("looks like a mix, not one album: " + "; ".join(hard))
    for m in mix:
        if m not in hard:
            reasons.append("note: " + m + " (the album import may ask you to choose album / various / songs)")
    strong = ok == len(tracks) and not extras and not hard and sim >= 0.55
    total = sum(v["duration"] or 0 for v in videos)
    want = sum((t.get("length_ms") or 0) for t in tracks) / 1000
    return {"kind": "playlist", "url": pl["url"], "id": pl["id"], "title": pl["title"], "uploader": pl["uploader"], "duration": total or None,
            "score": round(score, 1), "confidence": _label(score, strong), "reasons": reasons, "delta_s": round(total - want, 1) if total and want else None,
            "channel_kind": ck, "penalties": [], "tracks": rows, "extras": extras, "counts": counts, "importable": True}


def score_album_video(v, target):
    """A single video that might be the whole album: its length against the sum of the track lengths."""
    artist, album, tracks = target["artist"], target["album"], _tracks_of(target)
    want = sum((t.get("length_ms") or 0) for t in tracks) / 1000
    dur, score, reasons, delta = v.get("duration"), 0.0, [], None
    if dur and want:
        delta = round(dur - want, 1)
        slack = ALBUM_SLACK + want * 0.01
        if abs(delta) <= slack:
            score += 40; reasons.append(f"length {fmt_dur(dur)} is within {abs(delta):g} s of the {len(tracks)} tracks' total ({fmt_dur(want)})")
        else:
            score -= 30; reasons.append(f"length {fmt_dur(dur)} does not match the tracks' total ({fmt_dur(want)})")
    else:
        reasons.append("no duration to compare with the tracks' total")
    sim = _album_title_sim(v["title"], artist, album)
    score += 20 if sim >= 0.85 else (4 if sim >= 0.55 else -20)
    reasons.append("title names the album" if sim >= 0.85 else "title is similar to the album title" if sim >= 0.55 else "title does not look like the album title")
    ck = channel_kind(v["uploader"], artist, v.get("verified"))
    if ck in ("topic", "artist", "vevo"):
        score += 12; reasons.append(f"uploader {v['uploader']!r} is the artist's channel")
    pens = penalty_words(v["title"], album)
    for w in pens:
        score -= PENALTY_POINTS.get(w, DEFAULT_PENALTY); reasons.append(f"title says {w!r}")
    reasons.append("one video for the whole album: the album import wants a playlist or one link per track, this would not be split into tracks")
    score = min(score, 50.0)                                    # a playlist that lines up track by track is always the better lead
    strong = delta is not None and abs(delta) <= ALBUM_SLACK + want * 0.01 and sim >= 0.85 and not pens
    return {"kind": "album-video", "url": v["url"], "id": v["id"], "title": v["title"], "uploader": v["uploader"], "duration": dur,
            "score": round(score, 1), "confidence": "medium" if strong else "low", "reasons": reasons,
            "delta_s": delta, "channel_kind": ck, "penalties": pens, "importable": False}


# ---------- queries and entry point ----------
def _is_album_video(v, target):
    want = sum((t.get("length_ms") or 0) for t in _tracks_of(target)) / 1000
    return bool(v.get("duration") and want and v["duration"] >= min(want * 0.6, want - 60))


def _fallback(candidates, errors, target):
    best = candidates[0] if candidates else None
    if best and best["confidence"] in ("high", "medium"):
        return None
    if errors and not candidates:
        why = "the search failed: " + errors[0]
    elif not candidates:
        why = "the search found nothing that could match"
    else:
        why = "the best match is only a guess"
    return {"reason": why, "hint": "Paste a link yourself: search YouTube for it and paste the video or playlist URL.", "known_failures": list(KNOWN_FAILURES)}


def find_links(target, n=4, *, video_search=None, playlist_search=None, lister=None):
    """target (recording(...) or release(...)) -> {kind, candidates (best first, at most n), fallback, queries, errors}. Suggestions only: nothing is
    picked or downloaded. The searchers and the lister are replaceable for tests; a search that fails is reported in `errors`, not raised."""
    vs, ps, ls = video_search or search_videos, playlist_search or search_playlists, lister or ytfetch.list_entries
    kind = "release" if target.get("kind") == "release" or "tracks" in target else "recording"
    artist = _first(target["artist"])
    cands, errors, queries, seen = [], [], [], set()

    def ask(fn, q, *a):
        queries.append(q)
        try:
            return fn(q, *a)
        except ytfetch.FetchError as e:
            errors.append(f"{e.kind}: {e}")
            return []

    if kind == "recording":
        vids = []
        for q in dict.fromkeys([f"{artist} {target['title']}".strip(), f"{artist} - Topic {target['title']}".strip()]):
            vids += ask(vs, q, 8)
        for v in vids:
            if v["id"] not in seen:
                seen.add(v["id"])
                cands.append(score_video(v, target))
    else:
        album = target["album"]
        for variant in ytalbum.album_variants(artist, album)[:1]:
            q = f"{artist} {variant}".strip()
            pls = ask(ps, q, 6)
            if not pls:
                pls = ask(ps, f"{variant} full album", 6)
        # the artist's Topic uploads and fan playlists both come back from the same search: list the best few by title and channel
        pls.sort(key=lambda p: -(_album_title_sim(p["title"], artist, album) * 10 + (8 if channel_kind(p["uploader"], artist) == "topic" else 0)))
        for pl in pls[:MAX_PLAYLISTS]:
            if pl["id"] in seen:
                continue
            seen.add(pl["id"])
            try:
                videos = ytalbum.list_videos(pl["url"], lister=ls)
            except ytalbum.YtImportError as e:
                errors.append(str(e)); continue
            cands.append(score_playlist(pl, videos, target))
        for v in ask(vs, f"{artist} {album} full album", 6):
            if v["id"] not in seen and _is_album_video(v, target):
                seen.add(v["id"])
                cands.append(score_album_video(v, target))
    cands.sort(key=lambda c: -c["score"])
    top = cands[:max(1, n)]
    return {"kind": kind, "candidates": top, "fallback": _fallback(top, errors, target), "queries": queries, "errors": errors}


# ---------- CLI ----------
def format_result(res):
    out = []
    if not res["candidates"]:
        out.append("no candidates")
    for i, c in enumerate(res["candidates"], 1):
        out.append(f"{i}. [{c['confidence']}] {c['kind']}  score {c['score']:g}  {fmt_dur(c['duration']) if c['duration'] else '?:??'}  {c['uploader']}")
        out.append(f"   {c['title']}")
        out.append(f"   {c['url']}")
        for r in c["reasons"]:
            out.append(f"     - {r}")
        for t in c.get("tracks") or []:
            if t["quality"] != "ok":
                out.append(f"     ! track {t['ref']} {t['title']!r}: {t['quality']}")
    for e in res["errors"]:
        out.append(f"(search problem: {e})")
    fb = res["fallback"]
    if fb:
        out.append(f"No confident match ({fb['reason']}). {fb['hint']}")
        out.extend("  known to fail: " + k for k in fb["known_failures"])
    out.append("Suggestions only: nothing is imported. Use `rune yt URL ...` / `rune yt-album URL ...` with the link you choose.")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rune yt-find", description="Suggest YouTube links for a song or an album (nothing is downloaded or imported).")
    ap.add_argument("--artist", required=True)
    ap.add_argument("--title", help="a song (use --length to compare durations)")
    ap.add_argument("--album", help="with --title: the album it is on; alone: find the whole album (needs MusicBrainz)")
    ap.add_argument("--length", type=float, help="the recording's length in seconds (MusicBrainz's)")
    ap.add_argument("--release", help="MusicBrainz release id for an album search (otherwise looked up by artist and album)")
    ap.add_argument("-n", type=int, default=4, help="how many candidates to show")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.title and not a.album:
        ap.error("give --title (a song) or --album (a whole album)")
    if not a.title:
        import ytimport
        try:
            rel, cands = ytalbum.find_release(a.artist, a.album, release=a.release)
        except (ytimport.YtImportError, mbz.MbzError) as e:
            print(f"MusicBrainz lookup failed: {e}", file=sys.stderr); return 1
        if not rel:
            print(f"MusicBrainz has no release {a.album!r} by {a.artist!r}; cannot match a playlist against a track list.", file=sys.stderr); return 1
        target = release(rel["artist"], rel["title"], rel["tracks"])
        print(f"MusicBrainz: {rel['artist']} - {rel['title']} ({rel.get('year', '')}), {rel['track_total']} tracks", file=sys.stderr)
    else:
        length = a.length
        if length is None:
            try:
                length = consensus_length([r["length_ms"] / 1000 for r in mbz.search_recordings(a.artist, a.title, "", 15)
                                           if mbz.norm(r["title"]) == mbz.norm(a.title) and r["score"] >= 90 and r.get("length_ms")])
                print(f"MusicBrainz length (most recordings agree): {fmt_dur(length)}" if length else "(MusicBrainz has no length: ranking without a duration)", file=sys.stderr)
            except mbz.MbzError as e:
                print(f"(MusicBrainz length lookup failed: {e}; ranking without a duration)", file=sys.stderr)
        target = recording(a.artist, a.title, length, a.album or "")
    res = find_links(target, a.n)
    print(json.dumps(res, indent=1) if a.json else format_result(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
