#!/usr/bin/env python3
"""Rune desktop (rune-sync): browse, play and pick songs for the phone in a browser, convert to Opus, copy to the phone's SD card.

Stdlib only. Needs ffmpeg + ffprobe.

    python3 rune-sync/runesync.py            # opens the music page on http://127.0.0.1:8765
    python3 rune-sync/runesync.py --src DIR --dest DIR --bitrate 128

Selection is saved to selection.json next to this script, so re-runs remember it.
Files already on the card are skipped, so adding artists later is quick.
"""
import argparse, json, os, posixpath, re, shutil, subprocess, sys, threading, time, unicodedata, webbrowser
from urllib.parse import parse_qs, unquote, urlparse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cleanup, genres, library, metacheck, playlists, plays, scans, spotify

HERE = Path(__file__).resolve().parent
DEFAULT_SRC = "/media/wr/Green Media/server/data/media/music"
DEFAULT_DEST = "/media/wr/MUSIC"
AUDIO = {".flac", ".m4a", ".mp3", ".wav", ".ogg", ".opus", ".aac", ".wma"}
COVERS = {"cover", "folder", "front", "albumart", "album"}
IMG = {".jpg", ".jpeg", ".png"}
CACHE = Path.home() / ".cache" / "rune-sync" / "index.json"
SEL = HERE / "selection.json"
HEARTS_FILE = "Phone Hearts.m3u"          # written by the Android app; never touched by the desktop copies
HEARTS_SEEN = Path.home() / ".cache" / "rune-sync" / "phone-hearts-seen.json"
COVERCACHE = Path.home() / ".cache" / "rune-sync" / "mtp-covers.json"   # album dir -> cover file name ("" = none)
STAGE = Path.home() / ".cache" / "rune-sync" / "stage"          # local scratch for file-transfer (MTP) syncs
PENDING = Path.home() / ".cache" / "rune-sync" / "mtp-pending.json"   # card files whose copy may have been cut short
card_io = threading.Lock()                                       # MTP is one pipe: only one card write at a time

cfg = {}          # src, dest, bitrate
index = {}        # rel path -> {size, dur, codec, br, sr, bits, tags}
canon = {}        # rel -> best-quality twin (same track as FLAC + ALAC etc.); itself when unique
player = None
pl = None
tracker = None
job = {"state": "idle", "done": 0, "total": 0, "current": "", "errors": [], "copied": 0, "encoded": 0, "skipped": 0, "removed": 0, "hearts": None, "plays": None}
lock = threading.Lock()


# ---------- indexing ----------
def probe(path):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,bit_rate,sample_rate,bits_per_raw_sample,sample_fmt:stream_tags:format=duration,bit_rate:format_tags", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60).stdout
        j = json.loads(out)
        streams = j.get("streams") or []
        st = next((s for s in streams if s.get("codec_type") == "audio"), {})
        pic = any(s.get("codec_type") == "video" for s in streams)      # embedded cover = attached-picture stream
        fm = j.get("format", {})
        br = int(st.get("bit_rate") or fm.get("bit_rate") or 0)
        tags = library.parse_tags({**(fm.get("tags") or {}), **(st.get("tags") or {})})
        return {"dur": float(fm.get("duration") or 0), "codec": st.get("codec_name", ""), "br": br, "tags": tags,
                "sr": int(st.get("sample_rate") or 0), "bits": library.bit_depth(st), "pic": pic}
    except Exception:
        return {"dur": 0.0, "codec": "", "br": 0, "tags": library.parse_tags({}), "sr": 0, "bits": 0, "pic": False}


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
        if o and "bits" in o and "genre" in (o.get("tags") or {}) and "pic" in o and o.get("size") == st.st_size and o.get("mtime") == int(st.st_mtime):
            res[rel] = o
        else:
            todo.append((rel, p, st))
    print(f"indexing: {len(files)} files, {len(todo)} to probe", file=sys.stderr, flush=True)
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
                print(f"  probed {i}/{len(todo)} ({time.time()-t0:.0f}s)", file=sys.stderr, flush=True)
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(res))
    index.clear()
    index.update(res)
    canon.clear()
    canon.update(library.canon_map(res))
    cleanup.rebuild(index)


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
def is_mtp():
    """True when the card is the phone's storage mounted over USB file transfer (gvfs MTP)."""
    return "/gvfs/mtp:" in str(cfg["dest"])


def find_card():
    """Keep cfg['dest'] pointing at the card: the configured path when it is mounted, else the phone's card
    over file transfer. Only for the default destination, and never mid-sync."""
    if job["state"] == "running" or not cfg.get("auto"):
        return
    before = cfg["dest"]
    if Path(cfg["dest0"]).is_dir():
        cfg["dest"] = cfg["dest0"]
        if cfg["dest"] != before:
            card_cache["mtp"] = None
        return
    base = Path(f"/run/user/{os.getuid()}/gvfs")
    try:
        for m in sorted(base.glob("mtp:*")):
            for st in sorted(m.iterdir()):
                if st.name == Path(cfg["dest0"]).name or (st / "library.json").exists():
                    cfg["dest"] = str(st)
                    if cfg["dest"] != before:
                        card_cache["mtp"] = None
                    return
    except OSError:
        pass
    cfg["dest"] = cfg["dest0"]
    if cfg["dest"] != before:
        card_cache["mtp"] = None


def _pending(add=None, drop=None):
    with card_io:
        try:
            cur = set(json.loads(PENDING.read_text()))
        except Exception:
            cur = set()
        if add:
            cur.add(add)
        if drop:
            cur.discard(drop)
        PENDING.parent.mkdir(parents=True, exist_ok=True)
        PENDING.write_text(json.dumps(sorted(cur)))
        return cur


def recover_pending():
    """A copy cut short over MTP leaves a truncated file under its final name; delete those before syncing."""
    for rel in _pending():
        f = Path(cfg["dest"]) / rel
        try:
            f.unlink(missing_ok=True)
        except OSError:
            continue
        _pending(drop=rel)


def produce(src, part, kind):
    if kind == "copy":
        shutil.copyfile(src, part)
        return
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-map", "0:a:0", "-vn",
         "-map_metadata", "0", "-c:a", "libopus", "-b:a", f"{cfg['bitrate']}k", "-vbr", "on",
         "-application", "audio", "-f", "opus", str(part)],
        capture_output=True, text=True)
    if r.returncode != 0:
        part.unlink(missing_ok=True)
        raise RuntimeError(r.stderr.strip()[-300:] or "ffmpeg failed")


def put_on_card(local, dst):
    """Copy a finished local file to the card without a .part rename (MTP can't rename reliably), one at a
    time, and check the size afterwards. A journal lets the next run clean up if we are interrupted."""
    dest = Path(cfg["dest"])
    key = str(dst.relative_to(dest))
    size = local.stat().st_size
    with card_io:
        if not dest.is_dir():               # phone locked / unplugged: don't recreate the folders on the local disk
            raise OSError("card is not mounted (phone locked or unplugged?)")
        dst.parent.mkdir(parents=True, exist_ok=True)
    _pending(add=key)
    with card_io:
        try:
            shutil.copyfile(local, dst)
            if dst.stat().st_size != size:
                raise OSError(f"size mismatch on card ({dst.stat().st_size} != {size})")
        except BaseException:
            try:
                dst.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    _pending(drop=key)
    if card_cache.get("mtp") is not None and dst.suffix.lower() in AUDIO:
        card_cache["mtp"][key] = size


def convert_one(rel):
    src = Path(cfg["src"]) / rel
    info = index[rel]
    if should_copy(info):
        dst = Path(cfg["dest"]) / rel
        kind = "copy"
    else:
        dst = (Path(cfg["dest"]) / rel).with_suffix(".opus")
        kind = "enc"
    if is_mtp() and str(dst.relative_to(cfg["dest"])) in mtp_inventory():
        return "skip"
    if not is_mtp() and dst.exists() and dst.stat().st_size > 0:
        return "skip"
    if is_mtp():
        part = STAGE / (str(dst.relative_to(cfg["dest"])) + ".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        try:
            produce(src, part, kind)
            put_on_card(part, dst)
        finally:
            part.unlink(missing_ok=True)
        return kind
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    produce(src, part, kind)
    part.rename(dst)
    return kind


def copy_covers(rels):
    """Players on Android pick up folder.jpg / cover.jpg for album art."""
    dirs = {str(Path(r).parent) for r in rels}

    def place(f, d, name):
        dst = Path(cfg["dest"]) / d / name
        if dst.exists():
            return
        if is_mtp():
            put_on_card(f, dst)
            try:
                c = json.loads(COVERCACHE.read_text()) if COVERCACHE.exists() else {}
                c[d] = name
                COVERCACHE.write_text(json.dumps(c))
            except Exception:
                pass
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dst)

    for d in dirs:
        sd = Path(cfg["src"]) / d
        try:
            ruled = cleanup.art_file(d)
            if ruled:                           # an album_art rule wins over whatever is in the folder
                place(ruled, d, "cover" + ruled.suffix.lower())
                continue
            for f in sd.iterdir():
                if f.suffix.lower() in IMG and f.stem.lower() in COVERS and f.stat().st_size < 5_000_000:
                    place(f, d, f.name)
        except OSError:
            pass


def phase(name):
    with lock:
        job["current"] = name + "…"


def run_job(files, removes=(), after=None):
    with lock:
        job.update(state="running", done=0, total=len(files), current="", errors=[], copied=0, encoded=0,
                   skipped=0, removed=0, hearts=None, plays=None)
    if not Path(cfg["dest"]).is_dir():
        with lock:
            job["errors"].append(f"{cfg['dest']} is not mounted (phone locked or unplugged?)")
            job.update(state="done", current="")
        return
    if is_mtp():
        try:
            recover_pending()
        except Exception as e:
            with lock:
                job["errors"].append(f"cleanup: {e}")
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
    phase("copying album art")
    copy_covers(files)
    card_cache["t"] = 0
    phase("merging hearts")
    try:
        h = sync_hearts()
        with lock:
            job["hearts"] = h
    except Exception as e:
        with lock:
            job["errors"].append(f"hearts: {e}")
    phase("pulling play log")
    try:
        r = plays.pull(cfg["dest"])
        with lock:
            job["plays"] = r[0] if r else 0
    except Exception as e:
        with lock:
            job["errors"].append(f"play log: {e}")
    phase("writing library.json")
    try:
        write_card_library()
    except Exception as e:
        with lock:
            job["errors"].append(f"library.json: {e}")
    phase("finishing up")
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


def mtp_inventory():
    """Over file transfer a full scan takes minutes, so keep an inventory instead: start from the library.json
    we wrote on the card, then track our own copies/removals. "rescan" forces a real scan (card_cache['mtp'] = None)."""
    inv = card_cache.get("mtp")
    if inv is None:
        try:
            j = json.loads((Path(cfg["dest"]) / "library.json").read_text())
            inv = {t["path"]: 1 for t in j.get("tracks", [])}
        except Exception:
            inv = scan_card()
        card_cache["mtp"] = inv
    return inv


def scan_card():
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
    return out


def card_files():
    """{relpath: size} for audio files on the card; cached a few seconds."""
    if is_mtp():
        return mtp_inventory()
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


LIBRARY_VERSION = 2          # 2: adds "count" and "features" (1 = files from before genres existed)


def library_doc(tracks, covers):
    """The library.json document. `count` and `features` let the app tell a stale file (card edited by hand)
    or one from an older rune-sync (no "genres" feature) without reading any music file; additive for old apps."""
    return {"version": LIBRARY_VERSION, "generated": int(time.time()), "count": len(tracks),
            "features": ["genres"], "tracks": tracks, "covers": covers}


def write_card_library():
    """Write <card>/library.json: real tags + cover names for what is on the card, for the
    Android app (so it needn't scan or guess names from folders). Paths are relative to the card root."""
    card_cache["t"] = 0
    cleanup.refresh(index)
    onsrc, rel_of = {}, {}
    for rel, info in index.items():
        onsrc.setdefault(card_path(rel), info)
        rel_of.setdefault(card_path(rel), rel)
    tracks, covers = [], {}
    dest = Path(cfg["dest"])
    try:
        seen = json.loads(COVERCACHE.read_text()) if is_mtp() else {}
    except Exception:
        seen = {}
    for cp in sorted(card_files()):
        info = onsrc.get(cp)
        t = dict((info or {}).get("tags") or {})
        fb = library._from_path(cp)
        for k in ("artist", "album", "title"):
            if not t.get(k):
                t[k] = fb[k]
        t["track"] = cleanup.track_no(rel_of.get(cp, "")) or t.get("track") or fb["track"]
        tracks.append({"path": cp, "title": t["title"], "artist": cleanup.fix(t["artist"]),
                       "albumartist": cleanup.fix(t.get("albumartist") or ""), "album": t["album"],
                       "track": t.get("track") or 0, "disc": t.get("disc") or 0,
                       "year": t.get("year") or 0, "dur": round((info or {}).get("dur") or 0)})
        g = genres.resolve(rel_of[cp], info) if info else []      # additive: older apps ignore it; absent = no genre
        if g:
            tracks[-1]["genres"] = g
        d = str(Path(cp).parent)
        if d not in covers:
            if d in seen:                       # file transfer: listing a folder costs a round trip, so remember it
                if seen[d]:
                    covers[d] = seen[d]
                continue
            try:
                for f in sorted((dest / d).iterdir()):
                    if f.suffix.lower() in IMG and f.stem.lower() in COVERS:
                        covers[d] = f.name
                        break
                if is_mtp():
                    seen[d] = covers.get(d, "")
            except OSError:
                pass
    out = dest / "library.json"
    if is_mtp():
        COVERCACHE.parent.mkdir(parents=True, exist_ok=True)
        COVERCACHE.write_text(json.dumps(seen))
    text = json.dumps(library_doc(tracks, covers), ensure_ascii=False, separators=(",", ":"))
    playlists.write_text_atomic(out, text)
    try:                                        # for re-linking play history when the card is not plugged in
        plays.LIB_CACHE.parent.mkdir(parents=True, exist_ok=True)
        plays.LIB_CACHE.write_text(text, encoding="utf-8")
    except OSError:
        pass
    return len(tracks)


def hearts_plan():
    """Three-way merge of hearts between the PC (Favorites master) and the phone (<card>/Playlists/Phone Hearts.m3u),
    using the set we ended with last time as the common base. Added on either side = added; removed on either
    side = removed. Returns a dict, or None when there is nothing to merge (no phone file and no base)."""
    norm = lambda p: unicodedata.normalize("NFC", p)
    f = Path(cfg["dest"]) / playlists.CARD_DIR / HEARTS_FILE
    try:
        base = set(json.loads(HEARTS_SEEN.read_text()))
        have_base = True
    except Exception:
        base, have_base = set(), False
    phone_lines = None
    if f.is_file():
        phone_lines = []
        for raw in playlists.parse(playlists._read(f)):
            p = posixpath.normpath(posixpath.join(playlists.CARD_DIR, raw.replace("\\", "/")))
            if not p.startswith(("..", "/")):
                phone_lines.append(norm(p))
    by_cp = {}
    for rel in index:
        by_cp.setdefault(norm(card_path(rel)), canon.get(rel, rel))
    pc = {norm(card_path(r)) for r in pl.tracks_of(playlists.FAVORITES) if r in index}
    if phone_lines is None and not have_base and not pc:
        return None
    phone = set(phone_lines) if phone_lines is not None else (set(base) if have_base else set())
    result = (base | (phone - base) | (pc - base)) - (base - phone) - (base - pc)
    oncard = {norm(c) for c in card_files()}
    keep = [c for c in (phone_lines or []) if c in result and c in oncard]
    keepset = set(keep)
    keep += sorted(c for c in result if c in oncard and c not in keepset)
    text = "#EXTM3U\n" + "".join("../" + c + "\n" for c in keep)
    old_text = playlists._read(f) if f.is_file() else None
    return {"base": base, "phone": phone, "pc": pc, "result": result, "by_cp": by_cp, "text": text,
            "phone_changed": old_text != text and (bool(keep) or old_text is not None),
            "to_pc_add": sorted(c for c in result - pc if c in by_cp), "to_pc_rm": sorted(c for c in pc - result if c in by_cp),
            "unmatched": sum(1 for c in result - pc if c not in by_cp)}


def art_pending():
    """album_art rules whose album is on the card but has no cover there yet."""
    cf = card_files()
    try:
        seen = json.loads(COVERCACHE.read_text()) if is_mtp() and COVERCACHE.exists() else {}
    except Exception:
        seen = {}
    n = 0
    for folder, img in cleanup._art.items():
        if not any(k.startswith(folder + "/") for k in cf):
            continue
        has = bool(seen.get(folder)) if is_mtp() else (Path(cfg["dest"]) / folder / ("cover" + img.suffix.lower())).exists()
        n += 0 if has else 1
    return n


def hearts_pending():
    try:
        h = hearts_plan() if Path(cfg["dest"]).is_dir() else None
    except Exception:
        return 0
    if not h:
        return 0
    return len(h["to_pc_add"]) + len(h["to_pc_rm"]) + (len(h["result"] ^ h["phone"]) if h["phone_changed"] else 0)


def sync_hearts():
    """Make PC Favorites and the phone's hearts agree (see hearts_plan). PC-only favorites whose tracks are not
    on the card stay in Favorites and reach the phone once the track is synced."""
    h = hearts_plan()
    if h is None:
        return None
    by_cp = h["by_cp"]
    if h["to_pc_add"]:
        pl.add(playlists.FAVORITES, [by_cp[c] for c in h["to_pc_add"]])
    if h["to_pc_rm"]:
        pl.remove(playlists.FAVORITES, [by_cp[c] for c in h["to_pc_rm"]])
    to_phone = len(h["result"] ^ h["phone"]) if h["phone_changed"] else 0
    if h["phone_changed"]:
        playlists.write_text_atomic(Path(cfg["dest"]) / playlists.CARD_DIR / HEARTS_FILE, h["text"])
    HEARTS_SEEN.parent.mkdir(parents=True, exist_ok=True)
    HEARTS_SEEN.write_text(json.dumps(sorted(h["result"])))
    return {"to_pc": len(h["to_pc_add"]) + len(h["to_pc_rm"]), "to_phone": to_phone, "unmatched": h["unmatched"]}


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
    find_card()
    dest_ok = Path(cfg["dest"]).is_dir()
    cf = card_files() if dest_ok else {}
    want = want_set()
    want_paths = {card_path(r) for r in want}
    on = [r for r in index if card_path(r) in cf]
    add = {card_path(r): est_size(index[canon.get(r, r)]) for r in want if card_path(r) not in cf}   # twins share one card file
    # card copies of tracks that are no longer wanted (a FLAC/ALAC pair shares one card file)
    rm = {r: cf[card_path(r)] for r in index if card_path(r) in cf and card_path(r) not in want_paths}
    return {"mounted": dest_ok, "free": free_space(), "dest": cfg["dest"], "want": sorted(want), "on": on,
            "hearts": hearts_pending() if dest_ok else 0,
            "art": art_pending() if dest_ok else 0,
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
            if card_cache.get("mtp") is not None:
                card_cache["mtp"].pop(cp, None)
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
        u = shutil.disk_usage(cfg["dest"])
        if u.total > 0:
            return u.free
    except OSError:
        pass
    try:                                    # gvfs/MTP mounts don't report statvfs; ask gio
        out = subprocess.run(["gio", "info", "-a", "filesystem::free", cfg["dest"]],
                             capture_output=True, text=True, timeout=15).stdout
        m = re.search(r"filesystem::free: (\d+)", out)
        return int(m.group(1)) if m else None
    except Exception:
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
            cleanup.refresh(index)
            self.send(json.dumps(library.library(index, canon)))
        elif u.path == "/api/check/metadata":
            self.send(json.dumps({**metacheck.report(index, cfg["src"], canon),
                                  "artists_no_genre": metacheck.artists_without_genre(index, canon),
                                  "genre_vocabulary": genres.vocabulary(), "genre_worklist": genres.worklist(index, canon)}))
        elif u.path == "/api/genres":                      # editor state: vocabulary, usage, stored album/track overrides, this artist's pin
            self.send(json.dumps({"vocabulary": genres.vocabulary(), "usage": genres.usage(index, canon), **genres.pinned(q.get("artist"))}))
        elif u.path.startswith("/api/check/") and u.path[11:] in scans.KINDS:
            self.send(json.dumps(scans.report(u.path[11:], index, canon)))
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
        elif u.path in ("/favicon.svg", "/favicon.ico", "/favicon.png"):   # logo: generated by phone-app/design/icons.py
            f = HERE / "static" / u.path[1:]
            if not f.is_file():
                return self.send("not found", "text/plain", 404)
            ct = {".svg": "image/svg+xml", ".ico": "image/x-icon", ".png": "image/png"}[f.suffix]
            self.send(f.read_bytes(), ct)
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
        if self.path.startswith("/api/genres/"):              # genre editor (#81); all of it writes only data/genres.json
            try:
                act = self.path.rsplit("/", 1)[1]
                if act == "accept":                           # {"artists": {"Name": [..]}, "albums": {"Artist/Album": [..]}, "tracks": {rel: [..]}}
                    r = genres.set_entries(data.get("artists"), data.get("albums"), data.get("tracks"), index)
                    return self.send(json.dumps({"ok": True, "n": r["artists"] + r["albums"] + r["tracks"], **r}))
                if act == "vocab":                            # {"add": "name"} or {"rename": {"from": a, "to": b}}
                    if "add" in data:
                        g = genres.vocab_add(data["add"])
                    else:
                        g = genres.vocab_rename(data["rename"]["from"], data["rename"]["to"])
                    return self.send(json.dumps({"ok": True, "genre": g, "vocabulary": genres.vocabulary()}))
                if act == "preview":                          # {"artists": [..], "albums": [..], "tracks": [..]} -> read-only tag dry run
                    ch = genres.preview(index, canon, data.get("artists") or [], set(data.get("albums") or []), set(data.get("tracks") or []))
                    return self.send(json.dumps({"n": len(ch), "files": ch[:200]}))
            except (ValueError, KeyError, TypeError) as e:
                return self.send(json.dumps({"ok": False, "error": str(e)}), code=400)
            return self.send(json.dumps({"error": "unknown"}), code=404)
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
            card_cache["mtp"] = None            # next card read does a real scan (slow over file transfer)
            COVERCACHE.unlink(missing_ok=True)
            tracker.refresh(force=True)
            return self.send("{}")
        if self.path == "/api/card/want":
            set_want(data.get("files", []), bool(data.get("on")))
            return self.send("{}")
        if self.path == "/api/card/apply":
            find_card()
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
    ap.add_argument("--write-library", action="store_true", help="only (re)write <card>/library.json and exit")
    ap.add_argument("--cleanup-report", action="store_true", help="list artist spellings that get merged, then exit")
    ap.add_argument("--check-metadata", action="store_true", help="list tracks missing title/artist/album/album artist/track/year/genre/cover, then exit")
    ap.add_argument("--field", action="append", choices=metacheck.FIELDS, help="with --check-metadata: only this field (repeatable)")
    ap.add_argument("--tracks", action="store_true", help="with --check-metadata: list every track, not just folders")
    ap.add_argument("--all", action="store_true", help="with --check-metadata: do not cut the folder lists short")
    ap.add_argument("--json", action="store_true", help="with --check-metadata: machine-readable output")
    ap.add_argument("--check", choices=sorted(scans.KINDS), help="read-only cleanup report (duplicates #69, albums #70, albumartists #71; takes --json --all --tracks), then exit")
    ap.add_argument("--artists-no-genre", action="store_true", help="with --check-metadata: artists with no genre on any track")
    ap.add_argument("--genres", action="store_true", help="genre normaliser (#77): survey of the tags and what they map to, then exit")
    ap.add_argument("--genres-worklist", nargs="?", const="", metavar="FILE", help="with --genres: artists without a genre entry + suggestions (to FILE as editable JSON)")
    ap.add_argument("--genres-accept", nargs="?", const="", metavar="FILE", help="with --genres: write artist genres into data/genres.json (from FILE, else every suggestion)")
    ap.add_argument("--genres-accept-sure", action="store_true", help="with --genres: write only the unambiguous suggestions")
    ap.add_argument("--genres-tag-json", metavar="FILE", help="with --genres: write the changes for `rune tags --from-json FILE` (dry run) to bring file tags in line")
    ap.add_argument("--sync-plays", action="store_true", help="only pull the phone's play log (Rune/plays.jsonl) into the desktop store, then exit")
    ap.add_argument("--sync-hearts", action="store_true", help="only merge hearts between the PC Favorites and the phone, then exit")
    a = ap.parse_args()
    global player, pl, tracker
    cfg.update(src=a.src, dest=a.dest, dest0=a.dest, auto=(a.dest == DEFAULT_DEST), bitrate=a.bitrate)
    playlists.direct = is_mtp
    player = library.Player(a.src)
    if not Path(a.src).is_dir():
        sys.exit(f"source not found: {a.src} (is Green Media mounted?)")
    build_index()
    tracker = spotify.Tracker(HERE / "data" / "spotify", index)
    pl = playlists.Playlists(cfg, index, card_path, card_files, tracker, lambda r: canon.get(r, r))
    threading.Thread(target=tracker.refresh, daemon=True).start()
    print(f"{len(index)} tracks", file=sys.stderr)
    if a.genres:
        return genres.cli(index, canon, a)
    if a.check:
        print(scans.cli(a.check, index, canon, a.json, a.all, a.tracks))
        return
    if a.check_metadata:
        if a.artists_no_genre:
            res = metacheck.artists_without_genre(index, canon)
            print(json.dumps(res, indent=1) if a.json else "\n".join(f"{r['artist']}  ({r['tracks']} tracks, {r['albums']} albums)" for r in res) or "every artist has a genre")
        else:
            rep = metacheck.report(index, a.src, canon)
            print(json.dumps(rep, indent=1) if a.json else metacheck.format_text(rep, a.field, a.tracks, 0 if a.all else 25))
        return
    find_card()
    if a.cleanup_report:
        for g in cleanup.rebuild(index):
            print(" | ".join(f"{n} ({c})" for n, c in sorted(g.items(), key=lambda kv: -kv[1])))
        return
    if a.sync_plays:
        print("plays:", plays.pull(a.dest) or "no play log on the card")
        return
    if a.sync_hearts:
        print("hearts:", sync_hearts())
        return
    if a.write_library:
        print(f"wrote {a.dest}/library.json ({write_card_library()} tracks)")
        subprocess.run(["sync"])
        return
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
