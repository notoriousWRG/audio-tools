"""Play the library on a Sonos speaker over the LAN (no cloud). Same interface as library.Player (mpv), so the page's
transport bar and queue panel work unchanged: play / enqueue / remove / move / set_shuffle / action / status, plus the
`queue`, `seq`, `qver` and `shuffle` fields.

How it works: the speaker pulls each track over HTTP from castserve.CastServer (bound to this machine's LAN address,
audio only, Range supported), and we control it through SoCo (UPnP on port 1400). Our `queue` list (library-relative
ids) is kept in lockstep with the speaker's own queue, so index i here is item i+1 there. Shuffle is done here, not with
Sonos's play mode, so the page shows the real order; the speaker is kept on NORMAL.

soco is imported lazily: rune-sync starts without it and only the speaker features say "install soco".
"""
import random, sys, threading
from pathlib import Path
from urllib.parse import unquote, urlparse

import castserve

# rune-sync runs on the system python3, which has no pip: `uv pip install --target ~/.cache/rune-sync/pylib soco`
PYLIB = Path.home() / ".cache" / "rune-sync" / "pylib"

PLAYING = ("PLAYING", "TRANSITIONING")


def hms(sec):
    sec = max(0, int(sec or 0))
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def secs(s):
    """'H:MM:SS' (what Sonos reports) -> seconds; anything unparsable (NOT_IMPLEMENTED, '') -> 0."""
    try:
        h, m, x = (s or "").split(":")
        return int(h) * 3600 + int(m) * 60 + int(float(x))
    except (ValueError, AttributeError):
        return 0


def import_soco():
    try:
        import soco
    except ImportError:
        if PYLIB.is_dir() and str(PYLIB) not in sys.path:
            sys.path.append(str(PYLIB))
        try:
            import soco
        except ImportError:
            raise RuntimeError(f"speaker support needs the soco package: uv pip install --target {PYLIB} soco")
    return soco


class SonosPlayer:
    def __init__(self, src, ip, art=None, meta=None, max_volume=70, zone=None, cast=None, cast_state=None):
        """src: music root. ip: the speaker. art: callable(rel_dir) -> Path|None. meta: callable(rel) -> dict with
        title/artist/album/dur/n. max_volume: the page's volume slider never sets the speaker above this (the page's
        slider goes to 130 for mpv). cast_state: json file holding the URL token and port, so a restart keeps the URLs the
        speaker has queued working. zone / cast: injected by tests."""
        self.src = Path(src)
        self.ip = ip
        self.art = art
        self.meta = meta
        self.max_volume = max_volume
        self.cast_state = cast_state
        self._foreign = None     # queue size we declined to adopt (someone else's queue), so we don't re-read it every poll
        self._z = zone
        self._cast = cast
        self.lock = threading.RLock()
        self.queue = []
        self.seq = []            # parallel to queue: original order, so shuffle can be switched off again
        self.nseq = 0
        self.shuffle = False
        self.qver = 0

    # -- plumbing
    @property
    def z(self):
        if self._z is None:
            self._z = import_soco().SoCo(self.ip)
        return self._z

    @property
    def cast(self):
        if self._cast is None:
            token, port = castserve.identity(self.cast_state) if self.cast_state else (None, 0)
            self._cast = castserve.CastServer(self.src, castserve.lan_ip_for(self.ip), port, art=self.art, token=token).start()
        return self._cast

    def _item(self, rel):
        from soco.data_structures import DidlMusicTrack, DidlResource
        p = self.cast.resolve_audio(rel)
        if not p:
            raise ValueError(f"bad track: {rel}")
        m = (self.meta(rel) if self.meta else None) or {}
        res = DidlResource(self.cast.url(rel), f"http-get:*:{castserve.AUDIO_TYPES[p.suffix.lower()]}:*",
                           duration=hms(m["dur"]) if m.get("dur") else None)
        kw = {}
        if m.get("artist"):
            kw["creator"] = m["artist"]
        if m.get("album"):
            kw["album"] = m["album"]
        d = str(Path(rel).parent)
        if self.art and self.art(d):
            kw["album_art_uri"] = self.cast.art_url(d)
        return DidlMusicTrack(m.get("title") or p.stem, "-1", "-1", resources=[res], **kw)

    def _normal_mode(self):
        """Make sure the speaker is on its own queue in normal (non-shuffled, non-repeating) order."""
        if self.z.play_mode != "NORMAL":
            self.z.play_mode = "NORMAL"

    def _cur(self):
        """Index of the playing track in our queue, or None (nothing of ours is loaded)."""
        ti = self.z.get_current_track_info()
        if not self.queue or not ti.get("uri", "").startswith(self.cast.url("")):
            return None
        try:
            i = int(ti["playlist_position"]) - 1
        except (KeyError, ValueError):
            return None
        return i if 0 <= i < len(self.queue) else None

    def probe(self):
        """Raise if the speaker cannot be reached; returns its room name."""
        return self.z.player_name

    # -- taking over a queue the speaker already has (after a restart, or when it changed behind our back)
    def _rel_of(self, uri):
        """Library id from one of our cast URLs (/m/<token>/<path>), whatever the token/host/port: None if it is not ours."""
        parts = urlparse(uri or "").path.split("/", 3)
        if len(parts) < 4 or parts[1] != "m":
            return None
        rel = unquote(parts[3])
        return rel if self.cast.resolve_audio(rel) else None

    def _speaker_queue(self):
        out, n = [], self.z.queue_size
        while len(out) < n:
            page = self.z.get_queue(start=len(out), max_items=200)
            if not page:
                break
            out += list(page)
        return out

    def adopt(self):
        """Read the speaker's queue and make it ours, if every item in it is one of our tracks (otherwise it is someone
        else's, Spotify say, and we leave it alone and show idle). URLs from an older run of rune-sync (different
        token/port/address) no longer point at us, so those are laid again, keeping the track and place playing.
        True when the queue was adopted."""
        with self.lock:
            items = self._speaker_queue()
            uris = [(i.resources[0].uri if i.resources else "") for i in items]
            rels = [self._rel_of(u) for u in uris]
            if None in rels:
                self._foreign = len(items)
                if self.queue:
                    self.queue, self.seq, self.nseq = [], [], 0
                    self.qver += 1
                return False
            self._foreign = None
            if any(not u.startswith(self.cast.url("")) for u in uris):
                self._relay(items, rels)
            self.queue = list(rels)
            self.seq = [float(i) for i in range(len(rels))]
            self.nseq = float(len(rels))
            self.qver += 1
            return True

    def _relay(self, items, rels):
        z = self.z
        st = z.get_current_transport_info()["current_transport_state"]
        ti = z.get_current_track_info()
        try:
            idx = int(ti["playlist_position"]) - 1
        except (KeyError, ValueError):
            idx = -1
        at = secs(ti.get("position"))
        self._normal_mode()
        z.clear_queue()
        z.add_multiple_to_queue([self._item(r) for r in rels])
        if 0 <= idx < len(rels):
            z.play_from_queue(idx)
            if at > 2:
                z.seek(hms(at))
            if st not in PLAYING:
                z.pause()

    # -- queue
    def play(self, rels, start=0):
        items = [self._item(r) for r in rels]              # validates every id before the speaker is touched
        if not items:
            return
        with self.lock:
            order = list(range(len(rels)))
            if self.shuffle:                               # the picked track plays first, the rest in random order
                rest = [i for i in order if i != start]
                random.shuffle(rest)
                order, start = [start] + rest, 0
            self._normal_mode()
            self.z.clear_queue()
            self.z.add_multiple_to_queue([items[i] for i in order])
            self.z.play_from_queue(start)
            self.queue = [rels[i] for i in order]
            self.seq = [float(i) for i in order]
            self.nseq = float(len(rels))
            self.qver += 1

    def enqueue(self, rels, nxt=False):
        """Add to the end of the queue, or (nxt) right after the track that is playing."""
        items = [self._item(r) for r in rels]
        with self.lock:
            pos = self._cur()
            if pos is None:
                return self.play(rels)
            at = pos + 1 if nxt else len(self.queue)
            for k, it in enumerate(items):
                self.z.add_to_queue(it, position=at + k + 1)          # 1-based: insert so it ends up at index at+k
            self.queue[at:at] = list(rels)
            base = self.seq[pos] if nxt else self.nseq
            if not nxt:
                self.nseq += len(rels)
            self.seq[at:at] = [base + 0.001 * (k + 1) if nxt else base + k for k in range(len(rels))]
            self.qver += 1

    def remove(self, i):
        with self.lock:
            if not 0 <= i < len(self.queue):
                raise ValueError("no such queue entry")
            self.z.remove_from_queue(i)                    # 0-based; removing the playing entry makes the speaker move on
            del self.queue[i], self.seq[i]
            self.qver += 1

    def _reorder(self, i, j):
        """Speaker side of "entry i ends up at index j" (UPnP: InsertBefore is 1-based, in the old numbering)."""
        self.z.avTransport.ReorderTracksInQueue([("InstanceID", 0), ("UpdateID", 0), ("StartingIndex", i + 1),
                                                 ("NumberOfTracks", 1), ("InsertBefore", j + 1 if j < i else j + 2)])

    def move(self, i, j):
        """Move entry i so it ends up at index j."""
        with self.lock:
            n = len(self.queue)
            if not (0 <= i < n and 0 <= j < n):
                raise ValueError("no such queue entry")
            if i == j:
                return
            self._reorder(i, j)
            self.queue.insert(j, self.queue.pop(i)); self.seq.insert(j, self.seq.pop(i))
            self.qver += 1

    def set_shuffle(self, on):
        """On: mix the whole queue, the playing track moves to the top and keeps playing.
        Off: put the whole queue back in its original order (the playing track keeps playing, wherever that lands)."""
        with self.lock:
            self.shuffle = bool(on)
            pos = self._cur()
            if len(self.queue) > 1 and pos is not None:
                rest = [k for k in range(len(self.queue)) if k != pos]
                if self.shuffle:
                    random.shuffle(rest)
                    self._rebuild(pos, rest, 0)
                else:
                    order = sorted(range(len(self.queue)), key=lambda k: self.seq[k])
                    self._rebuild(pos, [k for k in order if k != pos], order.index(pos))
            self.qver += 1

    def _rebuild(self, pos, rest, at):
        """Re-lay the speaker's queue: `rest` (old indexes, without the playing one) in that order, the playing entry
        ending up at index `at`. The playing entry is never removed, so playback carries on."""
        q, sq, n = list(self.queue), list(self.seq), len(self.queue)
        if n - pos - 1:                                    # after it first, so the earlier numbering stays valid ...
            self.z.remove_range_from_queue(pos + 1, n - pos - 1)
        if pos:                                            # ... then before it; only the playing entry is left
            self.z.remove_range_from_queue(0, pos)
        self.z.add_multiple_to_queue([self._item(q[k]) for k in rest])
        if at:
            self._reorder(0, at)
        order = rest[:at] + [pos] + rest[at:]
        self.queue, self.seq = [q[k] for k in order], [sq[k] for k in order]

    # -- transport
    def action(self, a, v=None):
        z = self.z
        if a == "toggle":
            if z.get_current_transport_info()["current_transport_state"] in PLAYING:
                z.pause()
            else:
                z.play()
        elif a == "next":
            self._tolerant(z.next)
        elif a == "prev":
            if secs(z.get_current_track_info().get("position")) > 3:
                z.seek("0:00:00")
            else:
                self._tolerant(z.previous, then=lambda: z.seek("0:00:00"))
        elif a == "seek":
            z.seek(hms(float(v)))
        elif a == "volume":
            z.volume = int(max(0, min(self.max_volume, float(v))))
        elif a == "remove":
            self.remove(int(v))
        elif a == "move":
            self.move(int(v[0]), int(v[1]))
        elif a == "shuffle":
            self.set_shuffle(bool(v))
        elif a == "jump":
            with self.lock:
                if not 0 <= int(v) < len(self.queue):
                    raise ValueError("no such queue entry")
                z.play_from_queue(int(v))
        elif a == "clear":
            with self.lock:
                z.stop()
                z.clear_queue()
                self.queue, self.seq = [], []
                self.qver += 1

    @staticmethod
    def _tolerant(fn, then=None):
        """next/previous at either end of the queue is a UPnP error on Sonos; mpv just stays put, so do the same."""
        try:
            fn()
        except Exception as e:
            if type(e).__name__ != "SoCoUPnPException":
                raise
            if then:
                then()

    def status(self):
        with self.lock:
            z = self.z
            n = z.queue_size                               # the speaker's queue changed behind our back (or we just started)
            if n != len(self.queue) and n != self._foreign:
                self.adopt()
            st = z.get_current_transport_info()["current_transport_state"]
            ti = z.get_current_track_info()
            pos = self._cur()
            vol = z.volume
            return {"idle": pos is None, "pos": -1 if pos is None else pos,
                    "time": secs(ti.get("position")) if pos is not None else 0,
                    "dur": secs(ti.get("duration")) if pos is not None else 0,
                    "pause": st not in PLAYING, "vol": vol,
                    "qver": self.qver, "qlen": len(self.queue), "shuffle": self.shuffle}

    def stop(self):
        """App is quitting: the audio server goes away with us, so pause the speaker rather than let it fail on the next track."""
        try:
            if self._z is not None and self._cast is not None and self._cur() is not None:
                self._z.pause()
        except Exception:
            pass
        if self._cast is not None:
            self._cast.stop()
            self._cast = None
