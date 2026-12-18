"""Audio-only HTTP listener for casting to network speakers (Sonos). Stdlib only.

The main rune-sync server stays on 127.0.0.1: it has tag-write, import and delete endpoints and no auth, so it must not
be reachable from the LAN. A speaker pulls audio over HTTP, so this is a second, much smaller server that is started
only when a speaker is picked. It has two read-only routes and nothing else:

    /m/<token>/<path>   an audio file under the music root (Range and HEAD supported: Sonos probes, drops the
                        connection and fetches again, and seeking needs Range)
    /a/<token>/<dir>    the album art for a library folder (found by the `art` callable passed in)

<token> is random per run: weak, but enough to keep other devices on a home LAN from browsing the library.
"""
import hmac, json, random, re, secrets, socket, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

AUDIO_TYPES = {".flac": "audio/flac", ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav",
               ".aac": "audio/aac", ".ogg": "audio/ogg", ".opus": "audio/ogg", ".wma": "audio/x-ms-wma"}
ART_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
CHUNK = 64 * 1024


def lan_ip_for(target):
    """The address of this machine's interface that routes to `target` (a speaker's IP). No packet is sent."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target, 1400))
        return s.getsockname()[0]
    finally:
        s.close()


def parse_range(header, size):
    """One `bytes=` range -> (first, last) inclusive, or None for no/ignored header, or False when unsatisfiable.
    Multiple ranges are not supported by players that matter here; they get the whole file."""
    if not header:
        return None
    m = re.fullmatch(r"\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*", header)
    if not m or (not m.group(1) and not m.group(2)):
        return None
    a, b = m.groups()
    if not a:                                              # suffix: the last n bytes
        n = int(b)
        if n == 0:
            return False
        return (max(0, size - n), size - 1) if size else False
    first = int(a)
    last = min(int(b), size - 1) if b else size - 1
    if first >= size or last < first:
        return False
    return first, last


def identity(path):
    """(token, port) kept in a small json file so the URLs a speaker has queued still work after rune-sync restarts
    (same token, same port, and the same LAN address as long as DHCP hands the same one out). Made on first use."""
    try:
        d = json.loads(Path(path).read_text())
        if isinstance(d.get("token"), str) and isinstance(d.get("port"), int):
            return d["token"], d["port"]
    except (OSError, ValueError, AttributeError):
        pass
    d = {"token": secrets.token_urlsafe(12), "port": random.randint(49200, 49900)}
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(d))
    except OSError:
        pass
    return d["token"], d["port"]


class CastServer:
    def __init__(self, src, host, port=0, art=None, token=None):
        """src: music root. host: LAN address to bind. port 0 = pick a free one (a taken fixed port falls back to that).
        art: callable(rel_dir) -> Path|None. token: the URL secret (random per run when not given)."""
        self.src = Path(src).resolve()
        self.token = token or secrets.token_urlsafe(12)
        self.art = art
        self.srv = None
        self.host = host
        self._port = port
        self.thread = None

    # -- life cycle
    def start(self):
        if self.srv:
            return self
        outer = self

        class Handler(_Handler):
            server_ctx = outer

        try:
            self.srv = ThreadingHTTPServer((self.host, self._port), Handler)
        except OSError:
            if not self._port:
                raise
            self.srv = ThreadingHTTPServer((self.host, 0), Handler)       # the fixed port is taken; queued URLs go stale
        self.srv.daemon_threads = True
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        if self.srv:
            self.srv.shutdown()
            self.srv.server_close()
            self.srv = None

    @property
    def port(self):
        return self.srv.server_address[1] if self.srv else self._port

    # -- urls handed to the speaker
    def _base(self):
        return f"http://{self.host}:{self.port}"

    def url(self, rel):
        return f"{self._base()}/m/{self.token}/{quote(rel)}"

    def art_url(self, rel_dir):
        return f"{self._base()}/a/{self.token}/{quote(rel_dir)}"

    # -- path resolution (the only place a client-supplied path becomes a file)
    def resolve_audio(self, rel):
        return self._resolve(rel, AUDIO_TYPES)

    def _resolve(self, rel, types):
        if not rel or "\x00" in rel:
            return None
        p = (self.src / rel).resolve()                     # follows symlinks, collapses ..
        if self.src not in p.parents or p.suffix.lower() not in types or not p.is_file():
            return None
        return p


class _Handler(BaseHTTPRequestHandler):
    server_ctx = None
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_HEAD(self):
        self._serve(head=True)

    def do_GET(self):
        self._serve(head=False)

    def _fail(self, code, extra=None):
        try:
            self.send_response(code)
            self.send_header("Content-Length", "0")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _route(self):
        """-> (path, content_type) or None. Constant-time token check; any miss is a plain 404."""
        ctx = self.server_ctx
        parts = urlparse(self.path).path.split("/", 3)     # ['', 'm', token, rest]
        if len(parts) < 4 or parts[1] not in ("m", "a"):
            return None
        if not hmac.compare_digest(parts[2].encode(), ctx.token.encode()):
            return None
        rel = unquote(parts[3])
        if parts[1] == "m":
            p = ctx.resolve_audio(rel)
            return (p, AUDIO_TYPES[p.suffix.lower()]) if p else None
        f = ctx.art(rel) if ctx.art else None
        if f and ctx.src in Path(f).resolve().parents and Path(f).suffix.lower() in ART_TYPES:
            return Path(f).resolve(), ART_TYPES[Path(f).suffix.lower()]
        return None

    def _serve(self, head):
        hit = self._route()
        if not hit:
            return self._fail(404)
        path, ctype = hit
        try:
            size = path.stat().st_size
            rng = parse_range(self.headers.get("Range"), size)
            if rng is False:
                return self._fail(416, {"Content-Range": f"bytes */{size}"})
            first, last = rng if rng else (0, size - 1)
            length = last - first + 1 if size else 0
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if rng:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.end_headers()
            if head or not length:
                return
            with open(path, "rb") as f:
                f.seek(first)
                left = length
                while left > 0:
                    buf = f.read(min(CHUNK, left))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    left -= len(buf)
        except (BrokenPipeError, ConnectionResetError):
            pass                                           # the speaker probed and hung up; it will ask again
        except OSError:
            self.close_connection = True                   # file vanished or unreadable mid-send
