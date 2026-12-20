"""MusicBrainz + Cover Art Archive client for rune-sync (stdlib only; no network in tests).

  search_recordings / search_releases / search_release_groups   free-text-ish search by artist, title, album
  lookup_release(mbid)                                          canonical album title/artist/year, discs, tracks, lengths, MBIDs
  cover_candidates(release) / fetch_cover(release)              Cover Art Archive front cover (release first, then its release group)
  search_artists(name)                                          ranked artist candidates (MBID, disambiguation, life-span, score) for the search page (#108)
  discography(artist_mbid, types=None)                          the artist's release groups, one per album/single/EP/..., by year, type-filtered
  group_releases(rg_mbid) / default_release(rg_mbid, release)   a release group's pressings; the chosen one (default: earliest official) as lookup_release()
  resolve(artist, title, album=None)                            a known song (e.g. a Spotify CSV row) -> ranked release candidates with
                                                                full track lists and a cover URL; the CSV-named album ranks first

Politeness: one request per second to musicbrainz.org (shared across the process), a generic User-Agent with no personal details, and
a disk cache under ~/.cache/rune-sync/mbz/ so repeated lookups cost nothing. Tests replace `_http` (and `_sleep`/`_now`) with fixtures.
"""
import hashlib
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "0.1"
USER_AGENT = f"rune-sync/{VERSION} (personal music library tool)"   # generic on purpose: no names, no contact details
MB = "https://musicbrainz.org/ws/2"
CAA = "https://coverartarchive.org"
MIN_INTERVAL = 1.0                       # seconds between musicbrainz.org requests
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "rune-sync" / "mbz"
CACHE_TTL = 30 * 86400                   # release data barely changes; searches too, for our purposes
MISS_TTL = 86400                         # a 404 (e.g. no cover art) is re-checked daily

_sleep = time.sleep
_now = time.monotonic
_last = [0.0]


class MbzError(Exception):
    pass


# ---------------------------------------------------------------- transport

def _http(url, accept="application/json", timeout=30):
    """GET url -> bytes; None on 404. The single network seam: tests replace this."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise MbzError(f"HTTP {e.code} for {url}") from e
    except (urllib.error.URLError, OSError) as e:
        raise MbzError(f"{e} for {url}") from e


def _throttle():
    wait = _last[0] + MIN_INTERVAL - _now()
    if wait > 0:
        _sleep(wait)
    _last[0] = _now()


def _cache_path(key):
    return CACHE_DIR / (hashlib.sha1(key.encode()).hexdigest() + ".json")


def _cached(key, fetch, ttl=CACHE_TTL):
    p = _cache_path(key)
    try:
        if time.time() - p.stat().st_mtime < (ttl if p.stat().st_size > 4 else MISS_TTL):
            return json.loads(p.read_text())
    except (OSError, ValueError):
        pass
    val = fetch()
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(val))
        tmp.replace(p)
    except OSError:
        pass
    return val


def _get(path, **params):
    """Cached, rate-limited JSON GET against the MusicBrainz web service."""
    params["fmt"] = "json"
    url = f"{MB}/{path}?" + urllib.parse.urlencode(sorted(params.items()))

    def fetch():
        _throttle()
        raw = None
        for attempt in range(5):                       # 503 "busy" is common and can last a while; back off and retry (2+4+6+8 s)
            try:
                raw = _http(url)
                break
            except MbzError:
                if attempt == 4:
                    raise
                _sleep(2 * (attempt + 1))
        return json.loads(raw) if raw else None
    return _cached(url, fetch)


# ---------------------------------------------------------------- text helpers

def norm(s):
    """Loose comparison key: accents, case, punctuation, '(Remastered 2009)'-style tails and a leading 'the' ignored."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().replace("&", " and ")
    s = re.sub(r"[\(\[][^)\]]*(remaster|deluxe|edition|version|mix|bonus|expanded|anniversary)[^)\]]*[\)\]]", " ", s)
    s = re.sub(r"\s*[-–]\s*(\d{4}\s+)?(remaster(ed)?|deluxe|single version|album version).*$", " ", s)
    s = re.sub(r"[^\w]+", " ", s).strip()
    return re.sub(r"^the ", "", s)


def _q(s):
    """Escape a value for a quoted Lucene phrase."""
    return (s or "").replace("\\", "\\\\").replace('"', '\\"')


def _credit(ac):
    return "".join(c.get("name", "") + c.get("joinphrase", "") for c in ac or [])


def _credit_ids(ac):
    return [c["artist"]["id"] for c in ac or [] if c.get("artist", {}).get("id")]


# ---------------------------------------------------------------- search

def search_recordings(artist="", title="", album="", limit=25):
    q = " AND ".join(f'{f}:"{_q(v)}"' for f, v in (("recording", title), ("artist", artist), ("release", album)) if v)
    res = _get("recording", query=q, limit=limit) or {}
    return [{"mbid": r["id"], "title": r.get("title", ""), "artist": _credit(r.get("artist-credit")), "length_ms": r.get("length"),
             "score": r.get("score", 0), "releases": r.get("releases", [])} for r in res.get("recordings", [])]


def search_releases(artist="", album="", limit=25):
    q = " AND ".join(f'{f}:"{_q(v)}"' for f, v in (("release", album), ("artist", artist)) if v)
    res = _get("release", query=q, limit=limit) or {}
    return [_release_brief(r) for r in res.get("releases", [])]


def search_release_groups(artist="", album="", limit=25):
    q = " AND ".join(f'{f}:"{_q(v)}"' for f, v in (("releasegroup", album), ("artist", artist)) if v)
    res = _get("release-group", query=q, limit=limit) or {}
    return [{"mbid": g["id"], "title": g.get("title", ""), "artist": _credit(g.get("artist-credit")), "year": (g.get("first-release-date") or "")[:4],
             "primary_type": g.get("primary-type") or "", "secondary_types": g.get("secondary-types", []), "score": g.get("score", 0)}
            for g in res.get("release-groups", [])]


def _release_brief(r):
    rg = r.get("release-group") or {}
    return {"mbid": r["id"], "title": r.get("title", ""), "artist": _credit(r.get("artist-credit")), "date": r.get("date", ""),
            "year": (r.get("date") or "")[:4], "status": r.get("status", ""), "country": r.get("country", ""),
            "rg_mbid": rg.get("id", ""), "primary_type": rg.get("primary-type") or "", "secondary_types": rg.get("secondary-types", []),
            "score": r.get("score", 0)}


# ---------------------------------------------------------------- release lookup

def lookup_release(mbid):
    """Full release: canonical title/artist/year, discs and tracks (number, length, MBIDs). None if unknown."""
    r = _get(f"release/{mbid}", inc="artist-credits+recordings+release-groups")
    return parse_release(r) if r else None


def parse_release(r):
    out = _release_brief(r)
    out["artist_mbids"] = _credit_ids(r.get("artist-credit"))
    out["tracks"] = []
    media = r.get("media") or []
    out["disc_total"] = len(media) or 1
    cov = r.get("cover-art-archive") or {}
    out["has_front"] = bool(cov.get("front"))
    for m in media:
        disc = m.get("position") or 1
        for t in m.get("tracks", []):
            rec = t.get("recording") or {}
            out["tracks"].append({
                "disc": disc, "disc_title": m.get("title", ""),
                "number": t.get("position") or 0, "label": t.get("number", ""),
                "title": t.get("title") or rec.get("title", ""),
                "artist": _credit(t.get("artist-credit") or rec.get("artist-credit")) or out["artist"],
                "length_ms": t.get("length") or rec.get("length"),
                "recording_mbid": rec.get("id", ""), "track_mbid": t.get("id", ""),
            })
    out["track_total"] = len(out["tracks"])
    out["cover"], out["cover_kind"] = _cover_url(out)
    return out


# ---------------------------------------------------------------- artists and discographies (#108)

TYPES = ("album", "single", "ep", "compilation", "live", "soundtrack", "other")     # the normalized type labels, in display order
PAGE = 100                                # MusicBrainz's maximum browse page size
MAX_PAGES = 10                            # safety stop: 1000 release groups is more than any artist in a personal library


def _year(s):
    s = (s or "")[:4]
    return s if s.isdigit() else ""


def search_artists(name, limit=10):
    """Artist name -> ranked candidates (best first). Two artists with the same name differ in `disambiguation`, `country`, `begin`/`end`.

    Each: {mbid, name, sort_name, type, country, area, disambiguation, begin, end (years, '' if unknown), ended (bool), score (0-100)}.
    """
    name = (name or "").strip()
    if not name:
        return []
    q = f'artist:"{_q(name)}" OR alias:"{_q(name)}" OR sortname:"{_q(name)}"'
    res = _get("artist", query=q, limit=limit) or {}
    out = [{"mbid": a["id"], "name": a.get("name", ""), "sort_name": a.get("sort-name", ""), "type": a.get("type") or "",
            "country": a.get("country") or "", "area": (a.get("area") or {}).get("name", ""), "disambiguation": a.get("disambiguation", ""),
            "begin": _year((a.get("life-span") or {}).get("begin")), "end": _year((a.get("life-span") or {}).get("end")),
            "ended": bool((a.get("life-span") or {}).get("ended")), "score": a.get("score", 0)} for a in res.get("artists", [])]
    out.sort(key=lambda a: -a["score"])                                  # stable: MusicBrainz's order breaks ties
    return out


def type_label(primary, secondary=()):
    """MusicBrainz primary + secondary types -> one of TYPES. A live album is 'live', a soundtrack 'soundtrack', and so on."""
    sec = {x.lower() for x in secondary or ()}
    for s, label in (("compilation", "compilation"), ("live", "live"), ("soundtrack", "soundtrack")):
        if s in sec:
            return label
    if sec:                                                              # remix, DJ-mix, demo, mixtape, spokenword, ...
        return "other"
    return {"album": "album", "single": "single", "ep": "ep"}.get((primary or "").lower(), "other")


def discography(artist_mbid, types=None):
    """The artist's release groups, one entry per group (the editions/pressings live inside it), oldest first.

    `types`: None for everything, or an iterable of TYPES labels (e.g. {"album", "ep"}). Each entry: {mbid, title, year, primary_type,
    secondary_types, type (normalized label), disambiguation}. Entries without a date sort last. Pages through the browse endpoint
    (100 per request, rate-limited and cached like every other call).
    """
    want = {t.lower() for t in types} if types else None
    if want and want - set(TYPES):
        raise MbzError(f"unknown type(s) {sorted(want - set(TYPES))}; use {', '.join(TYPES)}")
    groups, offset = [], 0
    for _ in range(MAX_PAGES):
        res = _get("release-group", artist=artist_mbid, limit=PAGE, offset=offset) or {}
        page = res.get("release-groups", [])
        groups += page
        offset += len(page)
        if not page or offset >= res.get("release-group-count", 0):
            break
    out, seen = [], set()
    for g in groups:
        if g["id"] in seen:
            continue
        seen.add(g["id"])
        sec = g.get("secondary-types") or []
        t = type_label(g.get("primary-type"), sec)
        if want and t not in want:
            continue
        out.append({"mbid": g["id"], "title": g.get("title", ""), "year": _year(g.get("first-release-date")), "date": g.get("first-release-date", ""),
                    "primary_type": g.get("primary-type") or "", "secondary_types": sec, "type": t, "disambiguation": g.get("disambiguation", "")})
    out.sort(key=lambda g: (_sortable_date(g["date"]), g["title"].lower()))
    return out


def group_releases(rg_mbid):
    """Every release (pressing) of a release group, best default first. Each: {mbid, title, date, year, status, country, tracks, discs,
    format, disambiguation, default (True on the first)}. Official releases come first, then by date (a bare year sorts after a full
    date in the same year), then the usual-looking pressing: worldwide/US/UK first, fewer tracks (no bonus disc) before more."""
    rels, offset = [], 0
    for _ in range(MAX_PAGES):
        res = _get("release", **{"release-group": rg_mbid, "inc": "media", "limit": PAGE, "offset": offset}) or {}
        page = res.get("releases", [])
        rels += page
        offset += len(page)
        if not page or offset >= res.get("release-count", 0):
            break
    out = []
    for r in rels:
        media = r.get("media") or []
        out.append({"mbid": r["id"], "title": r.get("title", ""), "date": r.get("date", ""), "year": _year(r.get("date")), "status": r.get("status") or "",
                    "country": r.get("country") or "", "tracks": sum(m.get("track-count", 0) for m in media), "discs": len(media) or 1,
                    "format": "+".join(dict.fromkeys(m.get("format") or "" for m in media if m.get("format"))), "disambiguation": r.get("disambiguation", "")})
    pref = {"XW": 0, "US": 1, "GB": 2}
    out.sort(key=lambda r: (r["status"] != "Official", _sortable_date(r["date"]), pref.get(r["country"], 9), r["tracks"] or 999, r["mbid"]))
    for i, r in enumerate(out):
        r["default"] = i == 0
    return out


def _sortable_date(d):
    """'1997' / '1997-05' / '1997-05-21' / '' -> a string where less precise and missing dates sort after full ones of the same prefix."""
    return (d + "-99-99")[:10] if d else "9999-99-99"


def default_release(rg_mbid, release=None):
    """The release to take a track list from -> lookup_release()'s dict (with `tracks`), or None when the group has no release.

    By default the earliest official release of the group (see group_releases); pass `release` (an MBID, e.g. one the page's picker
    chose from group_releases) to use that one instead. Costs one browse plus one lookup (both cached); with `release` just the lookup.
    """
    if release:
        return lookup_release(release)
    rels = group_releases(rg_mbid)
    return lookup_release(rels[0]["mbid"]) if rels else None


# ---------------------------------------------------------------- cover art

def _cover_url(rel):
    """Best-known front cover URL without spending a request: the release's if CAA says it has one, else the release group's."""
    if rel.get("has_front"):
        return f"{CAA}/release/{rel['mbid']}/front", "release"
    if rel.get("rg_mbid"):
        return f"{CAA}/release-group/{rel['rg_mbid']}/front", "release-group"
    return None, None


def cover_candidates(rel):
    """Front-cover URLs to try, best first: release, then release group (a different pressing of the same album is usually fine)."""
    urls = []
    if rel.get("has_front"):
        urls.append(f"{CAA}/release/{rel['mbid']}/front")
    if rel.get("rg_mbid"):
        urls.append(f"{CAA}/release-group/{rel['rg_mbid']}/front")
    return urls


def fetch_cover(rel):
    """Download the front cover for a release dict -> (bytes, url) or (None, None). 404s are remembered for a day."""
    for url in cover_candidates(rel) or ([f"{CAA}/release/{rel['mbid']}/front"] if rel.get("mbid") else []):
        data = _fetch_bytes(url)
        if data:
            return data, url
    return None, None


def _fetch_bytes(url):
    p = CACHE_DIR / (hashlib.sha1(url.encode()).hexdigest() + ".img")
    miss = p.with_suffix(".miss")
    try:
        if p.exists():
            return p.read_bytes()
        if miss.exists() and time.time() - miss.stat().st_mtime < MISS_TTL:
            return None
    except OSError:
        pass
    data = _http(url, accept="image/*")
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        (p if data else miss).write_bytes(data or b"")
    except OSError:
        pass
    return data or None


# ---------------------------------------------------------------- resolving a known song

def _score(rel, album_n, rec_title_n, rec_id):
    """Rank a release as a home for a song. Album the CSV names wins; then proper albums over singles over compilations/live; official first."""
    s, why = 0.0, []
    am = bool(album_n) and norm(rel["title"]) == album_n
    if am:
        s += 100
        why.append("album-match")
    elif album_n and (album_n in norm(rel["title"]) or norm(rel["title"]) in album_n) and norm(rel["title"]):
        s += 40
        why.append("album-close")
    pt, sec = rel.get("primary_type", ""), set(rel.get("secondary_types") or [])
    s += {"Album": 30, "EP": 15, "Single": 10}.get(pt, 5)
    for bad, pen in (("Compilation", 20), ("Live", 20), ("Soundtrack", 5), ("Remix", 20), ("DJ-mix", 25), ("Demo", 20), ("Bootleg", 40)):
        if bad in sec:
            s -= pen
    if rel.get("status") == "Official":
        s += 10
    elif rel.get("status"):
        s -= 10
    tr = _find_track(rel, rec_title_n, rec_id)
    if tr:
        s += 5
    if rel.get("year"):
        s += max(0, 5 - (int(rel["year"]) - 1950) / 20) if rel["year"].isdigit() else 0   # earliest wins ties
    return s, am, tr


def _find_track(rel, title_n, rec_id):
    for t in rel.get("tracks", []):
        if rec_id and t["recording_mbid"] == rec_id:
            return t
    for t in rel.get("tracks", []):
        if norm(t["title"]) == title_n:
            return t
    return None


def resolve(artist, title, album=None, max_candidates=5, search_limit=25):
    """(artist, title, album?) -> ranked release candidates, best first; [] when MusicBrainz has nothing.

    Each candidate is lookup_release()'s dict plus: score, album_match (bool: it is the album the CSV named), track (the wanted song's
    entry in tracks, or None), recording_mbid, default (True on the first one). Candidates are deduplicated by release group, so
    "the album" appears once even if it was pressed in ten countries (the best pressing represents it). Costs one search plus one
    lookup per candidate (all cached).
    """
    artist = re.split(r"\s*[;,]\s*", artist or "")[0]       # CSV artist cells list every credit; search by the first
    title_n, album_n = norm(title), norm(album or "")
    brief, rec_ids = {}, {}
    recs = [r for r in search_recordings(artist, title, "", search_limit) if norm(r["title"]) == title_n and r["score"] >= 70]
    for r in recs:
        for rel in r["releases"]:
            b = _release_brief(rel)
            b["score"] = r["score"]
            brief.setdefault(rel["id"], b)
            rec_ids.setdefault(rel["id"], r["mbid"])
    if album and not any(norm(b["title"]) == album_n for b in brief.values()):     # the named album didn't surface via the recording: ask for it directly
        for b in search_releases(artist, album, 10):
            if norm(b["title"]) == album_n and b["score"] >= 80:
                brief.setdefault(b["mbid"], b)
    if not brief:
        return []
    # cheap pre-rank on search data, then dedupe per release group before spending lookups
    pre = sorted(brief.values(), key=lambda b: -_score(b, album_n, title_n, None)[0])
    seen, picks = set(), []
    for b in pre:
        key = b["rg_mbid"] or b["mbid"]
        if key in seen:
            continue
        seen.add(key)
        picks.append(b)
        if len(picks) >= max_candidates:
            break
    out = []
    for b in picks:
        rel = lookup_release(b["mbid"])
        if not rel:
            continue
        rid = rec_ids.get(b["mbid"]) or next(iter(rec_ids.values()), None)
        score, am, tr = _score(rel, album_n, title_n, rid)
        rel.update(score=score, album_match=am, track=tr, recording_mbid=(tr or {}).get("recording_mbid") or rid or "")
        out.append(rel)
    out.sort(key=lambda r: -r["score"])
    for i, r in enumerate(out):
        r["default"] = i == 0
    return out


def resolve_row(row):
    """Convenience for the CSV-ish dicts used elsewhere (wanted.py rows / spotify rows): needs artist, title, album."""
    return resolve(row.get("artist", ""), row.get("title", ""), row.get("album") or None)
