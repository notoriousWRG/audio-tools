"""The wishlist's stored part (#110, part of the YouTube import #107): what the to-buy list cannot compute from the library and the Spotify exports.

One small file, data/wishlist.json (next to genres.json / manual-matches.json; gitignored, it is personal):

  {"version": 1,
   "manual": [{"id": "m-ab12cd34", "artist": "..", "album": "..", "year": "2008", "rg": "<MusicBrainz release-group id>", "added": "2026-12-19",
               "tracks": ["Title", ...]}],            # added by hand from the search page; an album-level add lists the album's tracks, a track-level add one
   "playlists": {"<playlist name>": [{"pos": 12, "uri": "spotify:track:..", "title": "..", "artist": "..", "album": "..", "year": "..", "dur": 200}]}}
                                                      # placement: where each still-wanted song sits in each playlist it came from

The computed part (wanted.py) reads the Spotify CSVs and the library on every call; this file only adds
  * manual: items that are wanted whatever any playlist says. Whether one is still wanted is decided against the library each time, so a song you
    buy drops off the wishlist without this file being touched (the entry stays here, hidden, as a record);
  * playlists: a snapshot of each playlist's wanted songs with their position, refreshed from the CSV every time the page asks. It keeps the
    relationship (song X is #12 on playlist Y) when a CSV is later replaced or removed, so a wanted song never loses where it came from.
Stdlib only; writes are atomic (temp file + rename) and only when something changed.
"""
import datetime, json, os, re, uuid
from pathlib import Path

import ownership
import scanutil as su

PATH = Path(__file__).resolve().parent / "data" / "wishlist.json"


def load(path=None):
    try:
        d = json.loads(Path(path or PATH).read_text())
    except (OSError, ValueError):
        d = {}
    return {"version": 1, "manual": [m for m in d.get("manual", []) if isinstance(m, dict) and m.get("artist")],
            "playlists": {k: v for k, v in (d.get("playlists") or {}).items() if isinstance(v, list)}}


def save(store, path=None):
    p = Path(path or PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(store, indent=1, ensure_ascii=False, sort_keys=True))
    os.replace(tmp, p)


def _key(artist, album):
    return ownership._akey(artist), su.album_key(album or "")


def add(artist, album="", tracks=(), year="", rg="", path=None):
    """Add a whole album (give its track titles) or one song (tracks=[title]) by hand. Adding to an album already there merges the track lists."""
    artist, album = (artist or "").strip(), (album or "").strip()
    tracks = [t.strip() for t in tracks if isinstance(t, str) and t.strip()]
    if not artist or not (tracks or album):
        raise ValueError("need an artist and an album or a song")
    st = load(path)
    ent = next((m for m in st["manual"] if _key(m["artist"], m.get("album")) == _key(artist, album)), None)
    if not ent:
        ent = {"id": "m-" + uuid.uuid4().hex[:8], "artist": artist, "album": album, "year": str(year or "")[:4], "rg": rg or "",
               "added": datetime.date.today().isoformat(), "tracks": []}
        st["manual"].append(ent)
    seen = {su.title_key(t) for t in ent["tracks"]}
    for t in tracks:
        if su.title_key(t) not in seen:
            ent["tracks"].append(t)
            seen.add(su.title_key(t))
    ent["year"] = ent["year"] or str(year or "")[:4]
    ent["rg"] = ent["rg"] or rg or ""
    save(st, path)
    return ent


def remove(entry_id, title=None, path=None):
    """Take a hand-added entry off (all of it, or just one song of it). Songs that come from a playlist are not touched: they leave by being bought."""
    st = load(path)
    out, hit = [], False
    for m in st["manual"]:
        if m["id"] != entry_id:
            out.append(m)
            continue
        hit = True
        if title:
            m = {**m, "tracks": [t for t in m["tracks"] if su.title_key(t) != su.title_key(title)]}
            if m["tracks"]:
                out.append(m)
    if hit:
        st["manual"] = out
        save(st, path)
    return hit


def remember_placements(placed, current, path=None):
    """placed: {playlist: [rows]} for the playlists whose CSV is present now (replaces their stored lists); other playlists' stored lists stay."""
    st = load(path)
    new = {**{k: v for k, v in st["playlists"].items() if k not in current}, **{k: sorted(v, key=lambda r: r["pos"]) for k, v in placed.items() if v}}
    if new != st["playlists"]:
        st["playlists"] = new
        save(st, path)
