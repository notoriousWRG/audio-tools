#!/usr/bin/env python3
"""phone-sync: browse, play and pick songs for the phone in a browser, convert to Opus, copy to the phone's SD card.

Stdlib only. Needs ffmpeg + ffprobe.

    python3 phone-sync/phonesync.py            # opens the music page on http://127.0.0.1:8765
    python3 phone-sync/phonesync.py --src DIR --dest DIR --bitrate 128

Selection is saved to selection.json next to this script, so re-runs remember it.
Files already on the card are skipped, so adding artists later is quick.
"""
import argparse, json, os, shutil, subprocess, sys, threading, time, webbrowser
from urllib.parse import parse_qs, unquote, urlparse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import library, playlists, spotify

HERE = Path(__file__).resolve().parent
DEFAULT_SRC = "/media/wr/Green Media/server/data/media/music"
DEFAULT_DEST = "/media/wr/MUSIC"
AUDIO = {".flac", ".m4a", ".mp3", ".wav", ".ogg", ".opus", ".aac", ".wma"}
COVERS = {"cover", "folder", "front", "albumart", "album"}
IMG = {".jpg", ".jpeg", ".png"}
CACHE = Path.home() / ".cache" / "phone-sync" / "index.json"
SEL = HERE / "selection.json"

cfg = {}          # src, dest, bitrate
index = {}        # rel path -> {size, dur, codec, br, sr, bits, tags}
canon = {}        # rel -> best-quality twin (same track as FLAC + ALAC etc.); itself when unique
player = None
pl = None
tracker = None
job = {"state": "idle", "done": 0, "total": 0, "current": "", "errors": [], "copied": 0, "encoded": 0, "skipped": 0, "removed": 0}
lock = threading.Lock()


# ---------- indexing ----------
def probe(path):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
             "stream=codec_name,bit_rate,sample_rate,bits_per_raw_sample,sample_fmt:stream_tags:format=duration,bit_rate:format_tags", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60).stdout
        j = json.loads(out)
        st = (j.get("streams") or [{}])[0]
        fm = j.get("format", {})
        br = int(st.get("bit_rate") or fm.get("bit_rate") or 0)
        tags = library.parse_tags({**(fm.get("tags") or {}), **(st.get("tags") or {})})
        return {"dur": float(fm.get("duration") or 0), "codec": st.get("codec_name", ""), "br": br, "tags": tags,
                "sr": int(st.get("sample_rate") or 0), "bits": library.bit_depth(st)}
    except Exception:
        return {"dur": 0.0, "codec": "", "br": 0, "tags": {}, "sr": 0, "bits": 0}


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
        if o and "bits" in o and o.get("size") == st.st_size and o.get("mtime") == int(st.st_mtime):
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
    canon.clear()
    canon.update(library.canon_map(res))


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
    groups = {}
    for rel in sorted(out):
        groups.setdefault(str(Path(rel).with_suffix("")).lower(), []).append(rel)
    uniq = []
    for members in groups.values():
        best = canon.get(members[0], members[0])
        uniq.append(best if best in members and all(canon.get(m) == best for m in members) else members[0])
    return sorted(uniq)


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


def run_job(files, removes=(), after=None):
    with lock:
        job.update(state="running", done=0, total=len(files), current="", errors=[], copied=0, encoded=0,
                   skipped=0, removed=0)
    if removes:
        remove_from_card(removes)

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
    card_cache["t"] = 0
    with lock:
        job["current"] = "syncing to card..."
    if after:
        try:
            after()
        except Exception as e:
            with lock:
                job["errors"].append(f"playlist: {e}")
    subprocess.run(["sync"])
    with lock:
        job.update(state="done", current="")


# ---------- card state (desired selection vs what is actually on the card) ----------
card_cache = {"t": 0.0, "files": {}}


def card_path(rel):
    """Relative path a source track occupies on the card."""
    return rel if should_copy(index[rel]) else str(Path(rel).with_suffix(".opus"))


def card_files():
    """{relpath: size} for audio files on the card; cached a few seconds."""
    if time.time() - card_cache["t"] < 3:
        return card_cache["files"]
    out = {}
    dest = Path(cfg["dest"])
    for dp, dn, fn in os.walk(dest):
        dn[:] = [d for d in dn if not d.startswith((".", "$"))]
        for f in fn:
            if Path(f).suffix.lower() in AUDIO and not f.startswith("."):
                p = Path(dp) / f
                try:
                    out[str(p.relative_to(dest))] = p.stat().st_size
                except OSError:
                    pass
    card_cache.update(t=time.time(), files=out)
    return out


def want_set():
    """Every track the saved selection covers (no FLAC/ALAC dedupe here)."""
    sel = {s.rstrip("/") for s in load_sel()}
    out = set()
    for rel in index:
        r = rel
        while True:
            if r in sel:
                out.add(rel)
                break
            if "/" not in r:
                break
            r = r.rsplit("/", 1)[0]
    return out


def twins(rels):
    """The given tracks plus their duplicate twins (so a heart/phone click covers both files)."""
    best = {canon.get(r, r) for r in rels}
    return {r for r in index if canon.get(r, r) in best}


def set_want(rels, on):
    w = want_set()
    (w.update if on else w.difference_update)(twins(r for r in rels if r in index))
    SEL.write_text(json.dumps(compact(w), indent=1))


def compact(want):
    """Collapse fully-wanted folders to one entry so selection.json stays short and readable."""
    tot, got = {}, {}
    for rel in index:
        d = rel
        while "/" in d:
            d = d.rsplit("/", 1)[0]
            tot[d] = tot.get(d, 0) + 1
            if rel in want:
                got[d] = got.get(d, 0) + 1
    out = []
    for rel in sorted(index):
        if rel not in want:
            continue
        top = None                      # highest fully-wanted ancestor
        d = rel
        while "/" in d:
            d = d.rsplit("/", 1)[0]
            if got.get(d) == tot[d]:
                top = d
        out.append(top or rel)
    return sorted(set(out))


def card_state():
    dest_ok = Path(cfg["dest"]).is_dir()
    cf = card_files() if dest_ok else {}
    want = want_set()
    want_paths = {card_path(r) for r in want}
    on = [r for r in index if card_path(r) in cf]
    add = {card_path(r): est_size(index[canon.get(r, r)]) for r in want if card_path(r) not in cf}   # twins share one card file
    # card copies of tracks that are no longer wanted (a FLAC/ALAC pair shares one card file)
    rm = {r: cf[card_path(r)] for r in index if card_path(r) in cf and card_path(r) not in want_paths}
    return {"mounted": dest_ok, "free": free_space(), "dest": cfg["dest"], "want": sorted(want), "on": on,
            "addBytes": sum(add.values()), "rmBytes": sum({card_path(r): v for r, v in rm.items()}.values()),
            "add": len(add), "rm": len({card_path(r) for r in rm})}


def remove_from_card(rels):
    """Delete card copies only (never the source). Cleans up folders left with no audio."""
    dest = Path(cfg["dest"]).resolve()
    want_paths = {card_path(r) for r in want_set()}
    dirs = set()
    for rel in rels:
        cp = card_path(rel)
        if cp in want_paths:
            continue
        f = (dest / cp).resolve()
        if dest not in f.parents or not f.is_file():
            continue
        try:
            f.unlink()
            dirs.add(f.parent)
            with lock:
                job["removed"] += 1
        except OSError as e:
            with lock:
                job["errors"].append(f"{cp}: {e}")
    for d in dirs:
        try:
            left = [x for x in d.iterdir() if x.suffix.lower() in AUDIO]
            if not left:
                for x in d.iterdir():
                    if x.is_file() and x.suffix.lower() in IMG:
                        x.unlink()
                d.rmdir()
                if not any(d.parent.iterdir()) and d.parent != dest:
                    d.parent.rmdir()
        except OSError:
            pass
    card_cache["t"] = 0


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
        elif u.path == "/api/library":
            self.send(json.dumps(library.library(index, canon)))
        elif u.path == "/art":
            f = library.find_art(cfg["src"], q.get("dir", ""))
            if not f:
                return self.send("no art", "text/plain", 404)
            ct = {".png": "image/png", ".webp": "image/webp"}.get(f.suffix.lower(), "image/jpeg")
            self.send(f.read_bytes(), ct)
        elif u.path == "/api/playlists":
            self.send(json.dumps({"lists": pl.summary(), "favs": pl.tracks_of(playlists.FAVORITES)}))
        elif u.path == "/api/playlist":
            try:
                self.send(json.dumps(pl.view(q.get("name", ""))))
            except ValueError as e:
                self.send(json.dumps({"error": str(e)}), code=400)
        elif u.path == "/api/card":
            self.send(json.dumps(card_state()))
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
        if self.path.startswith("/api/playlist/"):
            try:
                act, name = self.path.rsplit("/", 1)[1], data.get("name", "")
                if act == "create":
                    pl.create(name)
                elif act == "add":
                    if name in tracker.names() and not pl._file(name).exists():
                        pl.create(name)                      # Spotify playlist that had no master yet
                    pl.add(name, data.get("files", []))
                elif act == "remove":
                    pl.remove(name, data.get("files", []), data.get("raws", []))
                elif act == "delete":
                    pl.delete(name)
                elif act == "device":
                    if not data.get("on"):
                        pl.remove_card(name)
                    else:
                        if job["state"] == "running":
                            return self.send(json.dumps({"error": "a sync is already running"}), code=409)
                        if not Path(cfg["dest"]).is_dir():
                            return self.send(json.dumps({"error": f"{cfg['dest']} is not mounted"}), code=400)
                        tracks = pl.tracks_of(name)
                        set_want(tracks, True)                  # pulls in anything not yet ticked
                        files = selected_files(tracks)          # convert only this playlist's tracks
                        threading.Thread(target=run_job, args=(files, (), lambda: pl.write_card(name)), daemon=True).start()
                else:
                    return self.send("not found", "text/plain", 404)
                return self.send("{}")
            except ValueError as e:
                return self.send(json.dumps({"error": str(e)}), code=400)
        if self.path in ("/api/spotify/match", "/api/spotify/unmatch"):
            uri, name, rel = data.get("uri", ""), data.get("name", ""), data.get("rel", "")
            if self.path.endswith("unmatch"):
                tracker.set_manual(uri, None)
                return self.send("{}")
            if rel not in index or not uri.startswith("spotify:track:"):
                return self.send(json.dumps({"error": "unknown track"}), code=400)
            rel = canon.get(rel, rel)
            tracker.set_manual(uri, rel)
            if name and name in tracker.names():             # you matched it from this playlist: put it in the file too
                if not pl._file(name).exists():
                    pl.create(name)
                pl.add(name, [rel])
            return self.send("{}")
        if self.path == "/api/rescan":     # pick up newly bought files, then recheck the Spotify lists
            build_index()
            card_cache["t"] = 0
            tracker.refresh(force=True)
            return self.send("{}")
        if self.path == "/api/card/want":
            set_want(data.get("files", []), bool(data.get("on")))
            return self.send("{}")
        if self.path == "/api/card/apply":
            if job["state"] == "running":
                return self.send(json.dumps({"error": "already running"}), code=409)
            if not Path(cfg["dest"]).is_dir():
                return self.send(json.dumps({"error": f"{cfg['dest']} is not mounted"}), code=400)
            st = card_state()
            files = selected_files(st["want"])
            rm = [r for r in index if card_path(r) in card_files()] if data.get("remove") else []
            threading.Thread(target=run_job, args=(files, rm), daemon=True).start()
            return self.send(json.dumps({"total": len(files)}))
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
    global player, pl, tracker
    cfg.update(src=a.src, dest=a.dest, bitrate=a.bitrate)
    player = library.Player(a.src)
    if not Path(a.src).is_dir():
        sys.exit(f"source not found: {a.src} (is Green Media mounted?)")
    build_index()
    tracker = spotify.Tracker(HERE / "data" / "spotify", index)
    pl = playlists.Playlists(cfg, index, card_path, card_files, tracker, lambda r: canon.get(r, r))
    threading.Thread(target=tracker.refresh, daemon=True).start()
    print(f"{len(index)} tracks")
    if a.run_saved:
        files = selected_files(load_sel())
        print(f"converting {len(files)} tracks -> {a.dest}")
        run_job(files)
        print(job)
        return
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    url = f"http://127.0.0.1:{a.port}"
    print(f"music: {url}  (Ctrl-C to quit)")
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
