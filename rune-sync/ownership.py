"""What the library already holds of a MusicBrainz discography or release (#108), so the search page can mark each entry. Read-only; stdlib only.

Matching is the library's own: scanutil's title_key / album_key / primary_artist (editions, feat. tails, punctuation, accents ignored) over the
library index, twins collapsed through `canon`, exactly as wanted.py does. A file tagged SOURCE=youtube (ytimport.py) is NEVER owning a song:
  owned    every track is in the library as a real copy
  partial  some tracks are (a YouTube copy does not count toward this)
  youtube  nothing real, but at least one track is there as a YouTube copy
  none     nothing
No network and no file access: pass the same `index` (and `canon`) the rest of the tool uses; build a `Library` once and reuse it per page view.
"""
import re

import scanutil as su

STATUSES = ("owned", "partial", "youtube", "none")


def _akey(name):
    """Artist match key: scanutil's primary-artist fold, minus a leading 'the' ('The Beatles' == 'Beatles')."""
    return re.sub(r"^the ", "", su.primary_artist(name))


class Library:
    """The index, regrouped for ownership questions: by (album artist, album) and by (artist, song). Cheap to build (one pass)."""

    def __init__(self, index, canon=None):
        self.by_album, self.by_song = {}, {}
        for rel, info in su.tracks(index, canon):
            tg = info.get("tags") or {}
            tk = su.title_key(tg.get("title") or "")
            if not tk:
                continue
            yt = su.is_youtube(info)
            if tg.get("album"):
                for a in {_akey(tg.get("albumartist") or tg.get("artist") or ""), _akey(tg.get("artist") or "")}:
                    self._add(self.by_album, (a, su.album_key(tg["album"])), tk, rel, yt)
            for a in {_akey(tg.get("artist") or ""), _akey(tg.get("albumartist") or "")}:
                self._add(self.by_song, (a, tk), None, rel, yt)

    @staticmethod
    def _add(table, key, tk, rel, yt):
        slot = table.setdefault(key, {})
        copy = slot.setdefault(tk, {"real": "", "youtube": ""})        # first real / first YouTube path for this song
        copy["youtube" if yt else "real"] = copy["youtube" if yt else "real"] or rel

    def album(self, artist, album):
        """{title_key: {"real": path|"", "youtube": path|""}} for the library's copy of this album, {} if none."""
        return self.by_album.get((_akey(artist), su.album_key(album)), {})

    def song(self, artist, title):
        return self.by_song.get((_akey(artist), su.title_key(title)), {}).get(None)


def _status(owned, youtube, total):
    if total and owned >= total:
        return "owned"
    if owned:
        return "partial"
    return "youtube" if youtube else "none"


def mark_release(release, lib):
    """lookup_release()/default_release() dict -> a copy with per-track and overall ownership.

    Each track gains `status` (owned|youtube|none), `rel` (library path of the copy, real one preferred, "" if none) and `elsewhere`
    (True when the song is in the library but on another album, e.g. a compilation: it still counts, a song is owned wherever it lives).
    The release gains `ownership`: {status: owned|partial|youtube|none, owned, youtube, total}.
    """
    in_album = lib.album(release.get("artist", ""), release.get("title", ""))
    out, n_own, n_yt = [], 0, 0
    for t in release.get("tracks", []):
        title = t.get("title", "")
        here = in_album.get(su.title_key(title)) or {"real": "", "youtube": ""}
        songs = [c for c in (lib.song(w, title) for w in dict.fromkeys((t.get("artist"), release.get("artist"))) if w) if c]
        # best copy wins: a real one on this album, a real one anywhere (a song is owned wherever it lives), then YouTube ones
        rel, status, elsewhere = "", "none", False
        for kind, label in (("real", "owned"), ("youtube", "youtube")):
            if here[kind]:
                rel, status = here[kind], label
            else:
                other = next((c[kind] for c in songs if c[kind]), "")
                if other:
                    rel, status, elsewhere = other, label, True
            if status != "none":
                break
        n_own += status == "owned"
        n_yt += status == "youtube"
        out.append({**t, "status": status, "rel": rel, "elsewhere": elsewhere})
    total = len(out)
    return {**release, "tracks": out, "ownership": {"status": _status(n_own, n_yt, total), "owned": n_own, "youtube": n_yt, "total": total}}


def mark_discography(entries, artist, lib, totals=None):
    """discography() entries -> copies with `ownership` {status, owned, youtube, total, approx}, judged by the album folder the library holds.

    `artist` is the artist's name as the library spells it (the search result's name). `totals` = optional {rg_mbid: track count}
    (from a release's `track_total`) to tell "owned" from "partial" exactly. Without a total the entry is "owned" when the library has
    any real song from an album of that title (approx: True): open the entry (mark_release) for the exact answer. Singles and EPs the
    library only holds as songs on a bigger album show "none" here; mark_release finds them ("elsewhere").
    """
    out = []
    for e in entries:
        have = lib.album(artist, e["title"])
        n_own = sum(1 for c in have.values() if c["real"])
        n_yt = sum(1 for c in have.values() if not c["real"] and c["youtube"])
        total = (totals or {}).get(e["mbid"])
        approx = total is None
        if approx:
            status = "owned" if n_own else "youtube" if n_yt else "none"
        else:
            status = _status(n_own, n_yt, total)
        out.append({**e, "ownership": {"status": status, "owned": n_own, "youtube": n_yt, "total": total, "approx": approx}})
    return out
