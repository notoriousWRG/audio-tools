"""Fetch audio from YouTube with yt-dlp (#102, part of the YouTube import #107).

  fetch(url)            -> generator of Staged(path, info), one track at a time, blocking (for the importer)
  Fetcher(root).start() -> same work in a background thread; status() is a plain dict a web page can poll
  Fetcher.retry()       -> redo only the failed tracks;  Fetcher.resume() -> carry on after a restart

The native stream is kept (m4a/AAC preferred, else whatever bestaudio is, e.g. Opus): never transcoded.
Files land in a staging folder (~/.cache/rune-sync/yt-staging/<job>/); job state is persisted next to them
as job.json after every track change, so a restart loses nothing. This module decides no tags and no library
placement (that is #103). yt-dlp is run with --ignore-config and no cookies/headers of ours, so nothing
personal is sent. Local use only. Stdlib only; yt-dlp and ffmpeg are external programs.
"""
import json, os, re, shutil, subprocess, threading, time, uuid
from collections import namedtuple
from datetime import date
from pathlib import Path

STAGING = Path(os.environ.get("RUNE_SYNC_CACHE", Path.home() / ".cache" / "rune-sync")) / "yt-staging"
YTDLP = "yt-dlp"           # tests point these at a stub
FFMPEG = "ffmpeg"
JSRUNTIME = "deno"         # yt-dlp enables only deno by default; without a JS runtime YouTube file URLs answer 403
OLD_AFTER_DAYS = 120       # yt-dlp older than this gets an update hint
UPDATE_HINT = ("yt-dlp may be out of date (YouTube changes often). Update it with your package manager, "
               "`pip install -U yt-dlp`, or `yt-dlp -U` for a standalone install, then retry.")

JS_HINT = ("YouTube downloads need a JavaScript runtime or they fail with HTTP 403. Install deno "
           "(`uv tool install deno`, or https://deno.com) and make sure it is on your PATH, then retry.")

Staged = namedtuple("Staged", "path info")

# stderr patterns -> failure kind. 'extractor' / 'network' kinds suggest yt-dlp itself may be broken.
KINDS = (
    ("rate-limit", re.compile(r"HTTP Error 429|Too Many Requests|rate.?limit|confirm you.?re not a bot", re.I)),
    ("age-gate", re.compile(r"confirm your age|age.?restricted|inappropriate for some users", re.I)),
    ("removed", re.compile(r"Video unavailable|has been removed|private video|account associated.*terminated|"
                           r"no longer available|members-only|Join this channel", re.I)),
    ("geo", re.compile(r"not available in your country|geo.?restrict|blocked it in your country", re.I)),
    ("network", re.compile(r"Connection (reset|refused|aborted)|timed out|Temporary failure in name resolution|Network is unreachable|"
                           r"Name or service not known|HTTP Error 5\d\d|IncompleteRead|Unable to download (webpage|video data)|"
                           r"Remote end closed|SSL: |EOF occurred", re.I)),
    ("extractor", re.compile(r"Unable to extract|nsig|Unsupported URL|HTTP Error 403|Requested format is not available|"
                             r"Sign in to confirm|ExtractorError|Traceback", re.I)),
)
SUSPECT_BROKEN = {"extractor"}

# Transient failures are retried by the fetch layer itself; everything else (removed, private, geo, age-gate, missing tools) goes straight to the user.
ATTEMPTS = 3                  # total tries per track
BACKOFF = (2.0, 5.0)          # seconds to wait before attempt 2 and 3
_TRANSIENT_403 = re.compile(r"HTTP Error 403", re.I)


class FetchError(Exception):
    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind


def is_transient(e):
    """A failure worth another try: HTTP 403 (YouTube hands these out intermittently) or a network error."""
    return e.kind == "network" or (e.kind == "extractor" and bool(_TRANSIENT_403.search(str(e))))


# ---------- dependency check ----------
def _version(cmd, args):
    try:
        out = subprocess.run([cmd, *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (out.stdout or out.stderr or "").strip().splitlines()[0] if (out.stdout or out.stderr).strip() else ""


def check_deps(today=None):
    """{'ok', 'ytdlp': {path, version, old}, 'ffmpeg': {path, version}, 'problems': [...], 'hint': str}."""
    problems, hint = [], ""
    yp, fp = shutil.which(YTDLP), shutil.which(FFMPEG)
    yv = _version(YTDLP, ["--version"]) if yp else ""
    fv = _version(FFMPEG, ["-version"]) if fp else ""
    old = False
    m = re.match(r"(\d{4})\.(\d{2})\.(\d{2})", yv)
    if m:
        try:
            age = ((today or date.today()) - date(*map(int, m.groups()))).days
            old = age > OLD_AFTER_DAYS
        except ValueError:
            pass
    if not yp:
        problems.append("yt-dlp is not installed"); hint = "Install yt-dlp (package manager or `pip install yt-dlp`)."
    elif old:
        problems.append(f"yt-dlp {yv} is old"); hint = UPDATE_HINT
    jp = shutil.which(JSRUNTIME)
    if not jp:
        problems.append(f"no JavaScript runtime ({JSRUNTIME}) found: YouTube downloads will fail with HTTP 403")
        hint = (hint + " " if hint else "") + JS_HINT
    if not fp:
        problems.append("ffmpeg is not installed")
        hint = (hint + " " if hint else "") + "Install ffmpeg (yt-dlp needs it for some audio formats)."
    return {"ok": bool(yp and fp and jp), "jsruntime": {"name": JSRUNTIME, "path": jp or ""}, "ytdlp": {"path": yp or "", "version": yv, "old": old},
            "ffmpeg": {"path": fp or "", "version": fv}, "problems": problems, "hint": hint}


# ---------- yt-dlp calls ----------
def classify(stderr):
    for kind, rx in KINDS:
        if rx.search(stderr or ""):
            return kind
    return "unknown"


def _last_error(stderr):
    lines = [l for l in (stderr or "").splitlines() if l.strip()]
    errs = [l for l in lines if "ERROR" in l]
    return (errs or lines or ["yt-dlp failed"])[-1].strip()[:300]


def _base_args():
    return [YTDLP, "--ignore-config", "--no-warnings", "--no-cookies"]


def list_entries(url):
    """Flat listing (no download): {'title', 'entries': [{id, url, title, index, duration, uploader}]}. Single video -> one entry.
    duration (seconds) and uploader are what yt-dlp's flat listing carries: None / "" when it does not."""
    p = subprocess.run(_base_args() + ["--flat-playlist", "--dump-single-json", "--", url], capture_output=True, text=True)
    if p.returncode != 0:
        raise FetchError(classify(p.stderr), _last_error(p.stderr))
    try:
        d = json.loads(p.stdout)
    except ValueError:
        raise FetchError("unknown", "yt-dlp returned no usable listing")
    if d.get("_type") == "playlist" or "entries" in d:
        ents = [e for e in (d.get("entries") or []) if e and e.get("id")]
        return {"title": d.get("title") or "", "entries": [
            {"id": e["id"], "url": e.get("url") if str(e.get("url", "")).startswith("http") else
             f"https://www.youtube.com/watch?v={e['id']}", "title": e.get("title") or "", "index": i + 1,
             "duration": e.get("duration"), "uploader": e.get("uploader") or e.get("channel") or ""}
            for i, e in enumerate(ents)]}
    vid = d.get("id") or ""
    return {"title": "", "entries": [{"id": vid, "url": d.get("webpage_url") or url, "title": d.get("title") or "", "index": 0,
                                      "duration": d.get("duration"), "uploader": d.get("uploader") or d.get("channel") or ""}]}


def download_one(entry, outdir, on_progress=None):
    """Download one track's native audio into outdir; returns (path, info). Raises FetchError.
    Partial .part files stay in outdir so a later call resumes them."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    args = _base_args() + ["--no-playlist", "-f", "bestaudio[ext=m4a]/bestaudio", "--continue", "--retries", "3",
                           "--newline", "--print-json", "--progress",
                           "--progress-template", "download:PROG %(progress.downloaded_bytes)s %(progress.total_bytes)s",
                           "-o", str(outdir / f"{entry['id']}.%(ext)s"), "--", entry["url"]]
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    err = []
    t = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
    t.start()
    js = None
    for line in p.stdout:
        line = line.strip()
        if line.startswith("PROG ") and on_progress:
            try:
                got, tot = line.split()[1:3]
                on_progress(int(got), int(tot) if tot.isdigit() else 0)
            except (ValueError, IndexError):
                pass
        elif line.startswith("{"):
            try:
                js = json.loads(line)
            except ValueError:
                pass
    rc = p.wait()
    t.join(5)
    stderr = "".join(err)
    if rc != 0 or js is None:
        raise FetchError(classify(stderr), _last_error(stderr))
    rd = (js.get("requested_downloads") or [{}])[0]
    path = rd.get("filepath") or js.get("filepath") or js.get("_filename") or ""
    if not path or not os.path.exists(path):
        cand = [f for f in outdir.glob(f"{entry['id']}.*") if f.suffix not in (".part", ".ytdl", ".json")]
        path = str(cand[0]) if cand else ""
    if not path or not os.path.exists(path):
        raise FetchError("unknown", "download finished but no audio file was found")
    return path, {
        "id": js.get("id") or entry["id"], "title": js.get("title") or entry.get("title") or "",
        "uploader": js.get("uploader") or js.get("channel") or "", "duration": js.get("duration"),
        "webpage_url": js.get("webpage_url") or entry["url"], "ext": Path(path).suffix.lstrip("."),
        "acodec": rd.get("acodec") or js.get("acodec") or "",
    }


# ---------- job ----------
class Job:
    """One URL (video or playlist). Tracks run strictly one at a time; state is saved to <dir>/job.json."""

    def __init__(self, root, data):
        self.dir = Path(root) / data["id"]
        self.data = data
        self.lock = threading.RLock()
        self.cancel = threading.Event()

    @classmethod
    def create(cls, root, url):
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        j = cls(root, {"id": jid, "url": url, "state": "new", "playlist_title": "", "tracks": [], "current": "",
                       "progress": 0.0, "hint": "", "error": "", "created": time.time()})
        j.save()
        return j

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text())
        j = cls(Path(path).parent.parent, data)
        for t in data["tracks"]:                      # a crash mid-download: redo it, keeping its .part file
            if t["state"] == "downloading":
                t["state"] = "pending"
        if data["state"] == "running":
            data["state"] = "interrupted"
        return j

    def save(self):
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / "job.json.tmp"
            tmp.write_text(json.dumps(self.data, indent=1))
            os.replace(tmp, self.dir / "job.json")

    def status(self):
        with self.lock:
            d = json.loads(json.dumps(self.data))
        tr = d["tracks"]
        d["total"] = len(tr)
        d["done"] = sum(t["state"] == "done" for t in tr)
        d["failed"] = [t for t in tr if t["state"] == "failed"]
        d["pending"] = sum(t["state"] in ("pending", "downloading") for t in tr)
        return d

    def reset_failed(self):
        with self.lock:
            for t in self.data["tracks"]:
                if t["state"] == "failed":
                    t.update(state="pending", kind="", error="")
            self.data.update(error="", hint="")
        self.save()

    def _note_failure(self, kind):
        if kind in SUSPECT_BROKEN:
            self.data["hint"] = UPDATE_HINT if shutil.which(JSRUNTIME) else JS_HINT

    def _download(self, t, prog):
        """download_one with up to ATTEMPTS tries for this track alone; only transient failures are retried, after a short backoff."""
        n = 1
        while True:
            try:
                return download_one(t, self.dir, prog)
            except FetchError as e:
                if n >= ATTEMPTS or not is_transient(e) or self.cancel.is_set():
                    raise
                with self.lock:
                    t.update(state="retrying", attempt=n + 1, attempts=ATTEMPTS, error=str(e))
                    self.data["progress"] = 0.0
                self.save()
                if self.cancel.wait(BACKOFF[min(n - 1, len(BACKOFF) - 1)]):
                    raise
                n += 1
                with self.lock:
                    t["state"] = "downloading"
                self.save()

    def run(self):
        """Generator: list the URL if not yet listed, then download pending tracks one by one.
        Yields Staged(path, info) for each track as it finishes. Failures are recorded, never raised."""
        d = self.data
        with self.lock:
            d.update(state="running", error="")
        self.save()
        try:
            if not d["tracks"]:
                try:
                    lst = list_entries(d["url"])
                except FetchError as e:
                    with self.lock:
                        d.update(error=f"{e.kind}: {e}", state="done")
                        self._note_failure(e.kind)
                    return
                with self.lock:
                    d["playlist_title"] = lst["title"]
                    d["tracks"] = [{**e, "state": "pending", "kind": "", "error": "", "path": "", "info": {}}
                                   for e in lst["entries"]]
                self.save()
            for t in d["tracks"]:
                if self.cancel.is_set():
                    break
                if t["state"] != "pending":
                    continue
                with self.lock:
                    t["state"] = "downloading"
                    t.update(attempt=1, attempts=ATTEMPTS)
                    d.update(current=t["title"] or t["id"], progress=0.0)
                self.save()

                def prog(got, tot):
                    d["progress"] = round(got / tot, 3) if tot else 0.0
                try:
                    path, info = self._download(t, prog)
                except FetchError as e:
                    with self.lock:
                        t.update(state="failed", kind=e.kind, error=str(e))
                        self._note_failure(e.kind)
                    self.save()
                    continue
                info["playlist_index"] = t["index"] or None
                info["playlist_title"] = d["playlist_title"] or None
                with self.lock:
                    t.update(state="done", path=path, info=info)
                self.save()
                yield Staged(path, info)
        finally:
            with self.lock:
                d["state"] = "cancelled" if self.cancel.is_set() else "done"
                d.update(current="", progress=0.0)
            self.save()


def fetch(url, root=None):
    """Blocking: download url (video or playlist) and yield Staged(path, info) per finished track.
    Failed tracks are skipped here; they stay recorded in <root>/<job>/job.json (use Fetcher to list/retry)."""
    yield from Job.create(root or STAGING, url).run()


# ---------- background runner for the web page ----------
class Fetcher:
    """At most one job at a time. status() is cheap and thread-safe: poll it from the page."""

    def __init__(self, root=None):
        self.root = Path(root or STAGING)
        self.job = None
        self.thread = None
        self.on_track = None            # optional callback(Staged) from the worker thread (#103 hooks in here)
        self.guard = threading.Lock()
        found = sorted(self.root.glob("*/job.json"))
        if found:
            try:
                self.job = Job.load(found[-1])
            except (OSError, ValueError, KeyError):
                self.job = None

    def busy(self):
        return bool(self.thread and self.thread.is_alive())

    def _go(self):
        job = self.job

        def work():
            for st in job.run():
                if self.on_track:
                    try:
                        self.on_track(st)
                    except Exception as e:                  # a consumer bug must not stop the downloads
                        job.data["error"] = f"after-download: {e}"
        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()

    def start(self, url):
        with self.guard:
            if self.busy():
                raise RuntimeError("a download is already running")
            self.job = Job.create(self.root, url.strip())
            self._go()
        return self.job.data["id"]

    def retry(self):
        """Redo only the failed tracks of the current job."""
        with self.guard:
            if self.busy() or not self.job:
                raise RuntimeError("nothing to retry" if not self.job else "a download is already running")
            self.job.reset_failed()
            self._go()

    def resume(self):
        """Carry on a job that a restart interrupted (pending tracks only; failed ones wait for retry)."""
        with self.guard:
            if self.busy() or not self.job or self.job.data["state"] not in ("interrupted", "cancelled"):
                raise RuntimeError("nothing to resume")
            self.job.cancel.clear()
            self._go()

    def cancel(self):
        if self.job:
            self.job.cancel.set()

    def status(self):
        if not self.job:
            return {"state": "idle", "total": 0, "done": 0, "failed": [], "pending": 0, "current": "", "progress": 0.0}
        return self.job.status()

    def wait(self, timeout=None):
        if self.thread:
            self.thread.join(timeout)
