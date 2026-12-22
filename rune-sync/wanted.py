"""Songs on your Spotify playlist exports that are not in the library: a buying list. Read-only; stdlib only.

Source: data/spotify/*.csv (the playlist exports) matched against the library the way the page's playlist view does (automatic match plus
the hand-picked ones in data/manual-matches.json). A song on several playlists is listed once. Grouped by artist, then album, and ranked so the
albums to buy first come first:
  * more missing songs on an album  -> a whole album worth buying
  * more playlists asking for them  -> songs you keep coming back to
A song whose only copy in the library is a SOURCE=youtube file (written by ytimport.py) is not owned: it stays on the list, marked
status "youtube" ("have a YouTube version, still worth buying") and counts toward the ranking like any missing song.
Each album also says what you already own, so a missing song on an album you have 9/10 of is easy to tell from a new artist.

The wishlist (#110) is this report plus a stored part (wishlist.py, data/wishlist.json): songs and albums added by hand from the search page, and
each playlist's wanted songs with their position. Every song says which playlists it is on and where ("placement": {playlist: position}); a hand-added
song that is also on a playlist is one row carrying both. Stored items are judged against the library with ownership.Library each time (a real copy
drops them off, a YouTube copy keeps them with status "youtube"). `rune check wanted` is the same data in text.
"""
from collections import Counter, defaultdict
from pathlib import Path

import ownership
import scanutil as su
import spotify
import wishlist

NEEDS_CTX = False
DATA = Path(__file__).resolve().parent / "data" / "spotify"


def report(index, canon=None, tracker=None, data_dir=None, store=None, remember=False):
    """store: path of the wishlist file (default: next to the playlist folder, like manual-matches.json); remember: write the placements back to it
    (the page does, the command line only reads)."""
    tr = tracker or spotify.Tracker(data_dir or DATA, index)
    store = store or Path(tr.dir).parent / "wishlist.json"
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
        for pos, row in enumerate(st["rows"], 1):
            uri = row["uri"]
            if uri in want:
                want[uri]["playlists"].add(plname)         # already asked for by another playlist
                want[uri]["placement"].setdefault(plname, pos)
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
                         "playlists": {plname}, "placement": {plname: pos}, "manual": [], "status": "youtube" if yt else "missing", "rel": yt}
    placed = {n: [{"pos": p, "uri": w["uri"], "title": w["title"], "artist": w["artist"], "album": w["album"], "year": w["year"], "dur": w["dur"]}
                  for w in want.values() for q, p in w["placement"].items() if q == n] for n in tr.status}     # what to remember per playlist

    # the stored part: playlists whose CSV is gone (their remembered songs) and the hand-added entries
    st_file = wishlist.load(store)
    lib, by_name = [], {}
    for w in want.values():
        by_name[(ownership._akey(w["artist"]), su.title_key(w["title"]))] = w

    def stored(artist, title, album, year, dur, extra):
        """One stored song: skipped when the library owns it, merged into the row a playlist already asks for, else a row of its own."""
        if not lib:
            lib.append(ownership.Library(index, canon))
        copy = (album and lib[0].album(artist, album).get(su.title_key(title))) or lib[0].song(artist, title) or {}
        if copy.get("real"):
            return
        k = (ownership._akey(artist), su.title_key(title))
        w = by_name.get(k)
        if not w:
            w = by_name[k] = want["x:%s|%s" % k] = {"uri": "", "title": title, "artist": artist, "album": album or "", "year": year, "dur": dur, "playlists": set(),
                                                     "placement": {}, "manual": [], "status": "youtube" if copy.get("youtube") else "missing", "rel": copy.get("youtube") or None}
        for n, p in extra.get("placement", {}).items():
            w["playlists"].add(n)
            w["placement"].setdefault(n, p)
        if extra.get("manual") and extra["manual"] not in w["manual"]:
            w["manual"].append(extra["manual"])
        w["year"] = w["year"] or year

    for n, rows in st_file["playlists"].items():
        if n in tr.status:
            continue
        for r in rows:
            stored(r.get("artist", ""), r.get("title", ""), r.get("album", ""), r.get("year", ""), r.get("dur", 0), {"placement": {n: r.get("pos", 0)}})
    for m in st_file["manual"]:
        for t in m.get("tracks") or []:
            stored(m["artist"], t, m.get("album", ""), m.get("year", ""), 0, {"manual": m["id"]})
    if remember:
        wishlist.remember_placements(placed, set(tr.status), store)
    albums = defaultdict(lambda: {"songs": [], "playlists": set(), "names": Counter(), "year": ""})
    for k, w in want.items():
        key = (su.primary_artist(w["artist"]), su.album_key(w["album"]))
        a = albums[key]
        a.update(artist=w["artist"])
        a["songs"].append((k, w))
        a["playlists"] |= w["playlists"]
        if w["album"]:
            a["names"][w["album"]] += 1
        a["year"] = a["year"] or w["year"]
    out = []
    for (akey, alkey), a in albums.items():
        songs = [{"id": "t:" + (w["uri"] or k), "uri": w["uri"], "title": w["title"], "status": w["status"], "rel": w["rel"], "dur": w["dur"],
                  "playlists": sorted(w["playlists"], key=str.lower), "placement": w["placement"], "manual": w["manual"]} for k, w in sorted(a["songs"], key=lambda kw: kw[1]["title"].lower())]
        out.append({"id": f"al:{akey}|{alkey}", "artist": a["artist"], "album": a["names"].most_common(1)[0][0] if a["names"] else "", "year": a["year"],
                    "tracks": [s["title"] for s in songs], "songs": songs, "manual": sorted({i for s in songs for i in s["manual"]}), "youtube": sum(s["status"] == "youtube" for s in songs),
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
                      + (f" · on {len(a['playlists'])} playlist(s): " + ", ".join(a["playlists"][:3]) + (" …" if len(a["playlists"]) > 3 else "") if a["playlists"] else "")
                      + (" · added by hand" if a["manual"] else ""),
              "suggest": _own(a)} for a in out]
    rep = su.counted(items, sum(1 for _ in su.tracks(index, canon)), artists=artists, missing_songs=len(want), playlists=len(tr.status),
                     youtube_songs=sum(w["status"] == "youtube" for w in want.values()))
    rep["counts"] = {"items": len(items), "artists": len(artists)}
    per = Counter(n for w in want.values() for n in w["playlists"])
    rep["playlist_list"] = [{"name": n, "songs": per[n]} for n in sorted(set(per) | set(tr.status), key=str.lower)]          # the playlists the wishlist can be filtered by; one with nothing missing stays, with 0 (#125)
    rep["manual_songs"] = sum(bool(w["manual"]) for w in want.values())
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
    out = [f"{rep['missing_songs']} songs from {rep['playlists']} Spotify playlists" + (f" and your hand-added list ({rep['manual_songs']} songs)" if rep.get("manual_songs") else "") + " are not in the library" + (f" ({rep['youtube_songs']} of them only as a YouTube copy)" if rep.get("youtube_songs") else "") + f": {rep['counts']['items']} albums by {rep['counts']['artists']} artists (best to buy first)"]
    for g in (rep["artists"] if not limit else rep["artists"][:limit]):
        out.append(f"\n{g['artist']}  ({g['missing']} missing)")
        for a in g["albums"]:
            out.append(f"    {a['album']}" + (f" ({a['year']})" if a["year"] else "") + f": {', '.join(t['title'] + (' [YouTube]' if t['status'] == 'youtube' else '') for t in a['songs'])}\n        " + (f"on {len(a['playlists'])} playlist(s): {', '.join(a['playlists'][:4])}" if a["playlists"] else "added by hand") + f" · {_own(a)}")
    if limit and len(rep["artists"]) > limit:
        out.append(f"\n... {len(rep['artists']) - limit} more artists (--all)")
    return "\n".join(out)
