"""Songs on your Spotify playlist exports that are not in the library: a buying list. Read-only; stdlib only.

Source: data/spotify/*.csv (the playlist exports) matched against the library the way the page's playlist view does (automatic match plus
the hand-picked ones in data/manual-matches.json). A song on several playlists is listed once. Grouped by artist, then album, and ranked so the
albums to buy first come first:
  * more missing songs on an album  -> a whole album worth buying
  * more playlists asking for them  -> songs you keep coming back to
A song whose only copy in the library is a SOURCE=youtube file (written by ytimport.py) is not owned: it stays on the list, marked
status "youtube" ("have a YouTube version, still worth buying") and counts toward the ranking like any missing song.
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
    meta, csvrow = {}, {}                              # uri -> (album artist, year) / the export row itself
    for name, p in tr.names().items():
        try:
            for row in spotify.read_csv(p):
                csvrow[row["Track URI"]] = row
                meta[row["Track URI"]] = ((row.get("Album Artist Name(s)") or row.get("Artist Name(s)") or "").split(";")[0].strip(),
                                          (row.get("Album Release Date") or "")[:4])
        except (OSError, KeyError):
            continue
    have_album, have_artist = Counter(), Counter()
    for rel, info in su.tracks(index, canon):
        if su.is_youtube(info):
            continue                                       # a YouTube copy is not owning the song (#106)
        tg = info.get("tags") or {}
        a = su.primary_artist(tg.get("albumartist") or tg.get("artist") or "")
        have_artist[a] += 1
        if tg.get("album"):
            have_album[(a, su.album_key(tg["album"]))] += 1
    alt = []                                               # lazy: a matcher over the non-YouTube files, for songs whose best match is a YouTube copy

    def real_copy(uri):
        if not alt:
            alt.append(spotify.Matcher([r for r, i in index.items() if not su.is_youtube(i)], lambda r: index[r].get("dur") or 0))
        return alt[0].find(csvrow[uri])[0] if uri in csvrow else None

    want = {}
    for plname, st in tr.status.items():
        for row in st["rows"]:
            uri = row["uri"]
            if uri in want:
                want[uri]["playlists"].add(plname)         # already asked for by another playlist
                continue
            rel = tr.eff(row)
            yt = None
            if rel:
                if not su.is_youtube(index.get(rel) or {}):
                    continue                               # in the library
                if rel == row["rel"] and real_copy(uri):
                    continue                               # a YouTube file matched best, but a real copy exists too
                yt = rel
            aa, year = meta.get(uri, (row["artist"].split(", ")[0], ""))
            want[uri] = {"uri": uri, "title": row["title"], "artist": aa or row["artist"], "album": row["album"], "year": year, "dur": row["dur"],
                         "playlists": {plname}, "status": "youtube" if yt else "missing", "rel": yt}
    albums = defaultdict(lambda: {"songs": [], "playlists": set(), "names": Counter(), "year": ""})
    for w in want.values():
        key = (su.primary_artist(w["artist"]), su.album_key(w["album"]))
        a = albums[key]
        a.update(artist=w["artist"])
        a["songs"].append(w)
        a["playlists"] |= w["playlists"]
        a["names"][w["album"]] += 1
        a["year"] = a["year"] or w["year"]
    out = []
    for (akey, alkey), a in albums.items():
        songs = [{"id": "t:" + w["uri"], "uri": w["uri"], "title": w["title"], "status": w["status"], "rel": w["rel"], "dur": w["dur"],
                  "playlists": sorted(w["playlists"], key=str.lower)} for w in sorted(a["songs"], key=lambda w: w["title"].lower())]
        out.append({"id": f"al:{akey}|{alkey}", "artist": a["artist"], "album": a["names"].most_common(1)[0][0], "year": a["year"],
                    "tracks": [s["title"] for s in songs], "songs": songs, "youtube": sum(s["status"] == "youtube" for s in songs),
                    "playlists": sorted(a["playlists"], key=str.lower), "owned_album": have_album[(akey, alkey)], "owned_artist": have_artist[akey]})
    # ranking: a YouTube copy never counts as owning the song, so it stays in the song count
    out.sort(key=lambda a: (-len(a["tracks"]), -len(a["playlists"]), a["artist"].lower(), a["album"].lower()))
    by_artist = defaultdict(list)
    for a in out:
        by_artist[a["artist"]].append(a)
    artists = sorted(({"id": "ar:" + su.primary_artist(k), "artist": k, "missing": sum(len(x["tracks"]) for x in v), "youtube": sum(x["youtube"] for x in v),
                       "va": su.is_va(k), "owned_artist": v[0]["owned_artist"], "albums": v} for k, v in by_artist.items()),
                     key=lambda g: (su.is_va(g["artist"]), -g["missing"], -len(g["albums"]), g["artist"].lower()))      # compilations/soundtracks last
    items = [{"kind": "album", "where": f"{a['artist']} — {a['album']}" + (f" ({a['year']})" if a["year"] else ""),
              "what": f"{len(a['tracks'])} missing: " + ", ".join(a["tracks"][:6]) + (" …" if len(a["tracks"]) > 6 else "") + (f" ({a['youtube']} with a YouTube copy)" if a["youtube"] else "")
                      + f" · on {len(a['playlists'])} playlist(s): " + ", ".join(a["playlists"][:3]) + (" …" if len(a["playlists"]) > 3 else ""),
              "suggest": _own(a)} for a in out]
    rep = su.counted(items, sum(1 for _ in su.tracks(index, canon)), artists=artists, missing_songs=len(want), playlists=len(tr.status),
                     youtube_songs=sum(w["status"] == "youtube" for w in want.values()))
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
    out = [f"{rep['missing_songs']} songs from {rep['playlists']} Spotify playlists are not in the library" + (f" ({rep['youtube_songs']} of them only as a YouTube copy)" if rep.get("youtube_songs") else "") + f": {rep['counts']['items']} albums by {rep['counts']['artists']} artists (best to buy first)"]
    for g in (rep["artists"] if not limit else rep["artists"][:limit]):
        out.append(f"\n{g['artist']}  ({g['missing']} missing)")
        for a in g["albums"]:
            out.append(f"    {a['album']}" + (f" ({a['year']})" if a["year"] else "") + f": {', '.join(t['title'] + (' [YouTube]' if t['status'] == 'youtube' else '') for t in a['songs'])}\n        on {len(a['playlists'])} playlist(s): {', '.join(a['playlists'][:4])} · {_own(a)}")
    if limit and len(rep["artists"]) > limit:
        out.append(f"\n... {len(rep['artists']) - limit} more artists (--all)")
    return "\n".join(out)
