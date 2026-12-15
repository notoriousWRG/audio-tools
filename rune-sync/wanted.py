"""Songs on your Spotify playlist exports that are not in the library: a buying list. Read-only; stdlib only.

Source: data/spotify/*.csv (the playlist exports) matched against the library the way the page's playlist view does (automatic match plus
the hand-picked ones in data/manual-matches.json). A song on several playlists is listed once. Grouped by artist, then album, and ranked so the
albums to buy first come first:
  * more missing songs on an album  -> a whole album worth buying
  * more playlists asking for them  -> songs you keep coming back to
Each album also says what you already own, so a missing song on an album you have 9/10 of is easy to tell from a new artist.
"""
from collections import Counter, defaultdict
from pathlib import Path

import scanutil as su
import spotify

NEEDS_CTX = False
DATA = Path(__file__).resolve().parent / "data" / "spotify"


def report(index, canon=None, tracker=None, data_dir=None):
    tr = tracker or spotify.Tracker(data_dir or DATA, index)
    if not tracker:
        tr.refresh()
    meta = {}                                          # uri -> (album artist, year) from the exports themselves
    for name, p in tr.names().items():
        try:
            for row in spotify.read_csv(p):
                meta[row["Track URI"]] = ((row.get("Album Artist Name(s)") or row.get("Artist Name(s)") or "").split(";")[0].strip(),
                                          (row.get("Album Release Date") or "")[:4])
        except (OSError, KeyError):
            continue
    have_album, have_artist = Counter(), Counter()
    for rel, info in su.tracks(index, canon):
        tg = info.get("tags") or {}
        a = su.primary_artist(tg.get("albumartist") or tg.get("artist") or "")
        have_artist[a] += 1
        if tg.get("album"):
            have_album[(a, su.album_key(tg["album"]))] += 1
    want = {}
    for plname, st in tr.status.items():
        for row in st["rows"]:
            if tr.eff(row):
                continue                                   # in the library
            if row["uri"] in want:
                want[row["uri"]]["playlists"].add(plname)  # already asked for by another playlist
                continue
            aa, year = meta.get(row["uri"], (row["artist"].split(", ")[0], ""))
            want[row["uri"]] = {"title": row["title"], "artist": aa or row["artist"], "album": row["album"], "year": year, "dur": row["dur"], "playlists": {plname}}
    albums = defaultdict(lambda: {"tracks": [], "playlists": set(), "names": Counter(), "year": ""})
    for w in want.values():
        key = (su.primary_artist(w["artist"]), su.album_key(w["album"]))
        a = albums[key]
        a.update(artist=w["artist"])
        a["tracks"].append(w["title"])
        a["playlists"] |= w["playlists"]
        a["names"][w["album"]] += 1
        a["year"] = a["year"] or w["year"]
    out = []
    for (akey, alkey), a in albums.items():
        out.append({"artist": a["artist"], "album": a["names"].most_common(1)[0][0], "year": a["year"], "tracks": sorted(a["tracks"], key=str.lower),
                    "playlists": sorted(a["playlists"], key=str.lower), "owned_album": have_album[(akey, alkey)], "owned_artist": have_artist[akey]})
    out.sort(key=lambda a: (-len(a["tracks"]), -len(a["playlists"]), a["artist"].lower(), a["album"].lower()))
    by_artist = defaultdict(list)
    for a in out:
        by_artist[a["artist"]].append(a)
    artists = sorted(({"artist": k, "missing": sum(len(x["tracks"]) for x in v), "albums": v} for k, v in by_artist.items()),
                     key=lambda g: (su.is_va(g["artist"]), -g["missing"], -len(g["albums"]), g["artist"].lower()))      # compilations/soundtracks last
    items = [{"kind": "album", "where": f"{a['artist']} — {a['album']}" + (f" ({a['year']})" if a["year"] else ""),
              "what": f"{len(a['tracks'])} missing: " + ", ".join(a["tracks"][:6]) + (" …" if len(a["tracks"]) > 6 else "") + f" · on {len(a['playlists'])} playlist(s): " + ", ".join(a["playlists"][:3]) + (" …" if len(a["playlists"]) > 3 else ""),
              "suggest": _own(a)} for a in out]
    rep = su.counted(items, sum(1 for _ in su.tracks(index, canon)), artists=artists, missing_songs=len(want), playlists=len(tr.status))
    rep["counts"] = {"items": len(items), "artists": len(artists)}
    return rep


def _own(a):
    if su.is_va(a["artist"]):
        return "compilation / soundtrack: pick the songs you want, not the album" if not a["owned_album"] else f"you own {a['owned_album']} other song(s) from this one"
    if a["owned_album"]:
        return f"you own {a['owned_album']} other song(s) from this album: finish it"
    if a["owned_artist"]:
        return f"not on the library, but you own {a['owned_artist']} song(s) by this artist"
    return "artist not in the library yet"


def format_text(rep, limit=25):
    out = [f"{rep['missing_songs']} songs from {rep['playlists']} Spotify playlists are not in the library: {rep['counts']['items']} albums by {rep['counts']['artists']} artists (best to buy first)"]
    for g in (rep["artists"] if not limit else rep["artists"][:limit]):
        out.append(f"\n{g['artist']}  ({g['missing']} missing)")
        for a in g["albums"]:
            out.append(f"    {a['album']}" + (f" ({a['year']})" if a["year"] else "") + f": {', '.join(a['tracks'])}\n        on {len(a['playlists'])} playlist(s): {', '.join(a['playlists'][:4])} · {_own(a)}")
    if limit and len(rep["artists"]) > limit:
        out.append(f"\n... {len(rep['artists']) - limit} more artists (--all)")
    return "\n".join(out)
