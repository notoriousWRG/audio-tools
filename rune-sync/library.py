"""Library view + mpv playback for Rune desktop (milestone 1). Stdlib only.

runesync.py owns the index (rel path -> info incl. tags); this module turns it into a browsable
library, finds album art, and drives mpv over its JSON IPC socket.
"""
import hashlib, json, os, random, re, unicodedata, shutil, socket, subprocess, tempfile, threading, time
from pathlib import Path

import cleanup, genres

COVERS = ("cover", "folder", "front", "albumart", "album")
IMG = (".jpg", ".jpeg", ".png", ".webp")


def _int(s):
    m = re.match(r"\s*(\d+)", str(s or ""))
    return int(m.group(1)) if m else 0


def parse_tags(raw):
    """ffprobe tag dict (any key case) -> small normalised dict."""
    t = {str(k).lower(): v for k, v in (raw or {}).items()}
    return {
        "title": (t.get("title") or "").strip(),
        "artist": (t.get("artist") or "").strip(),
        "albumartist": (t.get("album_artist") or t.get("albumartist") or "").strip(),
        "album": (t.get("album") or "").strip(),
        "track": _int(t.get("track") or t.get("tracknumber")),
        "disc": _int(t.get("disc") or t.get("discnumber")),
        "year": _int(t.get("date") or t.get("year")),
        # several genres come out of ffprobe joined with ";" (one GENRE comment per value in the file)
        "source": (t.get("source") or "").strip().lower(),      # SOURCE=youtube marks a YouTube import (#103, #106)
        "genre": [g.strip() for g in re.split(r"[;\x00]", t.get("genre") or "") if g.strip()],
    }


def _from_path(rel):
    """Fallback names from Artist/Album/NN Title.ext."""
    parts = rel.split("/")
    stem = Path(parts[-1]).stem
    m = re.match(r"^(?:(\d+)-)?(\d+)[\s._-]+(.*)$", stem)
    track = int(m.group(2)) if m else 0
    title = m.group(3) if m else stem
    return {
        "artist": parts[0] if len(parts) > 2 else "",
        "album": parts[-2] if len(parts) > 2 else "",
        "title": title, "track": track,
    }


LOSSLESS = {"flac", "alac", "wav", "pcm_s16le", "pcm_s24le", "pcm_s32le", "ape", "wavpack", "tta"}


def bit_depth(stream):
    """ffprobe stream dict -> bits per sample (0 if unknown, e.g. lossy)."""
    b = _int(stream.get("bits_per_raw_sample")) or _int(stream.get("bits_per_sample"))
    if b:
        return b
    return {"s16": 16, "s16p": 16, "s32": 32, "s32p": 32, "flt": 32, "fltp": 32}.get(stream.get("sample_fmt") or "", 0)


def quality(info):
    """Higher is better: lossless beats lossy, then bit depth, then sample rate, then FLAC over ALAC on a tie."""
    c = info.get("codec") or ""
    return (c in LOSSLESS, info.get("bits") or 0, info.get("sr") or 0, c == "flac", info.get("br") or 0)


def _key(rel):
    return unicodedata.normalize("NFC", str(Path(rel).with_suffix(""))).lower()


def canon_map(index, tol=1.5):
    """{rel: best twin}. Twins = same path apart from the file type and the same length (so two
    different editions that happen to share a name are left alone)."""
    groups = {}
    for rel in index:
        groups.setdefault(_key(rel), []).append(rel)
    out = {}
    for members in groups.values():
        durs = [index[r].get("dur") or 0 for r in members]
        if len(members) > 1 and max(durs) - min(durs) <= tol:
            best = max(members, key=lambda r: quality(index[r]))
            out.update({r: best for r in members})
        else:
            out.update({r: r for r in members})
    return out


def library(index, canon=None):
    """Track list for the page, one entry per song (best-quality twin); grouped client-side."""
    canon = canon or {}
    alts = {}
    for r, p in canon.items():
        if r != p:
            alts.setdefault(p, []).append(r)
    out = []
    for rel, info in index.items():
        if canon.get(rel, rel) != rel:
            continue
        tg = info.get("tags") or {}
        fb = _from_path(rel)
        artist = cleanup.fix(tg.get("albumartist") or tg.get("artist") or fb["artist"] or "Unknown artist")
        out.append({
            "id": rel,
            "artist": artist,
            "album": tg.get("album") or fb["album"] or "Unknown album",
            "title": tg.get("title") or fb["title"],
            "by": tg.get("artist") or artist,
            "n": cleanup.track_no(rel) or tg.get("track") or fb["track"],
            "d": tg.get("disc") or 1,
            "y": tg.get("year") or 0,
            "t": round(info.get("dur") or 0),
            "dir": str(Path(rel).parent),
            "alts": alts.get(rel, []),
            "genres": genres.resolve(rel, info, artist),
            "q": f"{info.get('codec', '')} {(info.get('bits') or '')}{'/' if info.get('bits') else ''}{round((info.get('sr') or 0) / 1000, 1):g}k".strip(),
        })
    return out


ART_CACHE = Path.home() / ".cache" / "rune-sync" / "art"
AUDIO = {".flac", ".m4a", ".mp3", ".ogg", ".opus", ".aac", ".wma"}


def find_art(src, rel_dir):
    """Cleanup-rule cover, else folder image, else art embedded in the first track (extracted + cached)."""
    ruled = cleanup.art_file(rel_dir)
    if ruled:
        return ruled
    root = Path(src).resolve()
    d = (root / rel_dir).resolve()
    if root not in d.parents and d != root:
        return None
    try:
        entries = list(d.iterdir())
    except OSError:
        return None
    files = [f for f in entries if f.suffix.lower() in IMG and f.stem.lower() in COVERS]
    if files:
        return min(files, key=lambda f: COVERS.index(f.stem.lower()))
    tracks = sorted(f for f in entries if f.suffix.lower() in AUDIO and not f.name.startswith("."))   # "._x.m4a" are macOS resource-fork stubs, not audio
    if not tracks or not shutil.which("ffmpeg"):
        return None
    key = hashlib.sha1(str(d).encode()).hexdigest()
    out, none = ART_CACHE / (key + ".jpg"), ART_CACHE / (key + ".none")
    if none.exists():
        return None
    if out.exists() and out.stat().st_size == 0:     # old negative entry (before the dotfile fix): look again
        out.unlink()
    if not out.exists():
        ART_CACHE.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp.jpg")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(tracks[0]), "-an",
                        "-frames:v", "1", "-vf", "scale=400:-2", str(tmp)],
                       capture_output=True, timeout=30)
        if tmp.exists() and tmp.stat().st_size > 0:
            tmp.rename(out)
        else:                       # no embedded art: remember that, so we don't retry every request
            tmp.unlink(missing_ok=True)
            none.write_bytes(b"")
            return None
    return out


# ---------- mpv ----------
class Player:
    def __init__(self, src):
        self.src = Path(src)
        self.sock_path = os.path.join(tempfile.gettempdir(), f"runesync-mpv-{os.getpid()}.sock")
        self.proc = None
        self.sock = None
        self.buf = b""
        self.rid = 0
        self.lock = threading.RLock()
        self.queue = []
        self.seq = []            # parallel to queue: original order, so shuffle can be switched off again
        self.nseq = 0
        self.shuffle = False
        self.qver = 0

    # -- process / ipc
    def _start(self):
        if self.proc and self.proc.poll() is None and self.sock:
            return
        if not shutil.which("mpv"):
            raise RuntimeError("mpv is not installed")
        self._close()
        try:
            os.unlink(self.sock_path)
        except OSError:
            pass
        self.proc = subprocess.Popen(
            ["mpv", "--idle=yes", "--no-video", "--force-window=no", "--no-terminal",
             "--input-media-keys=yes", "--gapless-audio=yes", "--audio-display=no",
             f"--input-ipc-server={self.sock_path}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(self.sock_path)
                s.settimeout(3)
                self.sock, self.buf = s, b""
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("could not connect to mpv")

    def _close(self):
        if self.sock:
            try: self.sock.close()
            except OSError: pass
            self.sock = None

    def stop(self):
        with self.lock:
            self._close()
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
            try: os.unlink(self.sock_path)
            except OSError: pass

    def cmd(self, *args):
        """Run an mpv command; returns data, or None if the property/command had nothing."""
        with self.lock:
            self._start()
            self.rid += 1
            rid = self.rid
            self.sock.sendall(json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n")
            while True:
                while b"\n" not in self.buf:
                    chunk = self.sock.recv(65536)
                    if not chunk:
                        self._close()
                        raise RuntimeError("mpv went away")
                    self.buf += chunk
                line, self.buf = self.buf.split(b"\n", 1)
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if m.get("request_id") == rid:
                    return m.get("data") if m.get("error") == "success" else None

    # -- actions
    def _abs(self, rel):
        p = (self.src / rel).resolve()
        if self.src.resolve() not in p.parents or not p.is_file():
            raise ValueError(f"bad track: {rel}")
        return str(p)

    def play(self, rels, start=0):
        paths = [self._abs(r) for r in rels]
        if not paths:
            return
        with self.lock:
            order = list(range(len(rels)))
            if self.shuffle:                               # the picked track plays first, the rest in random order
                rest = [i for i in order if i != start]
                random.shuffle(rest)
                order, start = [start] + rest, 0
            self.cmd("playlist-clear")
            self.cmd("loadfile", paths[order[0]], "replace")
            for i in order[1:]:
                self.cmd("loadfile", paths[i], "append")
            self.cmd("set_property", "pause", False)
            if start:
                self.cmd("playlist-play-index", start)
            self.queue = [rels[i] for i in order]
            self.seq = [float(i) for i in order]
            self.nseq = float(len(rels))
            self.qver += 1

    def enqueue(self, rels, nxt=False):
        """Add to the end of the queue, or (nxt) right after the track that is playing."""
        paths = [self._abs(r) for r in rels]
        with self.lock:
            pos = self.cmd("get_property", "playlist-pos")
            if not self.queue or pos in (None, -1):
                return self.play(rels)
            at = pos + 1 if nxt else len(self.queue)
            for k, p in enumerate(paths):
                self.cmd("loadfile", p, "append")
                if nxt:
                    self.cmd("playlist-move", len(self.queue) + k, at + k)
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
            self.cmd("playlist-remove", i)                 # removing the playing entry makes mpv move on
            del self.queue[i], self.seq[i]
            self.qver += 1

    def move(self, i, j):
        """Move entry i so it ends up at index j."""
        with self.lock:
            n = len(self.queue)
            if not (0 <= i < n and 0 <= j < n):
                raise ValueError("no such queue entry")
            if i == j:
                return
            self.cmd("playlist-move", i, j if j < i else j + 1)     # mpv: move to *before* this index
            self.queue.insert(j, self.queue.pop(i)); self.seq.insert(j, self.seq.pop(i))
            self.qver += 1

    def set_shuffle(self, on):
        """On: mix the whole queue, the playing track moves to the top and keeps playing.
        Off: put the whole queue back in its original order (the playing track keeps playing, wherever that lands)."""
        with self.lock:
            self.shuffle = bool(on)
            pos = self.cmd("get_property", "playlist-pos")
            if len(self.queue) > 1 and pos not in (None, -1):
                rest = [k for k in range(len(self.queue)) if k != pos]
                if self.shuffle:
                    random.shuffle(rest)
                    self._rebuild(pos, rest, 0)
                else:
                    order = sorted(range(len(self.queue)), key=lambda k: self.seq[k])
                    self._rebuild(pos, [k for k in order if k != pos], order.index(pos))
            self.qver += 1

    def _rebuild(self, pos, rest, at):
        """Re-lay the mpv playlist: `rest` (old indexes, without the playing one) in that order, the playing entry
        ending up at index `at`. The playing entry is never removed, so playback carries on."""
        q, sq, n = list(self.queue), list(self.seq), len(self.queue)
        for _ in range(pos):                               # drop what is before it ...
            self.cmd("playlist-remove", 0)
        for _ in range(n - pos - 1):                       # ... and after it; only the playing entry is left
            self.cmd("playlist-remove", 1)
        for k in rest:
            self.cmd("loadfile", self._abs(q[k]), "append")
        if at:
            self.cmd("playlist-move", 0, at + 1)           # mpv: move to *before* this index
        order = rest[:at] + [pos] + rest[at:]
        self.queue, self.seq = [q[k] for k in order], [sq[k] for k in order]

    def action(self, a, v=None):
        if a == "toggle":
            self.cmd("cycle", "pause")
        elif a == "next":
            self.cmd("playlist-next", "force")
        elif a == "prev":
            if (self.cmd("get_property", "time-pos") or 0) > 3:
                self.cmd("seek", 0, "absolute")
            else:
                self.cmd("playlist-prev", "force")
        elif a == "seek":
            self.cmd("seek", float(v), "absolute")
        elif a == "volume":
            self.cmd("set_property", "volume", max(0, min(130, float(v))))
        elif a == "remove":
            self.remove(int(v))
        elif a == "move":
            self.move(int(v[0]), int(v[1]))
        elif a == "shuffle":
            self.set_shuffle(bool(v))
        elif a == "jump":
            self.cmd("playlist-play-index", int(v))
            self.cmd("set_property", "pause", False)
        elif a == "clear":
            self.cmd("playlist-clear")
            self.cmd("stop")
            self.queue, self.seq = [], []
            self.qver += 1

    def status(self):
        if not (self.proc and self.proc.poll() is None):
            return {"idle": True, "qver": self.qver, "pos": -1, "vol": 100, "shuffle": self.shuffle}
        with self.lock:
            g = lambda p: self.cmd("get_property", p)
            pos = g("playlist-pos")
            return {"idle": pos is None or pos < 0, "pos": -1 if pos is None else pos,
                    "time": g("time-pos") or 0, "dur": g("duration") or 0,
                    "pause": bool(g("pause")), "vol": g("volume") or 100,
                    "qver": self.qver, "qlen": len(self.queue), "shuffle": self.shuffle}
