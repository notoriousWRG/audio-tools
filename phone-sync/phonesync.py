#!/usr/bin/env python3
"""phone-sync: pick artists/albums/songs in a browser, convert to Opus, copy to the phone's SD card.

Stdlib only. Needs ffmpeg + ffprobe.

    python3 phone-sync/phonesync.py            # opens picker on http://127.0.0.1:8765
    python3 phone-sync/phonesync.py --src DIR --dest DIR --bitrate 128

Selection is saved to selection.json next to this script, so re-runs remember it.
Files already on the card are skipped, so adding artists later is quick.
"""
import argparse, json, os, shutil, subprocess, sys, threading, time, webbrowser
from urllib.parse import parse_qs, unquote, urlparse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import library

HERE = Path(__file__).resolve().parent
DEFAULT_SRC = "/media/wr/Green Media/server/data/media/music"
DEFAULT_DEST = "/media/wr/MUSIC"
AUDIO = {".flac", ".m4a", ".mp3", ".wav", ".ogg", ".opus", ".aac", ".wma"}
COVERS = {"cover", "folder", "front", "albumart", "album"}
IMG = {".jpg", ".jpeg", ".png"}
CACHE = Path.home() / ".cache" / "phone-sync" / "index.json"
SEL = HERE / "selection.json"

cfg = {}          # src, dest, bitrate
index = {}        # rel path -> {size, dur, codec, br}
tree = {}
player = None
job = {"state": "idle", "done": 0, "total": 0, "current": "", "errors": [], "copied": 0, "encoded": 0, "skipped": 0}
lock = threading.Lock()


# ---------- indexing ----------
def probe(path):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
             "stream=codec_name,bit_rate:stream_tags:format=duration,bit_rate:format_tags", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60).stdout
        j = json.loads(out)
        st = (j.get("streams") or [{}])[0]
        fm = j.get("format", {})
        br = int(st.get("bit_rate") or fm.get("bit_rate") or 0)
        tags = library.parse_tags({**(fm.get("tags") or {}), **(st.get("tags") or {})})
        return {"dur": float(fm.get("duration") or 0), "codec": st.get("codec_name", ""), "br": br, "tags": tags}
    except Exception:
        return {"dur": 0.0, "codec": "", "br": 0, "tags": {}}


def should_copy(info):
    """Already-small lossy files are copied as-is; re-encoding them only loses quality."""
    c, br = info["codec"], info["br"]
    if c in ("mp3", "aac") and 0 < br <= 200_000:
        return True
    if c in ("opus", "vorbis") and 0 < br <= 160_000:
        return True
    return False


def est_size(info):
    if should_copy(info):
        return info["size"]
    return int(info["dur"] * cfg["bitrate"] * 1000 / 8 * 1.03)


def build_index():
    src = Path(cfg["src"])
    old = {}
    if CACHE.exists():
        try:
            old = json.loads(CACHE.read_text())
        except Exception:
            old = {}
    files = []
    for dp, dn, fn in os.walk(src):
        dn[:] = sorted(d for d in dn if not d.startswith((".", "$")))
        for f in sorted(fn):
            if Path(f).suffix.lower() in AUDIO and not f.startswith("."):
                p = Path(dp) / f
                files.append((str(p.relative_to(src)), p))
    todo, res = [], {}
    for rel, p in files:
        st = p.stat()
        o = old.get(rel)
        if o and "tags" in o and o.get("size") == st.st_size and o.get("mtime") == int(st.st_mtime):
            res[rel] = o
        else:
            todo.append((rel, p, st))
    print(f"indexing: {len(files)} files, {len(todo)} to probe", flush=True)
    t0 = time.time()

    def work(item):
        rel, p, st = item
        d = probe(p)
        d.update(size=st.st_size, mtime=int(st.st_mtime))
        return rel, d

    with ThreadPoolExecutor(8) as ex:
        for i, (rel, d) in enumerate(ex.map(work, todo), 1):
            res[rel] = d
            if i % 500 == 0:
                print(f"  probed {i}/{len(todo)} ({time.time()-t0:.0f}s)", flush=True)
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(res))
    index.clear()
    index.update(res)


def build_tree():
    root = {"n": "", "p": "", "c": {}}
    for rel, info in index.items():
        parts = rel.split("/")
        node = root
        for i, part in enumerate(parts):
            path = "/".join(parts[: i + 1])
            node = node["c"].setdefault(part, {"n": part, "p": path, "c": {}})
        node["s"] = est_size(info)
        node["leaf"] = True

    def fin(node):
        if node.get("leaf"):
            node["c"] = []
            return node["s"], 1
        s = n = 0
        kids = sorted(node["c"].values(), key=lambda k: (k.get("leaf", False), k["n"].lower()))
        for k in kids:
            ks, kn = fin(k)
            s += ks; n += kn
        node["c"] = kids
        node["s"], node["k"] = s, n
        return s, n

    fin(root)
    tree.clear()
    tree.update(root)


# ---------- selection ----------
def load_sel():
    try:
        return json.loads(SEL.read_text())
    except Exception:
        return []


def selected_files(sel):
    sel = [s.rstrip("/") for s in sel]
    out = []
    for rel in index:
        for s in sel:
            if rel == s or rel.startswith(s + "/"):
                out.append(rel)
                break
    # the same track can exist as both .flac and .m4a; they'd collide on one .opus output
    seen, uniq = set(), []
    for rel in sorted(out):
        key = str(Path(rel).with_suffix("")).lower()
        if key not in seen:
            seen.add(key)
            uniq.append(rel)
    return uniq


# ---------- conversion ----------
def convert_one(rel):
    src = Path(cfg["src"]) / rel
    info = index[rel]
    if should_copy(info):
        dst = Path(cfg["dest"]) / rel
        kind = "copy"
    else:
        dst = (Path(cfg["dest"]) / rel).with_suffix(".opus")
        kind = "enc"
    if dst.exists() and dst.stat().st_size > 0:
        return "skip"
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    if kind == "copy":
        shutil.copyfile(src, part)
    else:
        r = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-map", "0:a:0", "-vn",
             "-map_metadata", "0", "-c:a", "libopus", "-b:a", f"{cfg['bitrate']}k", "-vbr", "on",
             "-application", "audio", "-f", "opus", str(part)],
            capture_output=True, text=True)
        if r.returncode != 0:
            part.unlink(missing_ok=True)
            raise RuntimeError(r.stderr.strip()[-300:] or "ffmpeg failed")
    part.rename(dst)
    return kind


def copy_covers(rels):
    """Players on Android pick up folder.jpg / cover.jpg for album art."""
    dirs = {str(Path(r).parent) for r in rels}
    for d in dirs:
        sd = Path(cfg["src"]) / d
        try:
            for f in sd.iterdir():
                if f.suffix.lower() in IMG and f.stem.lower() in COVERS and f.stat().st_size < 5_000_000:
                    dst = Path(cfg["dest"]) / d / f.name
                    if not dst.exists():
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(f, dst)
        except OSError:
            pass


def run_job(files):
    with lock:
        job.update(state="running", done=0, total=len(files), current="", errors=[], copied=0, encoded=0, skipped=0)

    def work(rel):
        try:
            k = convert_one(rel)
            with lock:
                job["done"] += 1
                job["current"] = rel
                job[{"copy": "copied", "enc": "encoded", "skip": "skipped"}[k]] += 1
        except Exception as e:
            with lock:
                job["done"] += 1
                job["errors"].append(f"{rel}: {e}")

    with ThreadPoolExecutor(max(2, (os.cpu_count() or 4) - 1)) as ex:
        list(ex.map(work, files))
    copy_covers(files)
    with lock:
        job["current"] = "syncing to card..."
    subprocess.run(["sync"])
    with lock:
        job.update(state="done", current="")


# ---------- web ----------
def free_space():
    try:
        return shutil.disk_usage(cfg["dest"]).free
    except OSError:
        return None


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json", code=200):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/":
            self.send((HERE / "library.html").read_bytes(), "text/html; charset=utf-8")
        elif u.path == "/sync":
            self.send((HERE / "picker.html").read_bytes(), "text/html; charset=utf-8")
        elif u.path == "/api/library":
            self.send(json.dumps(library.library(index)))
        elif u.path == "/art":
            f = library.find_art(cfg["src"], q.get("dir", ""))
            if not f:
                return self.send("no art", "text/plain", 404)
            ct = {".png": "image/png", ".webp": "image/webp"}.get(f.suffix.lower(), "image/jpeg")
            self.send(f.read_bytes(), ct)
        elif u.path == "/api/player":
            try:
                self.send(json.dumps(player.status()))
            except Exception as e:
                self.send(json.dumps({"error": str(e)}), code=500)
        elif u.path == "/api/queue":
            self.send(json.dumps({"qver": player.qver, "queue": player.queue}))
        elif u.path == "/api/theme":
            name = q.get("name", "default")
            t = HERE / "themes" / Path(name).name / "theme.json"
            self.send(t.read_bytes() if t.is_file() else "{}")
        elif u.path.startswith("/themes/"):
            parts = unquote(u.path).split("/")[2:]
            f = (HERE / "themes").joinpath(*[Path(x).name for x in parts])
            if not f.is_file():
                return self.send("not found", "text/plain", 404)
            ct = {".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg"}.get(f.suffix.lower(), "application/octet-stream")
            self.send(f.read_bytes(), ct)
        elif u.path.startswith("/fonts/"):
            f = HERE / "fonts" / Path(unquote(u.path)).name
            if not f.is_file():
                return self.send("not found", "text/plain", 404)
            self.send(f.read_bytes(), "font/ttf" if f.suffix.lower() == ".ttf" else "font/woff2")
        elif u.path == "/fonts.css":
            fd = HERE / "fonts"
            css = ""
            for f in sorted(fd.glob("Selawik*.*")) if fd.is_dir() else []:
                w = 300 if "light" in f.name.lower() else 700 if "bold" in f.name.lower() else 400
                css += f"@font-face{{font-family:Selawik;font-weight:{w};src:url(/fonts/{f.name})}}\n"
            self.send(css, "text/css")
        elif self.path == "/api/tree":
            self.send(json.dumps({"tree": tree, "sel": load_sel(), "free": free_space(),
                                  "dest": cfg["dest"], "bitrate": cfg["bitrate"]}))
        elif self.path == "/api/progress":
            with lock:
                self.send(json.dumps(job))
        else:
            self.send("not found", "text/plain", 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(n) or b"{}")
        if self.path.startswith("/api/player/"):
            try:
                act = self.path.rsplit("/", 1)[1]
                if act == "play":
                    player.play(data["files"], int(data.get("start", 0)))
                elif act == "enqueue":
                    player.enqueue(data["files"])
                else:
                    player.action(act, data.get("v"))
                return self.send("{}")
            except (ValueError, KeyError) as e:
                return self.send(json.dumps({"error": str(e)}), code=400)
            except Exception as e:
                return self.send(json.dumps({"error": str(e)}), code=500)
        if self.path == "/api/selection":
            SEL.write_text(json.dumps(data.get("sel", []), indent=1))
            self.send("{}")
        elif self.path == "/api/start":
            if job["state"] == "running":
                return self.send(json.dumps({"error": "already running"}), code=409)
            if not Path(cfg["dest"]).is_dir():
                return self.send(json.dumps({"error": f"{cfg['dest']} is not mounted"}), code=400)
            files = selected_files(data.get("sel", []))
            SEL.write_text(json.dumps(data.get("sel", []), indent=1))
            threading.Thread(target=run_job, args=(files,), daemon=True).start()
            self.send(json.dumps({"total": len(files)}))
        else:
            self.send("not found", "text/plain", 404)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=DEFAULT_SRC)
    ap.add_argument("--dest", default=DEFAULT_DEST)
    ap.add_argument("--bitrate", type=int, default=128, help="Opus kbps (default 128)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--run-saved", action="store_true", help="skip the UI: convert saved selection and exit")
    a = ap.parse_args()
    global player
    cfg.update(src=a.src, dest=a.dest, bitrate=a.bitrate)
    player = library.Player(a.src)
    if not Path(a.src).is_dir():
        sys.exit(f"source not found: {a.src} (is Green Media mounted?)")
    build_index()
    build_tree()
    print(f"{len(index)} tracks, ~{tree['s']/1e9:.1f} GB at {a.bitrate} kbps Opus")
    if a.run_saved:
        files = selected_files(load_sel())
        print(f"converting {len(files)} tracks -> {a.dest}")
        run_job(files)
        print(job)
        return
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    url = f"http://127.0.0.1:{a.port}"
    print(f"music: {url}   card sync: {url}/sync  (Ctrl-C to quit)")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        player.stop()


if __name__ == "__main__":
    main()
