#!/usr/bin/env python3
"""Rune desktop (rune-sync): browse, play and pick songs for the phone in a browser, convert to Opus, copy to the phone's SD card.

Stdlib only. Needs ffmpeg + ffprobe.

    python3 rune-sync/runesync.py            # opens the music page on http://127.0.0.1:8765
    python3 rune-sync/runesync.py --src DIR --dest DIR --bitrate 128

Pick artists/albums/songs in the page and send them to a device (the phone card today). Files already on
the device are skipped, files whose tags or cover changed are updated, and one bad file never stops a send.
"""
import errno
import argparse, json, os, posixpath, re, shutil, subprocess, sys, threading, time, unicodedata, webbrowser
from urllib.parse import parse_qs, unquote, urlparse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import player as m6player
import autosync, burn, cardsafety, cleanapply, cleanup, devices, genres, importer, library, loudness, metacheck, outputs, playlists, plays, scans, sonos, spotify, wanted, websettings, wishlist, ytauto, ytfetch, ytsearch, ytweb

HERE = Path(__file__).resolve().parent
DEFAULT_SRC = "/mnt/greenmedia/music"   # fstab mount of the Green Media drive (see /mnt/gm)
DEFAULT_DEST = "/media/wr/MUSIC"
AUDIO = {".flac", ".m4a", ".mp3", ".wav", ".ogg", ".opus", ".aac", ".wma"}
COVERS = {"cover", "folder", "front", "albumart", "album"}
IMG = {".jpg", ".jpeg", ".png"}
CACHE = Path.home() / ".cache" / "rune-sync" / "index.json"
SEL = HERE / "selection.json"                                    # retired wanted list (#88): moved to LEGACY once, offered as a one-time send
LEGACY = Path.home() / ".cache" / "rune-sync" / "selection.legacy.json"
LASTSEND = Path.home() / ".cache" / "rune-sync" / "last-send.json"
HEARTS_FILE = "Phone Hearts.m3u"          # written by the Android app; never touched by the desktop copies
HEARTS_SEEN = Path.home() / ".cache" / "rune-sync" / "phone-hearts-seen.json"
COVERCACHE = Path.home() / ".cache" / "rune-sync" / "mtp-covers.json"   # album dir -> cover file name ("" = none)
STAGE = Path.home() / ".cache" / "rune-sync" / "stage"          # local scratch for file-transfer (MTP) syncs
PENDING = Path.home() / ".cache" / "rune-sync" / "mtp-pending.json"   # card files whose copy may have been cut short
card_io = threading.Lock()                                       # MTP is one pipe: only one card write at a time

cfg = {}          # src, dest, bitrate
index = {}        # rel path -> {size, dur, codec, br, sr, bits, tags}
canon = {}        # rel -> best-quality twin (same track as FLAC + ALAC etc.); itself when unique
outs = None       # outputs.Outputs: this computer (mpv) or a Sonos speaker; outs.current is the player the page drives
pl = None
tracker = None
job = {"state": "idle", "done": 0, "total": 0, "current": "", "errors": [], "failed": [], "copied": 0, "encoded": 0, "skipped": 0,
       "updated": 0, "removed": 0, "already": 0, "hearts": None, "plays": None, "device": "card", "verify": None, "safe": None, "aborted": False}
lock = threading.Lock()
IO_FAULT_LIMIT = 3     # this many card I/O errors in a row = the phone's file-transfer service has stopped answering: stop the send
fs_cache = {"v": (None, None)}   # last (total, free) of the card, shown while a send runs instead of asking the phone again
written = {}      # card path -> (expected size or None, kind) for what this run wrote; checked by verify_written()
written_sha = {}  # card path -> sha1 of what we wrote to a directly mounted card; re-read from the card to prove it arrived (#128)
watcher = None    # autosync.Watcher: notices the card and syncs it (#113); created in main()
check_lock = threading.Lock()      # one apply/undo from the checks box at a time (#92)
auto = None      # ytauto.Auto: the page's auto import (a playlist batch run through `web`, one item at a time)
web = None       # ytweb.Web: the page's YouTube import (one task at a time, background thread)
yt = None        # ytfetch.Fetcher: YouTube downloads into the staging folder (#102); created at startup
imp = {"state": "idle", "done": 0, "total": 0, "current": "", "result": None}      # import job (#84)


# ---------- indexing ----------
YT_CODECS = ("aac", "opus", "vorbis")   # what a YouTube import can be: index entries from before the "source" tag are re-probed once, only these (#106)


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


SCAN = {}         # the last library scan: at (epoch), files, added, removed since the scan before (#126)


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
        if o and "bits" in o and "genre" in (o.get("tags") or {}) and "pic" in o and (o["tags"].get("source") is not None or o.get("codec") not in YT_CODECS) and o.get("size") == st.st_size and o.get("mtime") == int(st.st_mtime):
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
    SCAN.update(at=int(time.time()), files=len(res), added=len(set(res) - set(old)), removed=len(set(old) - set(res)))


# ---------- selection ----------
def load_sel():
    """The retired wanted list, kept only so it can be sent once. First call moves selection.json out of the repo."""
    if SEL.exists() and not LEGACY.exists():
        try:
            LEGACY.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(SEL), str(LEGACY))
        except OSError:
            pass
    try:
        return json.loads(LEGACY.read_text())
    except Exception:
        return []


def selected_files(sel):
    """Library files under any of the given paths (files or folders)."""
    sel = [x.rstrip("/") for x in sel]
    out = []
    for rel in index:
        for x in sel:
            if rel == x or rel.startswith(x + "/"):
                out.append(rel)
                break
    return _dedupe(out)


def _dedupe(out):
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


def convert_one(rel, force=False):
    """Make the device's copy of one track. force = rewrite even if it is already there (tags/cover changed)."""
    src = Path(cfg["src"]) / rel
    info = index[rel]
    if should_copy(info):
        dst = Path(cfg["dest"]) / rel
        kind = "copy"
    else:
        dst = (Path(cfg["dest"]) / rel).with_suffix(".opus")
        kind = "enc"
    if not force and is_mtp() and str(dst.relative_to(cfg["dest"])) in mtp_inventory():
        return "skip"
    if not force and not is_mtp() and dst.exists() and dst.stat().st_size > 0:
        return "skip"
    if is_mtp():
        part = STAGE / (str(dst.relative_to(cfg["dest"])) + ".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        try:
            produce(src, part, kind)
            want = part.stat().st_size
            put_on_card(part, dst)
            written[str(dst.relative_to(cfg["dest"]))] = (want, kind, rel)
        finally:
            part.unlink(missing_ok=True)
        return kind
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    try:
        produce(src, part, kind)
        want = part.stat().st_size
        sha = cardsafety.sha_of(part)            # from the cache: what we meant to write, to compare with a re-read of the card
        cardsafety.fsync_file(part)              # make it reach the card now: a failing card raises here, on this file
        part.replace(dst)
        cardsafety.fsync_dir(dst.parent)
        cp = str(dst.relative_to(cfg["dest"]))
        written[cp] = (want, kind, rel)
        written_sha[cp] = sha
    finally:
        part.unlink(missing_ok=True)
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


def is_io_fault(e):
    """A card write that failed the way a stuck phone does (I/O error, or a copy that came out the wrong size),
    as opposed to one bad file."""
    if isinstance(e, OSError) and e.errno == errno.EIO:
        return True
    return isinstance(e, OSError) and "size mismatch on card" in str(e)


def finish_aborted(why=""):
    """The card stopped answering mid-send. Say so, and touch nothing else on it: no covers, playlists, hearts or
    library.json, because every extra write to a stuck card or phone can leave broken folders or a deleted library.json."""
    with lock:
        if why and not is_mtp():                 # a directly mounted card: it went read-only, vanished, or refused writes
            job["errors"].insert(0, f"The card stopped answering ({why}). Nothing else was written to the card. "
                                    "Eject it, check or replace it, then send the unsent songs again.")
        else:
            job["errors"].insert(0, f"The card stopped answering ({IO_FAULT_LIMIT} write errors in a row), so this send was stopped. "
                                    "Nothing else was written to it. Unplug and replug the phone (or restart it), then retry the unsent songs.")
        job.update(state="done", current="", safe=False, verify=None)
    card_cache["t"] = 0


def run_job(files, removes=(), after=None, rewrite=(), hearts=True, already=0, deep_verify=False):
    """Send `files` (track ids) to the card. `rewrite` = card paths to overwrite because the source changed.
    Per-file failures are collected in job['failed'] / job['errors'] and never stop the batch."""
    rewrite = set(rewrite)
    with lock:
        job.update(state="running", done=0, total=len(files), current="", errors=[], failed=[], copied=0, encoded=0,
                   skipped=0, updated=0, removed=0, hearts=None, plays=None, device="card", already=already, verify=None, safe=None, aborted=False)
    written.clear()
    written_sha.clear()
    if not Path(cfg["dest"]).is_dir():
        with lock:
            job["errors"].append(f"{cfg['dest']} is not mounted (phone locked or unplugged?)")
            job["failed"].extend(files)
            job.update(state="done", current="")
        return
    phase("checking the card")
    refuse = cardsafety.preflight(cfg["dest"], quick_test=not is_mtp(), log=lambda t: phase("testing a new card: " + t.strip()))
    if refuse:                                  # read-only, errors in the kernel log, or a failed first-use test: write nothing
        with lock:
            job["errors"].append("Not sending: " + refuse + ".")
            job["failed"].extend(files)
            job.update(state="done", current="", safe=False)
        return
    faults = {"run": 0, "stop": False, "why": ""}

    def trip(why):
        with lock:
            if not faults["stop"]:
                faults.update(stop=True, why=why)
                job["aborted"] = True
    if is_mtp():
        try:
            recover_pending()
        except Exception as e:
            with lock:
                job["errors"].append(f"cleanup: {e}")
    if removes:
        remove_from_card(removes)

    def work(rel):
        if not faults["stop"] and not is_mtp():  # a card that went read-only or vanished mid-send: stop before any more writes
            why = cardsafety.mount_problem(cfg["dest"])
            if why:
                trip(why)
        if faults["stop"]:                       # the card stopped answering: leave this one for a retry, don't touch the card
            with lock:
                job["done"] += 1
                job["failed"].append(rel)
            return
        try:
            cp = card_path(rel)
            k = convert_one(rel, force=cp in rewrite)
            if k != "skip" or cp not in devices.load_sent():     # remember what we wrote (or found) so later edits are noticed
                devices.record_sent({cp: fp_of(rel)})
            with lock:
                faults["run"] = 0
                job["done"] += 1
                job["current"] = rel
                if cp in rewrite and k != "skip":
                    job["updated"] += 1
                else:
                    job[{"copy": "copied", "enc": "encoded", "skip": "skipped"}[k]] += 1
        except Exception as e:
            with lock:
                job["done"] += 1
                job["failed"].append(rel)
                job["errors"].append(f"{rel}: {e}")
                fault = is_io_fault(e) or (isinstance(e, OSError) and e.errno in cardsafety.FAULT_ERRNOS)
                faults["run"] = faults["run"] + 1 if fault else 0
            if fault and faults["run"] >= IO_FAULT_LIMIT:
                trip(f"{IO_FAULT_LIMIT} writes in a row were refused by the card ({e.strerror or e})")

    with ThreadPoolExecutor(max(2, (os.cpu_count() or 4) - 1)) as ex:
        list(ex.map(work, files))
    if faults["stop"]:
        finish_aborted(faults["why"])
        return
    phase("copying album art")
    copy_covers(files)
    card_cache["t"] = 0
    phase("merging hearts")
    try:
        h = sync_hearts() if hearts else None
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
    phase("saving to the card")
    bad = cardsafety.flush(cfg["dest"])          # `sync -f`: fails when the card did not take the data, instead of hiding it
    if bad:
        with lock:
            job["errors"].append(f"the card did not save everything: {bad}")
    phase("checking what was copied")
    try:
        v = verify_written(deep=deep_verify)
        with lock:
            job["verify"] = v
            for b in v["bad"]:
                job["errors"].append(f"verify: {b['path']}: {b['why']}")
    except Exception as e:
        v = None
        with lock:
            job["errors"].append(f"verify: {e}")
    try:
        LASTSEND.write_text(json.dumps({"card": devices.now()}))
    except OSError:
        pass
    with lock:
        job.update(state="done", current="", safe=bool(v is not None and not v["bad"] and not job["errors"] and not job["failed"]))


def _sha(f):
    import hashlib
    h = hashlib.sha1()
    with open(f, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_written(deep=False):
    """After a send: is every file this run wrote on the card with the size we wrote? Direct card = a stat each;
    file transfer (MTP) already checked each size as it copied, so it is only re-read when `deep`. Deep also
    compares a copied file's hash with the source and checks an encoded file's length against the library."""
    dest = Path(cfg["dest"])
    snap = dict(written)

    def size_of(cp):
        try:
            return (dest / cp).stat().st_size
        except OSError:
            return None

    def deeper(cp):
        want, kind, rel = snap[cp]
        try:
            if kind == "copy":
                return "" if _sha(dest / cp) == _sha(Path(cfg["src"]) / rel) else "contents differ from the library file"
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(dest / cp)],
                               capture_output=True, text=True, timeout=60)
            got, exp = float(r.stdout.strip() or 0), float(index[rel].get("dur") or 0)
            return "" if not exp or abs(got - exp) <= 2 else f"plays {got:.0f}s, library says {exp:.0f}s"
        except Exception as e:
            return f"could not check: {e}"

    if is_mtp() and not deep:
        return {"checked": len(snap), "bad": [], "skipped": "checked per file while copying"}
    r = autosync.verify({cp: v[0] for cp, v in snap.items()}, size_of, deeper if deep else None)
    if not is_mtp():                            # sizes come from the cache; re-read from the card itself to prove the data is there
        flagged = {b["path"] for b in r["bad"]}      # already reported by the size check: don't say it twice
        exp = {cp: written_sha[cp] for cp in snap if cp in written_sha and cp not in flagged}
        r["bad"].extend(cardsafety.readback(dest, exp, deep=deep))
    return r


# ---------- card state (desired selection vs what is actually on the card) ----------
card_cache = {"t": 0.0, "files": {}}


def card_path(rel):
    """Relative path a source track occupies on the card."""
    return rel if should_copy(index[rel]) else str(Path(rel).with_suffix(".opus"))


def mtp_inventory():
    """Over file transfer a full scan takes minutes, so keep an inventory instead: start from the library.json
    we wrote on the card, then track our own copies/removals. "rescan" forces a real scan (card_cache['mtp'] = None)."""
    inv = card_cache.get("mtp")
    if inv is None and job["state"] == "running":
        return {}                               # a full scan mid-send would list every folder while we write; wait until it is done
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


def card_track_rows():
    """The library.json track rows for what is on the card right now, from the current library data (tags, rules, genres)."""
    card_cache["t"] = 0
    cleanup.refresh(index)
    onsrc, rel_of = {}, {}
    for rel, info in index.items():
        onsrc.setdefault(card_path(rel), info)
        rel_of.setdefault(card_path(rel), rel)
    tracks, lt = [], loudness.table(index, canon)      # measured loudness (rune loudness): additive per-track fields for level matching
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
        if rel_of.get(cp) in lt:
            tracks[-1].update(gain=lt[rel_of[cp]]["gain"], album_gain=lt[rel_of[cp]]["album_gain"], peak=lt[rel_of[cp]]["peak"])
        g = genres.resolve(rel_of[cp], info) if info else []      # additive: older apps ignore it; absent = no genre
        if g:
            tracks[-1]["genres"] = g
    return tracks


DRIFT_FIELDS = ("title", "artist", "albumartist", "album", "track", "disc", "year", "genres", "gain", "album_gain")


def library_drift():
    """Songs whose info on the phone (its library.json) differs from the library now: edited tags, album fixes,
    genre changes. Read-only; no audio is involved. Run 'rescan' first if files were retagged on disk."""
    try:
        old = {t["path"]: t for t in json.loads((Path(cfg["dest"]) / "library.json").read_text()).get("tracks", [])}
    except Exception:
        return {"n": 0, "missing": True, "albums": []}
    albums, n = {}, 0
    for t in card_track_rows():
        o = old.get(t["path"])
        if o is None:
            continue
        f = [k for k in DRIFT_FIELDS if (t.get(k) or ([] if k == "genres" else "")) != (o.get(k) or ([] if k == "genres" else ""))]
        if f:
            n += 1
            e = albums.setdefault(str(Path(t["path"]).parent), {"artist": t["artist"], "album": t["album"], "n": 0, "fields": set()})
            if e["artist"] != t["artist"]:
                e["artist"] = "various artists"
            e["n"] += 1
            e["fields"].update(f)
    out = sorted(({**e, "fields": sorted(e["fields"])} for e in albums.values()), key=lambda e: (e["artist"].lower(), e["album"].lower()))
    return {"n": n, "missing": False, "albums": out}


def write_card_library():
    """Write <card>/library.json: real tags + cover names for what is on the card, for the
    Android app (so it needn't scan or guess names from folders). Paths are relative to the card root."""
    tracks, covers = card_track_rows(), {}
    dest = Path(cfg["dest"])
    try:
        seen = json.loads(COVERCACHE.read_text()) if is_mtp() else {}
    except Exception:
        seen = {}
    for cp in sorted(card_files()):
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


# ---------- automatic card sync (#113) ----------
def auto_plan(rewrite=True, reserve=autosync.DEFAULT_RESERVE):
    """What an automatic sync would do right now (read-only). See autosync.plan."""
    _cov.clear()
    cf = card_files() if Path(cfg["dest"]).is_dir() else {}
    rels, seen = [], set()
    for rel in sorted(index):
        cp = card_path(rel)
        if cp in cf and cp not in seen:
            seen.add(cp)
            rels.append(canon.get(rel, rel))
    plays_n = plays.pending(cfg["dest"])
    try:
        drift_n = library_drift()["n"]
    except Exception:
        drift_n = 0
    pls = []
    for n in pl.names():
        st = pl.device_state(n)
        pls.append({"name": n, "state": st["state"],
                    "missing": [r for r in pl.tracks_of(n) if r in index and card_path(r) not in cf] if st["state"] != "none" else []})
    return autosync.plan(rels, card_path, cf, fp_of, devices.load_sent(), lambda r: est_size(index[canon.get(r, r)]), pls,
                         drift_n, hearts_pending(), plays_n, free_space(), reserve, rewrite)


def auto_run(rewrite=True, reserve=autosync.DEFAULT_RESERVE, dry=False, deep=False):
    """Bring the card in line with the computer: tags/covers of what is on it, library.json, loaded playlists (and
    the songs they gained), hearts, and the play log. Returns the plan plus, unless dry, the job's outcome.
    Never deletes anything on the card."""
    find_card()
    if job["state"] == "running" and not dry:
        raise RuntimeError("a send is already running")
    if not Path(cfg["dest"]).is_dir():
        raise RuntimeError(f"{cfg['dest']} is not mounted (phone locked or unplugged?)")
    p = auto_plan(rewrite, reserve)
    out = {"plan": p, "summary": autosync.summary(p)}
    if dry:
        return out
    names = p["playlists"] + [n for n in p["playlists_new"] if n not in p["playlists"]]

    def after():
        for n in names:
            pl.write_card(n)
    d = Path(cfg["dest"])
    try:                                    # kept copies, so "undo last sync" can put these back (never audio)
        autosync.snapshot([d / "library.json", d / playlists.CARD_DIR / HEARTS_FILE, HEARTS_SEEN, pl._file(playlists.FAVORITES)]
                          + [pl._card_file(n) for n in names], out["summary"])
    except OSError as e:
        raise RuntimeError(f"could not keep a copy for undo, so nothing was changed: {e}")
    todo = (p["changed"] if p["fits"] else []) + p["new"]
    rw = p["rewrite"] if p["fits"] else []
    run_job(todo, (), after, rw, True, 0, deep)
    out["job"] = {k: job[k] for k in ("copied", "encoded", "updated", "hearts", "plays", "errors", "failed", "verify", "safe")}
    autosync.record({"summary": out["summary"], "job": {**out["job"], "verify": {"checked": (out["job"]["verify"] or {}).get("checked"),
                     "bad": len((out["job"]["verify"] or {}).get("bad", []))}}, "dropped": len(p["dropped"])})
    return out


def _write_bytes(f, data):
    """Write one small file back onto the card (or the PC): atomic by rename, straight over the old one on MTP."""
    f = Path(f)
    f.parent.mkdir(parents=True, exist_ok=True)
    if is_mtp() and str(f).startswith(str(cfg["dest"])):
        playlists.write_direct(f, data)
        return
    tmp = f.with_name(f.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(f)


def auto_undo():
    """Undo the last automatic sync's changes to playlists, library.json and hearts. Songs it copied stay on the card."""
    if job["state"] == "running":
        raise RuntimeError("a send is already running")
    find_card()
    if not Path(cfg["dest"]).is_dir():
        raise RuntimeError(f"{cfg['dest']} is not mounted (phone locked or unplugged?)")
    r = autosync.restore(_write_bytes)
    if r is None:
        raise RuntimeError("nothing to undo")
    card_cache["t"] = 0
    autosync.record({"summary": f"undid: {r['summary']}", "undo": True})
    return r


def auto_present():
    """Is the card there right now? Re-detects an MTP phone first (find_card is a no-op mid-sync)."""
    find_card()
    return Path(cfg["dest"]).is_dir()


def auto_settings_run(dry=False):
    st = autosync.load_settings()
    return auto_run(st["rewrite"], st["reserve_mb"] * 2**20, dry, st["verify_deep"])


def card_sync_api(method, data=None):
    """GET status / POST {mode, reserve_mb, rewrite, verify_deep} to change settings, {act: now | preview | not-now}."""
    if method == "POST":
        data = data or {}
        act = data.get("act")
        if act == "now":
            if job["state"] == "running" or not watcher.go_async():
                return 409, {"error": "a sync is already running"}
        elif act == "not-now":
            watcher.decline()
        elif act == "undo":
            try:
                auto_undo()
            except (RuntimeError, OSError) as e:
                return 400, {"error": str(e)}
        elif act == "preview":
            try:
                return 200, auto_settings_run(dry=True)
            except RuntimeError as e:
                return 400, {"error": str(e)}
        else:
            autosync.save_settings({k: v for k, v in data.items() if k != "act"})
    last = autosync.last_snapshot()
    return 200, {**watcher.status(), "history": autosync.history(last=5),
                 "undo": {"ts": last[1]["ts"], "summary": last[1]["summary"]} if last else None}


# ---------- devices and sending (#88) ----------
_cov = {}                  # album dir -> cover token, for fingerprints (cleared per plan)
scanning = {"on": False}   # a slow MTP rescan is running in the background


def cover_token(d):
    if d not in _cov:
        tok = ""
        try:
            f = cleanup.art_file(d)
            if not f:
                for x in sorted((Path(cfg["src"]) / d).iterdir()):
                    if x.suffix.lower() in IMG and x.stem.lower() in COVERS:
                        f = x
                        break
            if f:
                tok = f"{f.name}:{f.stat().st_size}"
        except OSError:
            pass
        _cov[d] = tok
    return _cov[d]


def fp_of(rel):
    """Fingerprint of a track's source tags + its album cover (see devices.fingerprint)."""
    return devices.fingerprint(index[rel].get("tags"), cover_token(str(Path(rel).parent)))


def pick_files(rels):
    """Track ids the page sent -> the library files to send, one per card file (FLAC/ALAC twins collapse)."""
    return _dedupe(sorted({r for r in rels if r in index}))


def paths_of(rels):
    return {card_path(r) for r in rels if r in index}


def send_plan(rels):
    """What sending these would do on the card: new / changed / already there, net bytes, whether it fits."""
    _cov.clear()
    files = pick_files(rels)
    cf = card_files() if Path(cfg["dest"]).is_dir() else {}
    p = devices.plan_send(files, card_path, cf, fp_of, devices.load_sent(), lambda r: est_size(index[canon.get(r, r)]))
    free = free_space()
    return {**p, "free": free, "fits": free is None or p["bytes"] <= free}


def start_send(rels, after=None):
    """Plan + start a send. Returns (http code, body). Already-there tracks are skipped, never an error."""
    find_card()
    if job["state"] == "running":
        return 409, {"error": "a send is already running"}
    if not Path(cfg["dest"]).is_dir():
        return 400, {"error": f"{cfg['dest']} is not mounted (phone locked or unplugged?)"}
    p = send_plan(rels)
    if not p["fits"]:
        return 400, {"error": f"not enough room on the card: need {p['bytes'] // 10**6} MB, {p['free'] // 10**6} MB free"}
    todo = p["new"] + p["changed"]
    with lock:
        job["already"] = len(p["same"])
    if not todo and not after:
        with lock:
            job.update(state="done", done=0, total=0, current="", errors=[], failed=[], copied=0, encoded=0, skipped=0,
                       updated=0, removed=0, hearts=None, plays=None, device="card", already=len(p["same"]))
        return 200, {"total": 0, "already": len(p["same"])}
    threading.Thread(target=run_job, args=(todo, (), after, p["rewrite"], True, len(p["same"])), daemon=True).start()
    return 200, {"total": len(todo), "new": len(p["new"]), "changed": len(p["changed"]), "already": len(p["same"])}


def fs_type(path):
    try:
        return subprocess.run(["findmnt", "-no", "FSTYPE", "-T", str(path)], capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:
        return ""


def card_device():
    find_card()
    dest = cfg["dest"]
    ok = Path(dest).is_dir()
    mtp = is_mtp()
    cf = card_files() if ok and not scanning["on"] else {}
    if job["state"] == "running":           # the phone is busy with the send: don't ask it more questions (listing + writing at once is what wedges it)
        total, free = fs_cache["v"]
    else:
        total, free = fs_info() if ok else (None, None)
        fs_cache["v"] = (total, free)
    used = total - free if total and free is not None else None
    m = re.search(r"mtp:host=([^/]+)", dest)
    label = m.group(1).rsplit("_", 1)[0].replace("_", " ") if m else (Path(dest).name or dest)
    try:
        last = json.loads(LASTSEND.read_text()).get("card")
    except Exception:
        last = None
    state = "scanning" if scanning["on"] else "ready" if ok else "not found"
    return {"id": "card", "kind": "mtp" if mtp else "card", "label": label, "state": state, "mounted": ok, "path": dest,
            "fs": "mtp (file transfer)" if mtp else (fs_type(dest) if ok else ""),
            "capacity": {"total": total, "free": free, "used": used} if ok else None,
            "tracks": len(cf), "albums": len({str(Path(k).parent) for k in cf}), "can_send": ok and not scanning["on"],
            "last_send": last, "slow": mtp,
            "note": "file-transfer mode is slow: files go one at a time" if mtp else "",
            "rev": f"{state}:{len(cf)}:{free}"}


# ---------- the M6 (third-party MP3 player, see PLAN-m6.md and player.py) ----------
PLAYER_KBPS = 192


def player_root():
    return m6player.find_player_quiet()


def _player_probe(path):
    """player.plan's probe, answered from the library index (no ffprobe per selected song)."""
    i = index[str(Path(path).relative_to(cfg["src"]))]
    return i.get("tags") or {}, float(i.get("dur") or 0), i.get("codec") or "", int(i.get("br") or 0)


def player_pick(rels):
    return m6player.dedupe_twins(sorted({r for r in rels if r in index}))


def player_plan_obj(rels):
    root = player_root()
    if root is None:
        raise ValueError("the MP3 player is not mounted")
    p = m6player.plan(cfg["src"], player_pick(rels), root, m6player.load_manifest(root), PLAYER_KBPS, probe=_player_probe)
    by = {s: [t["rel"] for t in p["tracks"] if t["state"] == s] for s in ("new", "changed", "same")}
    free = p["free"]
    return p, {**by, "bytes": p["bytes"], "free": free, "rewrite": [],
               "fits": free is None or p["bytes"] <= max(0, free - m6player.RESERVE)}


def player_plan(rels):
    return player_plan_obj(rels)[1]


def start_player_send(rels, plists=None):
    """Plan + start a send to the MP3 player. Returns (http code, body); the job is the shared `job` (device 'player')."""
    root = player_root()
    if job["state"] == "running":
        return 409, {"error": "a send is already running"}
    if root is None:
        return 400, {"error": "the MP3 player is not mounted"}
    plists = plists or {}
    everything = list(rels) + [r for v in plists.values() for r in v]
    p, summ = player_plan_obj(everything)
    if not summ["fits"]:
        return 400, {"error": f"not enough room on the player: need {summ['bytes'] // 10**6} MB, {(summ['free'] or 0) // 10**6} MB free"}
    todo = len(summ["new"]) + len(summ["changed"])
    with lock:
        job.update(state="running", done=0, total=todo, current="", errors=[], failed=[], copied=0, encoded=0, skipped=0,
                   updated=0, removed=0, hearts=None, plays=None, device="player", already=len(summ["same"]))

    def work():
        try:
            m = m6player.load_manifest(root)

            def prog(t, err):
                with lock:
                    job["done"] += 1
                    job["current"] = t["rel"]
                    if err:
                        job["failed"].append(t["rel"])
                        job["errors"].append(err)
                    elif t["state"] == "changed":
                        job["updated"] += 1
                    else:
                        job["encoded"] += 1
            m6player.execute(cfg["src"], root, p, m, PLAYER_KBPS, prog)
            try:
                m6player.write_playlists(root, m, plists)
            except Exception as e:
                with lock:
                    job["errors"].append(f"playlist: {e}")
            subprocess.run(["sync"])
        except Exception as e:
            with lock:
                job["errors"].append(str(e))
        finally:
            with lock:
                job.update(state="done", current="")
    threading.Thread(target=work, daemon=True).start()
    return 200, {"total": todo, "new": len(summ["new"]), "changed": len(summ["changed"]), "already": len(summ["same"])}


def start_player_remove(paths):
    root = player_root()
    if job["state"] == "running":
        return 409, {"error": "a send is already running"}
    if root is None:
        return 400, {"error": "the MP3 player is not mounted"}
    with lock:
        job.update(state="running", done=0, total=len(paths), current="", errors=[], failed=[], copied=0, encoded=0, skipped=0,
                   updated=0, removed=0, hearts=None, plays=None, device="player", already=0)

    def work():
        try:
            n = m6player.remove_tracks(root, paths)
            subprocess.run(["sync"])
            with lock:
                job["removed"], job["done"] = n, len(paths)
        except Exception as e:
            with lock:
                job["errors"].append(str(e))
        finally:
            with lock:
                job.update(state="done", current="")
    threading.Thread(target=work, daemon=True).start()
    return 200, {"total": len(paths)}


# ---- send queue (#118): sends asked for while one is running wait their turn and start by themselves
sendq = {"items": [], "results": [], "current": None, "active": False}      # guarded by `lock`


def _queue_start(item):
    if item["id"] == "player":
        return start_player_send(item["files"], item.get("plists"))
    return start_send(item["files"], after=item.get("after"))


def _queue_wait_idle(started):
    """Block until the shared job is not running. After a start, give its thread a moment to flip it to running."""
    t0 = time.time()
    while started and job["state"] != "running" and time.time() - t0 < 5:
        time.sleep(0.05)
    while job["state"] == "running":
        time.sleep(0.3)


def _queue_drain():
    """One at a time, in order. A send that fails (or cannot start) is recorded with what was left unsent; the queue goes on."""
    while True:
        _queue_wait_idle(False)
        with lock:
            if not sendq["items"]:
                sendq["current"], sendq["active"] = None, False
                return
            item = sendq["items"].pop(0)
            sendq["current"] = item
        res = {"id": item["id"], "label": item["label"], "n": len(item["files"]), "sent": 0, "unsent": [], "errors": []}
        try:
            code, body = _queue_start(item)
            if code != 200:
                res["unsent"], res["errors"] = list(item["files"]), [body.get("error", f"could not start (HTTP {code})")]
            else:
                _queue_wait_idle(bool(body.get("total")))
                with lock:
                    res.update(sent=job["copied"] + job["encoded"] + job["updated"], unsent=list(job["failed"]), errors=list(job["errors"]))
        except Exception as e:
            res["unsent"], res["errors"] = list(item["files"]), [str(e)]
        with lock:
            sendq["results"].append(res)
            if job.get("aborted") and item["id"] == "card":        # the card stopped answering: don't feed it the rest of the queue
                rest = [i for i in sendq["items"] if i["id"] == "card"]
                sendq["items"] = [i for i in sendq["items"] if i["id"] != "card"]
                for i in rest:
                    sendq["results"].append({"id": i["id"], "label": i["label"], "n": len(i["files"]), "sent": 0, "unsent": list(i["files"]),
                                             "errors": ["not tried: the card stopped answering. Replug the phone and retry."]})


def enqueue_send(did, rels, label="", after=None, plists=None, playlist=""):
    """Start the send now if nothing is running, else queue it. Returns (http code, body).
    `playlist` names the playlist a send came from, so the page can mark that playlist as queued (#122).
    A plain file send that arrives while some of its files are already running or queued for the same device
    does not add them twice: they are dropped and counted in `skipped` (#122)."""
    rels = list(rels)
    with lock:
        busy = job["state"] == "running" or sendq["active"]
        if busy:
            skipped = 0
            if not after and not plists:
                have = _pending_files(did)
                fresh = [r for r in rels if r not in have]
                skipped, rels = len(rels) - len(fresh), fresh
                if not rels:
                    return 200, {"queued": len(sendq["items"]), "skipped": skipped}
            sendq["items"].append({"id": did, "files": rels, "label": label or did, "after": after, "plists": plists, "playlist": playlist})
            if not sendq["active"]:
                sendq["active"] = True
                threading.Thread(target=_queue_drain, daemon=True).start()
            return 200, {"queued": len(sendq["items"]), **({"skipped": skipped} if skipped else {})}
        sendq["results"] = []                                   # a fresh run: forget the last queue's summary
    item = {"id": did, "files": rels, "label": label or did, "playlist": playlist}
    code, body = _queue_start({"id": did, "files": rels, "after": after, "plists": plists})
    with lock:
        sendq["direct"] = item if code == 200 and body.get("total") else None      # what the running send holds, for queue_view
    return code, body


def _pending_files(did):
    """Files already running or waiting for device `did`. Call with `lock` held."""
    cur = sendq["current"] or (sendq.get("direct") if job["state"] == "running" else None)
    out = set(cur["files"]) if cur and cur["id"] == did else set()
    for it in sendq["items"]:
        if it["id"] == did:
            out.update(it["files"])
    return out


def queue_cancel(i):
    with lock:
        if 0 <= i < len(sendq["items"]):
            sendq["items"].pop(i)
            return True
    return False


def queue_view():
    """The queue for the page. `current` is the send running now (a queued one or one started straight away);
    `files`/`id`/`playlist` let the page mark each item as queued or sending (#122)."""
    with lock:
        if job["state"] != "running":
            sendq["direct"] = None
        cur = sendq["current"] or sendq.get("direct")
        brief = lambda it: {"label": it["label"], "n": len(it["files"]), "id": it["id"], "files": list(it["files"]), "playlist": it.get("playlist", "")}
        return {"active": sendq["active"], "current": cur and brief(cur),
                "items": [brief(it) for it in sendq["items"]], "results": list(sendq["results"])}


def player_device():
    root = player_root()
    if root is None:
        return None
    m = m6player.load_manifest(root)
    try:
        u = shutil.disk_usage(root)
        cap = {"total": u.total, "free": u.free, "used": u.total - u.free}
    except OSError:
        cap = None
    devp = [v["dev"] for v in m["files"].values()]
    return {"id": "player", "kind": "player", "label": root.name or "MP3 player", "state": "ready", "mounted": True,
            "path": str(root), "fs": fs_type(root), "capacity": cap, "tracks": len(devp),
            "albums": len({str(Path(d).parent) for d in devp}), "can_send": True, "last_send": m.get("last_send"), "slow": False,
            "note": "one-way: MP3 + tags + lyrics + playlists; no hearts or play log", "rev": f"ready:{len(devp)}:{cap and cap['free']}"}


def player_playlist_states():
    """{playlist name: {state, missing}} for the player, or {} when it is not mounted."""
    root = player_root()
    if root is None:
        return {}
    m = m6player.load_manifest(root)
    return {n: m6player.playlist_state(root, n, pl.tracks_of(n), m) for n in pl.names()}


def player_detail(d):
    root = Path(d["path"])
    v = m6player.device_view(root)
    on = set(v["on"]) | {canon.get(r, r) for r in v["on"]}
    return {**d, **v, "on": sorted(on), "drift": {"n": 0, "albums": []}, "hearts": 0, "art": 0, "legacy": 0,
            "clean": len(m6player.clean_plan(root)["files"])}


def device_list():
    out = [card_device()] + [d for d in [player_device()] if d] + devices.optical_drives()
    for d in out:
        d.setdefault("rev", d["state"])
    return out


def library_albums():
    """Every library folder as {artist, album, dir, durs}: what a disc's track lengths are compared against."""
    by = {}
    for rel in sorted(index):
        by.setdefault(str(Path(rel).parent), []).append(rel)
    out = []
    for d, rels in by.items():
        t = index[rels[0]].get("tags") or {}
        out.append({"artist": t.get("albumartist") or t.get("artist") or "", "album": t.get("album") or Path(d).name, "dir": d,
                    "durs": [float(index[r].get("dur") or 0) for r in rels]})
    return out


def disc_contents(name):
    """Track list of the audio disc in /dev/<name>, with the library albums it matches (by lengths)."""
    d = next((x for x in devices.optical_drives() if x["id"] == "disc:" + name), None)
    if d is None:
        raise ValueError("no such drive")
    if d["state"] not in ("audio cd", "mixed disc"):
        raise ValueError(f"nothing to read: {d['state']}")
    info = devices.read_disc(name)
    info["in_library"] = [{k: a[k] for k in ("artist", "album", "dir")}
                          for a in devices.match_albums([t["secs"] for t in info["tracks"]], library_albums())]
    return info


burn_job = {"state": "idle", "phase": "", "current": "", "done": 0, "total": 0, "mb": 0, "of": 0, "error": "", "simulate": False}


def burn_tracks(rels):
    """Page's ordered track ids -> [{id, title, secs, path}] (unknown ids dropped, order and repeats kept)."""
    out = []
    for r in rels:
        i = index.get(r)
        if i:
            out.append({"id": r, "title": (i.get("tags") or {}).get("title") or Path(r).stem, "secs": float(i.get("dur") or 0),
                        "path": str(Path(cfg["src"]) / r)})
    return out


def burn_plan(rels):
    p = burn.plan([{k: t[k] for k in ("id", "title", "secs")} for t in burn_tracks(rels)])
    p["note"] = "assumes an 80-minute disc; the drive's real size is checked when the burn starts"
    return p


def start_burn(data):
    """Start a burn on a blank disc. Needs confirm=true (a burn can't be undone, though a simulation can)."""
    did = data.get("id", "")
    if not re.fullmatch(r"disc:[a-z0-9]+", did):
        raise ValueError("no such drive")
    d = next((x for x in devices.optical_drives() if x["id"] == did), None)
    if d is None or d["state"] != "blank":
        raise ValueError("put a blank CD-R in the drive first")
    simulate = bool(data.get("simulate"))
    if not simulate and data.get("confirm") is not True:
        raise ValueError("a real burn needs confirmation")
    tr = burn_tracks(data.get("files", []))
    if not tr:
        raise ValueError("no tracks to burn")
    p = burn.plan([{k: t[k] for k in ("id", "title", "secs")} for t in tr])
    if not p["fits"]:
        raise ValueError(f"{p['secs'] / 60:.0f} minutes does not fit on an 80-minute disc")
    for key in ("ffmpeg", "cdrdao"):
        if not shutil.which(key):
            raise ValueError(f"{key} is not installed")
    with lock:
        if burn_job["state"] == "running":
            raise ValueError("a burn is already running")
        burn_job.update(state="running", phase="preparing", current="", done=0, total=len(tr), mb=0, of=0, error="", simulate=simulate)

    def report(**kw):
        with lock:
            burn_job.update(kw)

    def work():
        try:
            burn.run_burn(d["path"], tr, data.get("title") or "", data.get("performer") or "", simulate, report)
            report(state="done")
        except Exception as e:
            report(state="error", error=str(e))
    threading.Thread(target=work, daemon=True).start()
    return {"total": len(tr), "simulate": simulate}


def device_detail(did):
    """The pane's full view of one device: summary + what is on it + pending extras."""
    d = next((x for x in device_list() if x["id"] == did), None)
    if d is None:
        return None
    if did == "player":
        return player_detail(d)
    if did != "card":
        return {**d, "on": [], "contents": []}
    cf = card_files() if d["mounted"] and not scanning["on"] else {}
    by_cp = {}
    for r in index:
        by_cp.setdefault(card_path(r), r)
    contents = [{"p": cp, "b": (sz if sz > 1 else est_size(index[by_cp[cp]]) if cp in by_cp else 0), "r": by_cp.get(cp)} for cp, sz in sorted(cf.items())]
    legacy = len(pick_files(selected_files(load_sel()))) if (SEL.exists() or LEGACY.exists()) else 0
    drift = library_drift() if d["mounted"] and not job["state"] == "running" else {"n": 0, "albums": []}
    return {**d, "on": [r for r in index if card_path(r) in cf], "contents": contents, "drift": drift,
            "hearts": hearts_pending() if d["mounted"] else 0, "art": art_pending() if d["mounted"] else 0, "legacy": legacy}


def remove_from_card(paths):
    """Delete card copies only (never the source). Cleans up folders left with no audio."""
    dest = Path(cfg["dest"]).resolve()
    dirs, gone = set(), []
    for cp in paths:
        f = (dest / cp).resolve()
        if dest not in f.parents or not f.is_file():
            continue
        try:
            f.unlink()
            if card_cache.get("mtp") is not None:
                card_cache["mtp"].pop(cp, None)
            gone.append(cp)
            dirs.add(f.parent)
            with lock:
                job["removed"] += 1
        except OSError as e:
            with lock:
                job["errors"].append(f"{cp}: {e}")
    devices.record_sent({}, drop=gone)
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


def device_rescan():
    """Real card scan in the background (minutes over MTP); the pane shows 'scanning' meanwhile."""
    def go():
        try:
            card_cache["t"] = 0
            card_cache["mtp"] = None
            COVERCACHE.unlink(missing_ok=True)
            card_files()
        finally:
            scanning["on"] = False
    scanning["on"] = True
    threading.Thread(target=go, daemon=True).start()


def device_action(did, act):
    if did == "player":
        d = player_device()
        if d is None:
            raise ValueError("the MP3 player is not mounted")
        if act == "open":
            subprocess.Popen(["xdg-open", d["path"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {}
        if act == "rescan":                       # nothing to rescan: the manifest on the player is the inventory
            return {}
        if act == "eject":
            subprocess.run(["sync"])
            r = subprocess.run(["gio", "mount", "-e", d["path"]], capture_output=True, text=True, timeout=60)
            if r.returncode:
                raise ValueError((r.stderr or r.stdout).strip() or "could not eject")
            return {}
        if act == "clean":                        # test-pack and factory demo files; never the firmware's index
            if job["state"] == "running":
                raise ValueError("a send is already running")
            return {"removed": len(m6player.clean(d["path"], True, out=lambda *_: None)["files"])}
        raise ValueError(f"unknown action: {act}")
    if did == "card":
        if act == "hearts":
            if not Path(cfg["dest"]).is_dir():
                raise ValueError("card is not mounted")
            if not is_mtp() and cardsafety.mount_problem(cfg["dest"]):
                raise ValueError(cardsafety.mount_problem(cfg["dest"]))
            return {"hearts": sync_hearts()}
        if act == "rescan":
            device_rescan()
            return {}
        if act == "library":                       # push newer tags/genres to the phone's library.json; no audio is sent
            if not Path(cfg["dest"]).is_dir():
                raise ValueError("card is not mounted")
            if not is_mtp() and cardsafety.mount_problem(cfg["dest"]):
                raise ValueError(cardsafety.mount_problem(cfg["dest"]))
            return {"songs": write_card_library()}
        if act == "eject":
            if job["state"] == "running":
                raise ValueError("a send is still running: wait for it to finish before ejecting")
            r = cardsafety.eject(cfg["dest"])
            if not r["ok"]:
                raise ValueError(r["message"])
            return {"message": r["message"]}
        if act == "open":
            subprocess.Popen(["xdg-open", cfg["dest"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {}
    elif did.startswith("disc:") and re.fullmatch(r"disc:[a-z0-9]+", did):
        if act == "eject":
            r = subprocess.run(["eject", "/dev/" + did[5:]], capture_output=True, text=True, timeout=30)
            if r.returncode:
                raise ValueError((r.stderr or r.stdout).strip() or "could not eject")
            return {}
    raise ValueError(f"unknown action: {act}")


# ---------- web ----------
def track_meta(rel):
    """What a speaker shows for a track (title/artist/album/length), from the index."""
    i = index.get(rel) or {}
    t = i.get("tags") or {}
    return {"title": t.get("title"), "artist": t.get("artist") or t.get("albumartist"), "album": t.get("album"), "dur": i.get("dur")}


def fs_info():
    """(total, free) bytes of the device, or None for what is unknown."""
    try:
        u = shutil.disk_usage(cfg["dest"])
        if u.total > 0:
            return u.total, u.free
    except OSError:
        pass
    try:                                    # gvfs/MTP mounts don't report statvfs; ask gio
        out = subprocess.run(["gio", "info", "-a", "filesystem::free,filesystem::size", cfg["dest"]],
                             capture_output=True, text=True, timeout=15).stdout
        f, t = re.search(r"filesystem::free: (\d+)", out), re.search(r"filesystem::size: (\d+)", out)
        return (int(t.group(1)) if t else None), (int(f.group(1)) if f else None)
    except Exception:
        return None, None


def free_space():
    return fs_info()[1]


def yt_api(method, path, data=None):
    """YouTube fetch endpoints (#102) -> (http code, json-able). GET /api/yt/status | /api/yt/deps;
    POST /api/yt/start {url} | /api/yt/retry | /api/yt/cancel. Thin: ytfetch.Fetcher does the work.
    POST /api/yt/find (#109, read-only, blocks while yt-dlp searches): {artist, title, length?, album?} for a song, or {artist, album, release?}
    for an album -> ytsearch.find_links(): ranked suggestions + a `fallback` hint; nothing is downloaded or imported."""
    if yt is None:
        return 503, {"error": "YouTube fetch is not available"}
    try:
        if method == "GET" and path == "/api/yt/status":
            return 200, yt.status()
        if method == "GET" and path == "/api/yt/deps":
            return 200, ytfetch.check_deps()
        if method == "POST" and path == "/api/yt/start":
            url = str((data or {}).get("url") or "").strip()
            if not re.match(r"https?://", url):
                return 400, {"error": "give a full http(s) YouTube video or playlist URL"}
            deps = ytfetch.check_deps()
            if not deps["ok"]:
                return 400, {"error": "; ".join(deps["problems"]), "hint": deps["hint"]}
            return 200, {"id": yt.start(url), "deps": deps}
        if method == "POST" and path == "/api/yt/find":
            d = data or {}
            artist, title, album = (str(d.get(k) or "").strip() for k in ("artist", "title", "album"))
            if not artist or not (title or album):
                return 400, {"error": "give artist and a title (song) or an album"}
            deps = ytfetch.check_deps()
            if not deps["ok"]:
                return 400, {"error": "; ".join(deps["problems"]), "hint": deps["hint"]}
            if title:
                try:
                    length = float(d["length"]) if d.get("length") not in (None, "") else None
                except (TypeError, ValueError):
                    return 400, {"error": "length is seconds"}
                target = ytsearch.recording(artist, title, length, album)
            else:
                import ytalbum
                rel, _ = ytalbum.find_release(artist, album, release=str(d.get("release") or "").strip() or None)
                if not rel:
                    return 404, {"error": f"MusicBrainz has no release {album!r} by {artist!r}"}
                target = ytsearch.release(rel["artist"], rel["title"], rel["tracks"])
            return 200, ytsearch.find_links(target, int(d.get("n") or 4))
        if method == "POST" and path == "/api/yt/retry":
            yt.retry()
            return 200, yt.status()
        if method == "POST" and path == "/api/yt/cancel":
            yt.cancel()
            return 200, yt.status()
    except RuntimeError as e:
        return 409, {"error": str(e)}
    except Exception as e:                 # MusicBrainz down (503) etc.: the page shows the message and offers paste-a-link
        if path != "/api/yt/find":
            raise
        return 502, {"error": str(e)}
    return 404, {"error": "no such endpoint"}


def _after_import():
    """A file was filed or taken out again: pick it up and refresh the to-buy report's view of the library."""
    build_index()
    if tracker:
        tracker.refresh(force=True)


def wishlist_api(method, path, d):
    """The wishlist (#110) -> (http code, json-able). GET /api/wishlist: the to-buy report (playlist songs missing from the library + hand-added items)
    and the playlist placements are written back to data/wishlist.json as a side effect.
    POST /api/wishlist/add {artist, album?, year?, rg?, tracks: [title]}: an album (all its tracks) or a song (one track) | /remove {id, title?}"""
    if tracker is None:
        return 503, {"error": "not ready"}
    store = Path(tracker.dir).parent / "wishlist.json"
    try:
        if method == "GET":
            return 200, wanted.report(index, canon, tracker=tracker, store=store, remember=tracker.ready)
        if path == "/api/wishlist/add":
            tracks = [str(t) for t in (d.get("tracks") or [])]
            ent = wishlist.add(str(d.get("artist") or ""), str(d.get("album") or ""), tracks, str(d.get("year") or ""), str(d.get("rg") or ""), store)
            return 200, {"ok": True, "id": ent["id"]}
        if path == "/api/wishlist/remove":
            return 200, {"ok": wishlist.remove(str(d.get("id") or ""), d.get("title") or None, store)}
    except ValueError as e:
        return 400, {"error": str(e)}
    return 404, {"error": "no such endpoint"}


def auto_api(method, path, d):
    """Auto import of a playlist (#112) -> (http code, json-able). The checklist is the one confirmation: nothing is searched or downloaded before start.
    POST /api/yt/auto/plan {playlist}: the missing songs/albums as a checklist (read-only) + whether yt-dlp/deno/ffmpeg are fine
    POST /api/yt/auto/start {playlist, ids: [ticked item ids]}: the items are derived again here from the wishlist, only their ids come from the page
    GET  /api/yt/auto/status (poll) | POST /api/yt/auto/cancel (after the current item) | resume | retry (failed items only) | undo | dismiss"""
    if auto is None or tracker is None:
        return 503, {"error": "not ready"}
    try:
        if method == "GET":
            return 200, auto.status()
        act = path.rsplit("/", 1)[1]
        if act in ("plan", "start"):
            name = str(d.get("playlist") or "")
            rep = wanted.report(index, canon, tracker=tracker, store=Path(tracker.dir).parent / "wishlist.json")
            if name not in ytauto.playlist_names(rep):
                return 404, {"error": f"no playlist {name!r} with missing songs"}
            p = ytauto.plan_items(rep, name)
            if act == "plan":
                return 200, {**p, "deps": ytfetch.check_deps()}
            return 200, auto.start(name, p["items"], [str(i) for i in d.get("ids") or []])
        if act in ("cancel", "resume", "undo", "dismiss"):
            return 200, getattr(auto, act)()
        if act == "retry":
            return 200, auto.retry_failed()
    except RuntimeError as e:
        return 409, {"error": str(e)}
    except ytauto.AutoError as e:
        return 400, {"error": str(e)}
    return 404, {"error": "no such endpoint"}


def web_api(method, path, d):
    """Page endpoints for the YouTube import (#105) -> (http code, json-able). Thin: ytweb.Web holds the task, the other modules do the work.
    GET  /api/find/artists?q= | /api/find/discography?mbid=&name=&types=a,b | /api/find/release?rg=&release=   (MusicBrainz + ownership, read-only)
    POST /api/yt/resolve {artist, title?, album?, release?}: MusicBrainz releases for the picker (song if title, else album)
    GET  /api/yt/task: the running / reviewed / finished import (poll);  POST /api/yt/import/song | album {...}  start (needs deps ok)
    POST /api/yt/import/replan {release?, edits?, mapping?, kind?} | confirm | retry | cancel | dismiss | undo"""
    if web is None:
        return 503, {"error": "YouTube import is not available"}
    try:
        if method == "GET":
            if path == "/api/yt/task":
                return 200, web.status()
            if path == "/api/find/artists":
                return 200, web.artists(d.get("q", ""))
            if path == "/api/find/discography":
                return 200, web.discography(d.get("mbid", ""), d.get("name", ""), [t for t in d.get("types", "").split(",") if t] or None)
            if path == "/api/find/release":
                return 200, web.release_tracks(d.get("rg", ""), d.get("release") or None)
        elif path == "/api/yt/resolve":
            s = lambda k: str(d.get(k) or "").strip()
            if s("title"):
                return 200, web.resolve_song(s("artist"), s("title"), s("album"))
            return 200, web.resolve_album(s("artist"), s("album"), s("release"))
        elif path.startswith("/api/yt/import/"):
            act = path.rsplit("/", 1)[1]
            if act in ("song", "album"):
                if auto is not None and auto.active():
                    return 409, {"error": "an auto import is running: wait for it or stop it first"}
                deps = ytfetch.check_deps()
                if not deps["ok"]:
                    return 400, {"error": "; ".join(deps["problems"]), "hint": deps["hint"]}
                s = lambda k: str(d.get(k) or "").strip()
                urls = [u.strip() for u in (d.get("urls") or [s("url")]) if str(u).strip()]
                if not urls or not all(re.match(r"https?://", u) for u in urls):
                    return 400, {"error": "give a full http(s) YouTube link (a video for a song, a playlist for an album)"}
                if act == "song":
                    return 200, web.start_song(urls[0], s("artist"), s("title"), s("album"), s("release"), d.get("edits"))
                return 200, web.start_album(urls, s("artist"), s("album"), s("release"), d.get("mapping"), d.get("kind") or None)
            if act == "replan":
                return 200, web.replan(d.get("release"), d.get("edits"), d.get("mapping"), d.get("kind") if "kind" in d else None)
            if act in ("confirm", "retry", "cancel", "dismiss", "undo"):
                return 200, getattr(web, act)()
    except RuntimeError as e:
        return 409, {"error": str(e)}
    except ytweb.YtImportError as e:
        return 400, {"error": str(e)}
    except Exception as e:                 # MusicBrainz down (503 after its retries) etc.: the page shows the message and lets the user retry
        return 502, {"error": str(e)}
    return 404, {"error": "no such endpoint"}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json", code=200):
        b = body if isinstance(body, bytes) else body.encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        except (BrokenPipeError, ConnectionResetError):
            pass                                # the page reloaded or gave up waiting; nothing to tell it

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
        elif u.path == "/api/check/batches":               # page-applied tag batches, newest first (undo list)
            self.send(json.dumps({"batches": cleanapply.tag_batches()}))
        elif u.path.startswith("/api/check/") and u.path[11:] in scans.KINDS:
            self.send(json.dumps(scans.report(u.path[11:], index, canon)))
        elif u.path == "/art":
            f = library.find_art(cfg["src"], q.get("dir", ""))
            if not f:
                return self.send("no art", "text/plain", 404)
            ct = {".png": "image/png", ".webp": "image/webp"}.get(f.suffix.lower(), "image/jpeg")
            self.send(f.read_bytes(), ct)
        elif u.path == "/api/playlists":
            ps = player_playlist_states()
            lists = pl.summary()
            for l in lists:
                l["player"] = ps.get(l["name"]) or ({"state": "none", "missing": 0} if ps or player_root() else None)
            self.send(json.dumps({"lists": lists, "favs": pl.tracks_of(playlists.FAVORITES)}))
        elif u.path == "/api/playlist":
            try:
                self.send(json.dumps(pl.view(q.get("name", ""))))
            except ValueError as e:
                self.send(json.dumps({"error": str(e)}), code=400)
        elif u.path == "/api/cardsync":      # automatic card sync (#113): watcher state, settings, last syncs
            code, body = card_sync_api("GET")
            self.send(json.dumps(body), code=code)
        elif u.path == "/api/devices":       # light list for polling; ?refresh=1 (the pane's button) re-detects first
            if q.get("refresh"):
                card_cache["t"] = 0
            self.send(json.dumps({"devices": device_list(), "busy": job["state"] == "running" or sendq["active"]}))
        elif u.path == "/api/device":        # the pane's full view of one device
            d = device_detail(q.get("id", ""))
            self.send(json.dumps(d if d else {"error": "no such device"}), code=200 if d else 404)
        elif u.path in ("/api/yt/status", "/api/yt/deps"):
            code, body = yt_api("GET", u.path)
            self.send(json.dumps(body), code=code)
        elif u.path == "/api/wishlist":
            code, body = wishlist_api("GET", u.path, q)
            self.send(json.dumps(body), code=code)
        elif u.path == "/api/yt/auto/status":
            code, body = auto_api("GET", u.path, q)
            return self.send(json.dumps(body), code=code)
        elif u.path in ("/api/yt/task", "/api/find/artists", "/api/find/discography", "/api/find/release"):
            code, body = web_api("GET", u.path, q)
            self.send(json.dumps(body), code=code)
        elif u.path == "/api/outputs":
            self.send(json.dumps(outs.listing()))
        elif u.path == "/api/device/burn":    # live burn status (#83)
            with lock:
                self.send(json.dumps(dict(burn_job)))
        elif u.path == "/api/device/disc":   # audio disc in a drive: track list + whether the library already has it (#83)
            did = q.get("id", "")
            if not re.fullmatch(r"disc:[a-z0-9]+", did):
                return self.send(json.dumps({"error": "no such drive"}), code=404)
            try:
                self.send(json.dumps(disc_contents(did[5:])))
            except ValueError as e:
                self.send(json.dumps({"error": str(e)}), code=400)
        elif u.path == "/api/player":
            try:
                self.send(json.dumps({**outs.current.status(), "out": outs.active, "volmax": outs.volmax()}))
            except Exception as e:
                self.send(json.dumps({"error": str(e)}), code=500)
        elif u.path == "/api/queue":
            p = outs.current
            self.send(json.dumps({"qver": p.qver, "queue": p.queue}))
        elif u.path == "/api/settings":                    # the web page's own settings: theme (#126)
            self.send(json.dumps(websettings.load()))
        elif u.path == "/api/library/info":                # where the library is and when it was last scanned (#126)
            scan = dict(SCAN) if SCAN else {"at": int(CACHE.stat().st_mtime) if CACHE.exists() else None, "files": len(index), "added": None, "removed": None}
            self.send(json.dumps({"src": str(cfg["src"]), "tracks": len(index), "scan": scan}))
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
        elif u.path == "/api/import/progress":
            self.send(json.dumps(imp))
        elif self.path == "/api/progress":
            with lock:
                body = dict(job)
            body["queue"] = queue_view()
            self.send(json.dumps(body))
        else:
            self.send("not found", "text/plain", 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(n) or b"{}")
        if self.path.startswith("/api/import/"):              # import new music (#84): scan = read-only; apply rescans, then copies/moves
            act = self.path.rsplit("/", 1)[1]
            raw = str(data.get("path") or "").strip().strip("\"'")
            src = os.path.expandvars(os.path.expanduser(raw)) if raw else ""     # the page sends the text as typed: ~ and $HOME need expanding here
            if not src or not Path(src).exists():
                return self.send(json.dumps({"error": f"not found: {src or '(no path given)'}" + (f" (typed {raw})" if raw and raw != src else "")}), code=400)
            if Path(src).resolve() == Path(cfg["src"]).resolve() or Path(cfg["src"]).resolve() in Path(src).resolve().parents:
                return self.send(json.dumps({"error": "that folder is already inside the library"}), code=400)
            if act == "scan":
                return self.send(json.dumps(importer.scan(src, importer.Known(index, canon, cfg["src"]))))
            if act == "apply":
                with lock:
                    if imp["state"] == "running":
                        return self.send(json.dumps({"error": "an import is already running"}), code=409)
                    imp.update(state="running", done=0, total=0, current="", result=None)
                plan = importer.scan(src, importer.Known(index, canon, cfg["src"]))
                keys = set(data.get("albums") or []) or None
                skip = data.get("skip") or {}                      # {album key: [src paths to leave out]}
                for a in plan["albums"]:
                    for t in a["tracks"]:
                        if t["src"] in (skip.get(a["key"]) or []):
                            t["status"] = "left out"

                def run():
                    def prog(n, tot, d):
                        imp.update(done=n, total=tot, current=d)
                    try:
                        r = importer.apply(plan, cfg["src"], albums=keys, move=bool(data.get("move", True)), allow_partial=bool(data.get("allow_partial")), progress=prog)
                        if r["done"]:
                            build_index()
                        imp.update(state="done", result=r)
                    except Exception as e:
                        imp.update(state="done", result={"batch": "", "done": 0, "skipped": 0, "errors": [{"src": src, "dest": "", "error": str(e)}]})
                threading.Thread(target=run, daemon=True).start()
                return self.send(json.dumps({"started": True}))
            return self.send(json.dumps({"error": "unknown"}), code=404)
        if self.path.startswith("/api/check/"):               # apply / skip / undo for the checks' suggestions (#92): revalidated against a fresh scan
            act = self.path[len("/api/check/"):]
            try:
                with check_lock:
                    if act == "apply/titles":                 # {"items": [{"key", "value"}]}
                        r = cleanapply.apply_titles(data.get("items") or [], index, canon, cfg["src"])
                    elif act == "apply/tracknumbers":         # {"where": album folder, "confirm": bool}
                        r = cleanapply.apply_tracknumbers(str(data.get("where", "")), bool(data.get("confirm")), index, canon, cfg["src"])
                    elif act == "apply/rules":                # {"key"}: remove one stale rule from cleanup.json
                        r = cleanapply.remove_rule(str(data.get("key", "")), index, canon)
                        cleanup.rebuild(index)
                    elif act == "dismiss":                    # {"kind", "keys": [..]}
                        return self.send(json.dumps({"ok": True, **cleanapply.dismiss(str(data.get("kind")), [str(k) for k in data.get("keys") or []], index, canon)}))
                    elif act == "restore":                    # {"kind"}: bring the skipped suggestions back
                        return self.send(json.dumps({"ok": True, **cleanapply.restore(str(data.get("kind")))}))
                    elif act == "undo":                       # {"batch"}
                        r = cleanapply.undo(str(data.get("batch", "")), cfg["src"])
                    else:
                        return self.send(json.dumps({"error": "unknown"}), code=404)
                    if act.startswith("apply/") and act != "apply/rules" or act == "undo":
                        build_index()                         # the library shows the new tags
                return self.send(json.dumps({"ok": True, **r, "batches": cleanapply.tag_batches()}))
            except (cleanapply.ApplyError, KeyError, TypeError, ValueError) as e:
                return self.send(json.dumps({"ok": False, "error": str(e)}), code=400)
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
        if self.path == "/api/output":                      # pick where the sound comes out: this computer or a speaker
            try:
                outs.select(str(data.get("id", "")))
                return self.send(json.dumps(outs.listing()))
            except ValueError as e:
                return self.send(json.dumps({"error": str(e)}), code=400)
            except Exception as e:
                return self.send(json.dumps({"error": f"could not reach that speaker: {e}"}), code=502)
        if self.path.startswith("/api/player/"):
            try:
                player = outs.current
                act = self.path.rsplit("/", 1)[1]
                if act == "play":
                    player.play(data["files"], int(data.get("start", 0)))
                elif act == "enqueue":
                    player.enqueue(data["files"], bool(data.get("next")))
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
                elif act == "device" and data.get("id") == "player":
                    root = player_root()
                    if root is None:
                        return self.send(json.dumps({"error": "the MP3 player is not mounted"}), code=400)
                    if not data.get("on"):
                        m6player.remove_playlist(root, name)
                    else:
                        code, body = enqueue_send("player", pl.tracks_of(name), f"playlist {name} → MP3 player", plists={name: pl.tracks_of(name)}, playlist=name)
                        if code != 200:
                            return self.send(json.dumps(body), code=code)
                elif act == "device":
                    if not data.get("on"):
                        pl.remove_card(name)
                    else:
                        if not Path(cfg["dest"]).is_dir():
                            return self.send(json.dumps({"error": f"{cfg['dest']} is not mounted"}), code=400)
                        code, body = enqueue_send("card", pl.tracks_of(name), f"playlist {name} → card", after=lambda: pl.write_card(name), playlist=name)
                        if code != 200:
                            return self.send(json.dumps(body), code=code)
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
        if self.path in ("/api/wishlist/add", "/api/wishlist/remove"):
            code, body = wishlist_api("POST", self.path, data)
            return self.send(json.dumps(body), code=code)
        if self.path.startswith("/api/yt/auto/"):
            code, body = auto_api("POST", self.path, data)
            return self.send(json.dumps(body), code=code)
        if self.path.startswith("/api/yt/") and (self.path == "/api/yt/resolve" or self.path.startswith("/api/yt/import/")):
            code, body = web_api("POST", self.path, data)
            return self.send(json.dumps(body), code=code)
        if self.path.startswith("/api/yt/"):
            code, body = yt_api("POST", self.path, data)
            return self.send(json.dumps(body), code=code)
        if self.path == "/api/rescan":     # pick up newly bought files, then recheck the Spotify lists
            build_index()
            tracker.refresh(force=True)           # the library only; a device rescan is in the device pane
            return self.send(json.dumps({"scan": dict(SCAN), "tracks": len(index)}))
        if self.path == "/api/settings":           # {theme} and/or {checks_run}
            cur, err = websettings.save(data)
            return self.send(json.dumps({"error": err} if err else cur), code=400 if err else 200)
        if self.path in ("/api/device/burn/plan", "/api/device/burn/start"):      # burn pane (#83)
            try:
                if self.path.endswith("plan"):
                    return self.send(json.dumps(burn_plan(data.get("files", []))))
                return self.send(json.dumps(start_burn(data)))
            except ValueError as e:
                return self.send(json.dumps({"error": str(e)}), code=400)
        if self.path == "/api/cardsync":
            code, body = card_sync_api("POST", data)
            return self.send(json.dumps(body), code=code)
        if self.path.startswith("/api/device/"):             # send / plan / remove / action / legacy (#88)
            act = self.path.rsplit("/", 1)[1]
            did = data.get("id", "card")
            try:
                if did == "player" and act in ("plan", "send", "remove"):
                    if act == "plan":
                        return self.send(json.dumps(player_plan(data.get("files", []))))
                    if act == "send":
                        code, body = enqueue_send("player", data.get("files", []), "MP3 player")
                    else:
                        code, body = start_player_remove(data.get("paths", []))
                    return self.send(json.dumps(body), code=code)
                if act == "unqueue":
                    return self.send(json.dumps({"ok": queue_cancel(int(data.get("index", -1)))}))
                if did != "card" and act in ("send", "plan", "remove", "legacy"):
                    return self.send(json.dumps({"error": "this device can't be sent to yet"}), code=400)
                if act == "plan":
                    return self.send(json.dumps(send_plan(data.get("files", []))))
                if act == "send":
                    code, body = enqueue_send("card", data.get("files", []), "card")
                    return self.send(json.dumps(body), code=code)
                if act == "remove":
                    find_card()
                    if job["state"] == "running":
                        return self.send(json.dumps({"error": "a send is already running"}), code=409)
                    if not Path(cfg["dest"]).is_dir():
                        return self.send(json.dumps({"error": f"{cfg['dest']} is not mounted"}), code=400)
                    paths = sorted(set(data.get("paths", [])) | paths_of(data.get("files", [])))
                    threading.Thread(target=run_job, args=([], paths, None, (), False), daemon=True).start()
                    return self.send(json.dumps({"total": len(paths)}))
                if act == "legacy":                          # the retired wanted list: send it once, or drop it
                    files = selected_files(load_sel())
                    if data.get("act") == "send":
                        code, body = enqueue_send("card", files, "old wanted list → card")
                        if code != 200:
                            return self.send(json.dumps(body), code=code)
                    LEGACY.unlink(missing_ok=True)
                    return self.send("{}")
                return self.send(json.dumps(device_action(did, data.get("action", act))))
            except ValueError as e:
                return self.send(json.dumps({"error": str(e)}), code=400)
        self.send("not found", "text/plain", 404)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=DEFAULT_SRC)
    ap.add_argument("--dest", default=DEFAULT_DEST)
    ap.add_argument("--bitrate", type=int, default=128, help="Opus kbps (default 128)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--write-library", action="store_true", help="only (re)write <card>/library.json and exit")
    ap.add_argument("--cleanup-report", action="store_true", help="list artist spellings that get merged, then exit")
    ap.add_argument("--check-metadata", action="store_true", help="list tracks missing title/artist/album/album artist/track/year/genre/cover, then exit")
    ap.add_argument("--field", action="append", choices=metacheck.FIELDS, help="with --check-metadata: only this field (repeatable)")
    ap.add_argument("--tracks", action="store_true", help="with --check-metadata: list every track, not just folders")
    ap.add_argument("--all", action="store_true", help="with --check-metadata: do not cut the folder lists short")
    ap.add_argument("--json", action="store_true", help="with --check-metadata: machine-readable output")
    ap.add_argument("--check", choices=sorted(scans.KINDS) + ["all"], help="read-only library check (duplicates, albums, albumartists, titles, tracknumbers, names, rules, covers, integrity, loudness, orphans; 'all' runs every one; takes --json --all --tracks), then exit")
    ap.add_argument("--deep", action="store_true", help="with --check integrity: decode every file with ffmpeg (minutes; cached, resumable)")
    ap.add_argument("--loudness-scan", action="store_true", help="measure loudness (ReplayGain) of every track not measured yet (about 1 s each; cached, resumable), then exit")
    ap.add_argument("--jobs", type=int, default=4, help="with --deep / --loudness-scan: files processed in parallel (default 4)")
    ap.add_argument("--artists-no-genre", action="store_true", help="with --check-metadata: artists with no genre on any track")
    ap.add_argument("--genres", action="store_true", help="genre normaliser (#77): survey of the tags and what they map to, then exit")
    ap.add_argument("--genres-worklist", nargs="?", const="", metavar="FILE", help="with --genres: artists without a genre entry + suggestions (to FILE as editable JSON)")
    ap.add_argument("--genres-accept", nargs="?", const="", metavar="FILE", help="with --genres: write artist genres into data/genres.json (from FILE, else every suggestion)")
    ap.add_argument("--genres-accept-sure", action="store_true", help="with --genres: write only the unambiguous suggestions")
    ap.add_argument("--genres-tag-json", metavar="FILE", help="with --genres: write the changes for `rune tags --from-json FILE` (dry run) to bring file tags in line")
    ap.add_argument("--yt-auto", metavar="PLAYLIST", help="auto YouTube import of a playlist's missing songs/albums (#112): show the checklist, ask once, run unattended")
    ap.add_argument("--dry-run", action="store_true", help="with --yt-auto or --auto-sync: only print what would happen")
    ap.add_argument("--yes", action="store_true", help="with --yt-auto: skip the confirmation question")
    ap.add_argument("--fix-covers", action="store_true", help="find missing album covers on MusicBrainz / Cover Art Archive; dry run unless --apply (rune-sync/coverfix.py)")
    ap.add_argument("--undo-covers", action="store_true", help="remove the covers the last --fix-covers --apply wrote (dry run unless --apply)")
    ap.add_argument("--extract-embedded", action="store_true", help="with --fix-covers: save the picture embedded in the tracks as cover.jpg for albums that have no folder image")
    ap.add_argument("--apply", action="store_true", help="with --fix-covers / --undo-covers: really write / remove")
    ap.add_argument("--lowres", action="store_true", help="with --fix-covers: also look for better covers for low-resolution ones")
    ap.add_argument("--sync-plays", action="store_true", help="only pull the phone's play log (Rune/plays.jsonl) into the desktop store, then exit")
    ap.add_argument("--auto-sync", action="store_true", help="bring the card in line with the computer (tags, library.json, playlists, hearts) and pull the play log, then exit (#113); never deletes on the card")
    ap.add_argument("--no-rewrite", action="store_true", help="with --auto-sync: do not re-send files whose tags or cover changed (library.json and playlists only)")
    ap.add_argument("--reserve-mb", type=int, default=autosync.DEFAULT_RESERVE // 2**20, help="with --auto-sync: MB to leave free on the card (default 512)")
    ap.add_argument("--verify-deep", action="store_true", help="with --auto-sync: also compare file contents (hash of copies, length of encodes); slow")
    ap.add_argument("--watch", action="store_true", help="no page: watch for the card and sync it by the saved auto-sync setting (auto | ask | off; `--auto-mode`), until Ctrl-C (#113)")
    ap.add_argument("--auto-mode", choices=autosync.MODES, help="save the auto-sync mode (auto: sync when the card connects; ask: show what it would do first; off), then continue")
    ap.add_argument("--undo-sync", action="store_true", help="put back the playlists, library.json and hearts the last automatic sync rewrote, then exit (songs it copied stay on the card)")
    ap.add_argument("--sync-history", action="store_true", help="print what the last automatic syncs did, then exit")
    ap.add_argument("--sync-hearts", action="store_true", help="only merge hearts between the PC Favorites and the phone, then exit")
    a = ap.parse_args()
    global outs, pl, tracker, yt, web, auto, watcher
    cfg.update(src=a.src, dest=a.dest, dest0=a.dest, auto=(a.dest == DEFAULT_DEST), bitrate=a.bitrate)
    playlists.direct = is_mtp
    speakers, max_vol = outputs.load_speakers(HERE / "data" / "speakers.json")
    local = library.Player(a.src)

    def make_speaker(spk):
        return sonos.SonosPlayer(a.src, spk["ip"], max_volume=max_vol, cast_state=CACHE.parent / f"cast-{spk['id']}.json",
                                 art=lambda d: library.find_art(cfg["src"], d), meta=track_meta)
    outs = outputs.Outputs(local, speakers, make_speaker, max_vol)
    if not Path(a.src).is_dir():
        sys.exit(f"source not found: {a.src} (is Green Media mounted?)")
    build_index()
    yt = ytfetch.Fetcher()
    web = ytweb.Web(a.src, index, canon, on_change=_after_import)
    auto = ytauto.Auto(web)
    try:
        yt.resume()                       # an interrupted download carries on; no-op when there is nothing to resume
    except RuntimeError:
        pass
    tracker = spotify.Tracker(HERE / "data" / "spotify", index)
    pl = playlists.Playlists(cfg, index, card_path, card_files, tracker, lambda r: canon.get(r, r))
    threading.Thread(target=tracker.refresh, daemon=True).start()
    print(f"{len(index)} tracks", file=sys.stderr)
    if a.genres:
        return genres.cli(index, canon, a)
    scans.CTX.update(src=a.src)
    if a.loudness_scan:
        n, todo = loudness.scan(index, canon, a.src, a.jobs, lambda d, t: print(f"  measured {d}/{t}", file=sys.stderr, flush=True))
        print(f"measured {n} track(s); {len(loudness.table(index, canon))} of {len(index)} files now have loudness. `rune check loudness` lists what stands out.")
        return
    if a.yt_auto:
        sys.exit(ytauto.cli(index, canon, a.src, a))
    if a.fix_covers or a.undo_covers:
        sys.exit(coverfix.cli(index, canon, a.src, a))
    if a.check:
        print(scans.cli(a.check, index, canon, a.json, a.all, a.tracks, a.deep))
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
    if a.auto_mode:
        autosync.save_settings({"mode": a.auto_mode})
    if a.undo_sync:
        try:
            r = auto_undo()
        except (RuntimeError, OSError) as e:
            sys.exit(str(e))
        print(f"undid: {r['summary']} ({r['restored']} files put back, {r['removed']} removed; copied songs stay on the card)")
        return
    if a.sync_history:
        for r in autosync.history():
            print(time.strftime("%Y-%m-%d %H:%M", time.localtime(r["ts"])), r.get("summary", ""))
        return
    if a.auto_sync:
        try:
            r = auto_run(not a.no_rewrite, a.reserve_mb * 2**20, a.dry_run, a.verify_deep)
        except RuntimeError as e:
            sys.exit(str(e))
        print(("would do: " if a.dry_run else "") + r["summary"])
        if r.get("job"):
            for e in r["job"]["errors"]:
                print("  problem:", e, file=sys.stderr)
            v = r["job"]["verify"] or {}
            print(f"checked {v.get('checked', 0)} written files" + (f" ({v['skipped']})" if v.get("skipped") else ""))
            print("done; safe to remove the card" if r["job"]["safe"] else "done with problems (see above); do not remove the card yet", file=sys.stderr if not r["job"]["safe"] else sys.stdout)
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
    watcher = autosync.Watcher(auto_present, lambda: auto_settings_run(dry=True), auto_settings_run)
    if a.watch:
        print(f"watching for the card ({autosync.load_settings()['mode']} mode; Ctrl-C to stop)", file=sys.stderr)
        last = ""
        try:
            while True:
                watcher.tick()
                st = watcher.status()
                line = f"{st['state']}: {st['summary'] or st['error']}"
                if st["state"] == "ask":
                    print("card connected:", st["summary"], "-- run `rune-sync --auto-sync` to do it", file=sys.stderr)
                    watcher.decline()
                elif line != last and st["state"] in ("done", "error"):
                    print(line, flush=True)
                last = line
                time.sleep(3)
        except KeyboardInterrupt:
            return
    watcher.start()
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
        outs.stop()


if __name__ == "__main__":
    main()
