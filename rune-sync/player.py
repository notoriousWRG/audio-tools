#!/usr/bin/env python3
"""Third-party MP3 player support (the daughter's M6): one-way sync from the library, no Rune app on the other end.

    rune player send ITEM... [--playlist NAME]... [--apply]   albums / artists / files (paths in the library), and
                                                                 master playlists; dry run unless --apply
    rune player ls                                               what rune put on the player, and what else is there
    rune player clean [--apply]                                  remove the test pack and the factory demo songs

What the M6 needs (measured with rune-sync/m6testpack.py, 2026-12-20; see PLAN-m6.md):
  - menus (Artists/Albums/Genres) are built from tags and it re-indexes by itself: the folder layout is ours to pick;
  - MP3 with ID3v2.3 tags and a small embedded cover; lyrics only from an `.lrc` beside the file (embedded lyrics don't scroll);
  - playlists: `.m3u` with BACKSLASH separators and CRLF line ends (either alone fails to open), absolute from the root;
  - the firmware's *.LIB index files are never touched.

A small manifest, `rune-player.json` on the player, records what we wrote (source, fingerprint), so re-sending skips
what is unchanged, rewrites what changed, and `ls` can tell ours from foreign files. Nothing is ever deleted by `send`.
Needs ffmpeg/ffprobe and mutagen. Pure helpers are tested without a player (tests/test_m6player.py).
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, time, unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import devices, library, playlists  # noqa: E402

MANIFEST = "rune-player.json"
PLAYLIST_DIR = "Playlists"
SRC_CANDIDATES = ("/mnt/greenmedia/music", "/mnt/gm/server/data/media/music")
AUDIO = {".flac", ".m4a", ".mp3", ".wav", ".ogg", ".opus", ".aac", ".wma"}
COVER_PX = 320                         # the screen is tiny; big covers only cost space
DEFAULT_KBPS = 192
RESERVE = 256 * 1024 * 1024            # bytes left free after a send
NAME_MAX = 80                          # per path component; the firmware is happier with short names
# files that must never be touched on the player: its own library index and the Windows volume folder
PROTECTED = re.compile(r"^(?:[A-Z]+\.LIB|System Volume Information)$")


# ---------- pure helpers ----------
def fat_safe(name, limit=NAME_MAX):
    """One path component, safe on FAT: no \\ / : * ? \" < > |, no control chars, no trailing dot/space, NFC, capped."""
    n = unicodedata.normalize("NFC", re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or ""))
    n = re.sub(r"\s+", " ", n).strip(" .")
    return n[:limit].rstrip(" .") or "_"


def device_rel(tags, rel, unique=lambda p: True):
    """Where a track goes on the player: Artist/Album/NN Title.mp3 (disc 2+ gets a 'D-NN' prefix). `unique(path)` says
    whether a path is free; on a clash a ' (2)', ' (3)'... is added. Pure."""
    artist = tags.get("albumartist") or tags.get("artist") or "Unknown Artist"
    album = tags.get("album") or "Unknown Album"
    title = tags.get("title") or Path(rel).stem
    tr, disc = tags.get("track") or 0, tags.get("disc") or 0
    num = (f"{disc}-{tr:02d}" if disc > 1 else f"{tr:02d}") if tr else ""
    stem = fat_safe(f"{num} {title}".strip(), NAME_MAX - 5)
    base = f"{fat_safe(artist)}/{fat_safe(album)}/{stem}"
    p, i = base + ".mp3", 1
    while not unique(p):
        i += 1
        p = f"{base} ({i}).mp3"
    return p


def m3u_text(device_paths):
    """The playlist text this player opens: absolute from the root, backslashes, CRLF (both are required)."""
    return "".join("\\" + p.replace("/", "\\") + "\r\n" for p in device_paths)


def est_bytes(dur, kbps=DEFAULT_KBPS, is_mp3_copy=False, src_br=0):
    kb = src_br / 1000 if is_mp3_copy and src_br else kbps
    return int(dur * kb * 1000 / 8 * 1.03) + COVER_PX * COVER_PX // 4


def is_test_file(name):
    """A file or folder name from the M6 test pack (T1..T6, or the nested 'NN T4 ...' files)."""
    return bool(re.match(r"^(?:\d\d )?T[1-6] ", name))


FACTORY = re.compile(r"^Test song [123]\..+\.(?:mp3|lrc)$")     # the three demo songs the M6 ships with, and their lyrics


def clean_plan(root):
    """What `clean` would remove from the player at `root`: the test-pack files and the factory demo songs. Returns
    {files: [rel], dirs: [rel] (removed only if left empty), skipped: [rel] (unrecognised files inside test folders)}. Pure
    apart from reading the directory. Never lists the firmware's *.LIB files or System Volume Information."""
    root = Path(root)
    files, dirs, skipped = [], [], []

    def walk(d, in_test):
        for p in sorted(d.iterdir()):
            rel = str(p.relative_to(root))
            if PROTECTED.match(p.name):
                continue
            if p.is_dir():
                t = in_test or is_test_file(p.name)
                walk(p, t)
                if t:
                    dirs.append(rel)
            elif is_test_file(p.name) or (d == root and FACTORY.match(p.name)):
                files.append(rel)
            elif in_test:
                skipped.append(rel)
    walk(root, False)
    dirs = sorted(set(dirs), key=lambda r: -r.count("/"))
    return {"files": files, "dirs": dirs, "skipped": skipped}


# ---------- source library ----------
def find_src(arg=None):
    for c in ([arg] if arg else SRC_CANDIDATES):
        if c and Path(c).is_dir():
            return Path(c)
    sys.exit("music library not found; pass --src DIR")


def find_player(arg=None):
    """The M6's mount point: --dest, else a mount under /media/<user> that has the firmware's MUSIC.LIB."""
    r = find_player_quiet(arg)
    if r is None:
        sys.exit("no player found (needs a mounted disk with MUSIC.LIB); pass --dest DIR")
    return r


def tags_of(path):
    """(tags, duration seconds, codec, bit rate) of a source file via ffprobe."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,bit_rate:format_tags:stream=codec_name",
                        "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
    j = json.loads(r.stdout or "{}")
    f = j.get("format", {})
    codec = (j.get("streams") or [{}])[0].get("codec_name", "")
    return (library.parse_tags(f.get("tags")), float(f.get("duration") or 0), codec, int(f.get("bit_rate") or 0))


def expand(src, items):
    """Library paths (file, album folder or artist folder; relative to src) -> sorted audio file rels. Raises ValueError."""
    src = Path(src).resolve()
    out = []
    for it in items:
        p = (src / it).resolve()
        if src not in p.parents and p != src:
            raise ValueError(f"{it}: outside the library")
        if p.is_file() and p.suffix.lower() in AUDIO:
            out.append(str(p.relative_to(src)))
        elif p.is_dir():
            found = sorted(str(f.relative_to(src)) for f in p.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO
                           and not any(x.startswith(("_", ".")) for x in f.relative_to(src).parts))
            if not found:
                raise ValueError(f"{it}: no audio in it")
            out += found
        else:
            raise ValueError(f"{it}: not found in the library")
    return dedupe_twins(out)


TWIN_PREF = (".flac", ".wav", ".m4a", ".ogg", ".opus", ".aac", ".wma", ".mp3")      # best source first


def dedupe_twins(rels):
    """The library keeps some songs twice (FLAC and ALAC .m4a of the same file name in one folder); one copy is enough on
    a player. Keeps the best source of each (folder, file name) pair, in first-seen order. Pure."""
    best = {}
    for r in dict.fromkeys(rels):
        p = Path(r)
        k = (str(p.parent), p.stem.lower())
        rank = TWIN_PREF.index(p.suffix.lower()) if p.suffix.lower() in TWIN_PREF else len(TWIN_PREF)
        if k not in best or rank < best[k][0]:
            best[k] = (rank, r)
    keep = {v[1] for v in best.values()}
    return [r for r in dict.fromkeys(rels) if r in keep]


def master_playlist(src, name):
    """Track rels of the master playlist `name` ([rels], [missing raw lines])."""
    f = Path(src) / playlists.DIRNAME / f"{name}.m3u"
    if not f.is_file():
        raise ValueError(f"no master playlist named {name!r} in {playlists.DIRNAME}/")
    rels, missing = [], []
    for raw in playlists.parse(playlists._read(f)):
        p = os.path.normpath(os.path.join(playlists.DIRNAME, raw.replace("\\", "/")))
        t = Path(src) / p
        if not p.startswith("..") and t.is_file():
            rels.append(p.replace(os.sep, "/"))
        else:
            missing.append(raw)
    return rels, missing


# ---------- manifest ----------
def load_manifest(root):
    try:
        m = json.loads((Path(root) / MANIFEST).read_text())
        if isinstance(m.get("files"), dict):
            return m
    except (OSError, ValueError, AttributeError):
        pass
    return {"version": 1, "files": {}, "playlists": {}}


def save_manifest(root, m):
    f = Path(root) / MANIFEST
    tmp = f.with_name(f.name + ".part")
    tmp.write_text(json.dumps(m, indent=1, ensure_ascii=False))
    tmp.replace(f)


# ---------- planning ----------
def plan(src, rels, root, manifest, kbps=DEFAULT_KBPS, probe=tags_of):
    """Work out what a send does. Returns {tracks: [{rel, dev, state: new|changed|same, tags, bytes, lrc}], bytes, free}.
    A file on the player that is not in the manifest is foreign: its path is never reused (the new one gets a ' (2)')."""
    taken = {v["dev"]: k for k, v in manifest["files"].items()}          # device path -> source rel
    by_src = {k: v["dev"] for k, v in manifest["files"].items()}
    used, tracks, total = set(), [], 0
    for rel in rels:
        tags, dur, codec, br = probe(Path(src) / rel)
        if rel in by_src:
            dev = by_src[rel]
        else:
            dev = device_rel(tags, rel, lambda p: p not in used and p not in taken and not (Path(root) / p).exists())
        used.add(dev)
        lrc = (Path(src) / rel).with_suffix(".lrc")
        copy = codec == "mp3"
        fp = devices.fingerprint(tags, f"{kbps}:{copy}:{lrc.stat().st_size if lrc.exists() else 0}:{(Path(src) / rel).stat().st_size}")
        old = manifest["files"].get(rel)
        state = "new" if not old or not (Path(root) / dev).exists() else "same" if old.get("fp") == fp else "changed"
        n = est_bytes(dur, kbps, copy, br) if state != "same" else 0
        total += n
        tracks.append({"rel": rel, "dev": dev, "state": state, "tags": tags, "fp": fp, "bytes": n,
                       "lrc": str(lrc) if lrc.exists() else "", "dur": dur, "codec": codec})
    try:
        free = shutil.disk_usage(root).free
    except OSError:
        free = None
    return {"tracks": tracks, "bytes": total, "free": free}


# ---------- doing it ----------
def encode(src_file, out, tags, codec, kbps, cover):
    """Source -> tagged MP3 at `out` (local staging). MP3 sources keep their audio untouched; only the tags are rewritten."""
    from mutagen.id3 import ID3, TIT2, TPE1, TPE2, TALB, TRCK, TPOS, TCON, TDRC, APIC, Encoding, ID3NoHeaderError
    a = ["-c:a", "copy"] if codec == "mp3" else ["-c:a", "libmp3lame", "-b:a", f"{kbps}k"]
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src_file), "-map", "0:a:0", "-vn", "-map_metadata", "-1",
                        *a, "-id3v2_version", "3", "-write_id3v1", "0", str(out)], capture_output=True, text=True)
    if r.returncode or not Path(out).exists():
        raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "ffmpeg failed")
    try:
        t = ID3(str(out))
    except ID3NoHeaderError:
        t = ID3()
    t.delete()
    e = Encoding.UTF16
    t.add(TIT2(encoding=e, text=tags.get("title") or Path(src_file).stem))
    t.add(TPE1(encoding=e, text=tags.get("artist") or tags.get("albumartist") or "Unknown Artist"))
    if tags.get("albumartist"):
        t.add(TPE2(encoding=e, text=tags["albumartist"]))
    t.add(TALB(encoding=e, text=tags.get("album") or "Unknown Album"))
    if tags.get("track"):
        t.add(TRCK(encoding=e, text=str(tags["track"])))
    if tags.get("disc"):
        t.add(TPOS(encoding=e, text=str(tags["disc"])))
    if tags.get("year"):
        t.add(TDRC(encoding=e, text=str(tags["year"])))
    if tags.get("genre"):
        t.add(TCON(encoding=e, text=tags["genre"][0]))
    if cover and Path(cover).exists():
        t.add(APIC(encoding=e, mime="image/jpeg", type=3, desc="", data=Path(cover).read_bytes()))
    t.save(str(out), v2_version=3)


def small_cover(src, rel_dir, cache):
    """Album art (library rules) as a <=320 px baseline JPEG in a local cache dir, or None."""
    if rel_dir in cache:
        return cache[rel_dir]
    art = library.find_art(src, rel_dir)
    out = None
    if art:
        o = Path(cache["_dir"]) / f"{len(cache)}.jpg"
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(art), "-frames:v", "1", "-vf",
                            f"scale='min({COVER_PX},iw)':-2", "-pix_fmt", "yuvj420p", "-q:v", "4", str(o)], capture_output=True)
        out = o if r.returncode == 0 and o.exists() else None
    cache[rel_dir] = out
    return out


def write_playlist(root, name, dev_paths):
    f = Path(root) / PLAYLIST_DIR / f"{playlists.clean_name(name)}.m3u"
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".part")
    tmp.write_bytes(m3u_text(dev_paths).encode("utf-8"))
    tmp.replace(f)
    return f


def twin_key(rel):
    p = Path(rel)
    return (unicodedata.normalize("NFC", str(p.parent)), p.stem.lower())


def twin_index(m):
    return {twin_key(r): v["dev"] for r, v in m["files"].items()}


def dev_path_for(m, rel, tw=None):
    """Device path of a library track in manifest `m` (the exact source, or its FLAC/ALAC twin), or None.
    Pass tw=twin_index(m) when looking up many tracks."""
    f = m["files"].get(rel)
    if f:
        return f["dev"]
    return (tw if tw is not None else twin_index(m)).get(twin_key(rel))


def playlist_file(root, name):
    return Path(root) / PLAYLIST_DIR / f"{playlists.clean_name(name)}.m3u"


def playlist_paths(root, m, rels):
    """Device paths for a playlist's tracks, in order, for those that are on the player. Pure apart from file exists."""
    out, tw = [], twin_index(m)
    for r in rels:
        d = dev_path_for(m, r, tw)
        if d and (Path(root) / d).exists():
            out.append(d)
    return out


def playlist_state(root, name, rels, m=None):
    """The page's per-playlist state for the player: {state: none|current|stale, missing: tracks not on the player}."""
    m = m or load_manifest(root)
    paths = playlist_paths(root, m, rels)
    missing = len(rels) - len(paths)
    f = playlist_file(root, name)
    if not f.is_file():
        return {"state": "none", "missing": missing}
    try:
        same = f.read_bytes() == m3u_text(paths).encode("utf-8")
    except OSError:
        same = False
    return {"state": "current" if same and not missing else "stale", "missing": missing}


def remove_playlist(root, name):
    f = playlist_file(root, name)
    if f.is_file():
        f.unlink()
    m = load_manifest(root)
    if m.get("playlists", {}).pop(name, None) is not None:
        save_manifest(root, m)


def execute(src, root, p, m, kbps, progress=lambda t, err=None: None):
    """Write what plan `p` says: every track that is not 'same', one at a time, saving the manifest after each.
    `progress(track, error_or_None)` is called after each. Returns (written, [errors])."""
    done, errors = 0, []
    cache = {"_dir": tempfile.mkdtemp(prefix="m6art-")}
    stage = Path(tempfile.mkdtemp(prefix="m6stage-"))
    try:
        for t in p["tracks"]:
            if t["state"] == "same":
                continue
            err = None
            try:
                tmp = stage / "x.mp3"
                tmp.unlink(missing_ok=True)
                sf = Path(src) / t["rel"]
                encode(sf, tmp, t["tags"], t.get("codec") or tags_of(sf)[2], kbps, small_cover(src, str(Path(t["rel"]).parent), cache))
                dst = Path(root) / t["dev"]
                dst.parent.mkdir(parents=True, exist_ok=True)
                part = dst.with_name(dst.name + ".part")
                shutil.copyfile(tmp, part)
                if part.stat().st_size != tmp.stat().st_size:
                    raise OSError("short write")
                part.replace(dst)
                if t["lrc"]:
                    shutil.copyfile(t["lrc"], dst.with_suffix(".lrc"))
                m["files"][t["rel"]] = {"dev": t["dev"], "fp": t["fp"]}
                save_manifest(root, m)                        # after each file: a pulled cable loses at most one
                done += 1
            except Exception as e:
                err = f"{t['rel']}: {e}"
                errors.append(err)
            progress(t, err)
    finally:
        shutil.rmtree(cache["_dir"], ignore_errors=True)
        shutil.rmtree(stage, ignore_errors=True)
    m["last_send"] = int(time.time())
    save_manifest(root, m)
    return done, errors


def write_playlists(root, m, plists):
    """plists: {name: [library rels in order]}. Writes Playlists/<name>.m3u for the tracks that are on the player."""
    for n, rs in plists.items():
        f = write_playlist(root, n, playlist_paths(root, m, rs))
        m.setdefault("playlists", {})[n] = str(f.relative_to(root))
    save_manifest(root, m)


def send(src, root, rels, plists, kbps, apply, reserve=RESERVE, out=print):
    """Plan, then (with apply) write. `plists` is {name: [rels in order]}. Returns the plan with 'done'/'errors' added."""
    m = load_manifest(root)
    allrels = dedupe_twins(list(rels) + [r for v in plists.values() for r in v])
    p = plan(src, allrels, root, m, kbps)
    counts = {s: sum(1 for t in p["tracks"] if t["state"] == s) for s in ("new", "changed", "same")}
    out(f"{len(allrels)} tracks: {counts['new']} new, {counts['changed']} changed, {counts['same']} already there; "
        f"{p['bytes'] / 1e6:.0f} MB to write" + (f", {p['free'] / 1e6:.0f} MB free" if p["free"] is not None else ""))
    if p["free"] is not None and p["bytes"] > max(0, p["free"] - reserve):
        raise ValueError(f"does not fit: needs {p['bytes'] / 1e6:.0f} MB, {max(0, p['free'] - reserve) / 1e6:.0f} MB usable "
                         f"after keeping {reserve // 2**20} MB free")
    for t in p["tracks"]:
        if t["state"] != "same":
            out(f"  {t['state']:8} {t['dev']}")
    for n, rs in plists.items():
        out(f"  playlist {n}: {len(rs)} tracks -> {PLAYLIST_DIR}/{playlists.clean_name(n)}.m3u")
    p["done"], p["errors"] = 0, []
    if not apply:
        out("dry run: nothing written (add --apply)")
        return p
    def say(t, err):
        if err:
            out(f"  FAILED {err}")
    p["done"], p["errors"] = execute(src, root, p, m, kbps, say)
    write_playlists(root, m, plists)
    os.sync()
    out(f"wrote {p['done']} tracks, {len(plists)} playlists, {len(p['errors'])} errors; eject before unplugging")
    return p


def remove_tracks(root, paths):
    """Delete tracks (device paths) we wrote, with their .lrc, drop them from the manifest, and remove emptied folders.
    Only paths in the manifest are touched. Returns the number removed."""
    root = Path(root).resolve()
    m = load_manifest(root)
    by_dev = {v["dev"]: k for k, v in m["files"].items()}
    n, dirs = 0, set()
    for dp in paths:
        rel = by_dev.get(dp)
        f = (root / dp).resolve()
        if rel is None or root not in f.parents:
            continue
        f.unlink(missing_ok=True)
        f.with_suffix(".lrc").unlink(missing_ok=True)
        del m["files"][rel]
        dirs.add(f.parent)
        n += 1
    save_manifest(root, m)
    for d in sorted(dirs, key=lambda x: -len(x.parts)):
        while d != root and d.is_dir() and not any(d.iterdir()):
            d.rmdir()
            d = d.parent
    return n


def device_view(root, est=lambda rel: 0):
    """What the Devices tab shows about the player: {tracks, albums, on: [library rels], contents: [{p, b, r}], last_send,
    other: count of files we did not write, clean: count of test/factory files `clean` would remove}."""
    m = load_manifest(root)
    contents, on = [], []
    for rel, v in sorted(m["files"].items(), key=lambda kv: kv[1]["dev"]):
        f = Path(root) / v["dev"]
        try:
            size = f.stat().st_size
        except OSError:
            continue
        contents.append({"p": v["dev"], "b": size, "r": rel})
        on.append(rel)
    return {"tracks": len(contents), "albums": len({str(Path(c["p"]).parent) for c in contents}), "on": on, "contents": contents,
            "last_send": m.get("last_send")}


def find_player_quiet(arg=None):
    """Like find_player but returns None when nothing is mounted."""
    for c in ([Path(arg)] if arg else sorted(Path("/media").glob("*/*"))):
        try:
            if (c / "MUSIC.LIB").exists():
                return c
        except OSError:
            pass
    return None


def listing(root):
    """(ours: [dev path], foreign: [rel]) - foreign = audio/lyrics/playlist files rune did not write, excluding firmware files."""
    root = Path(root)
    m = load_manifest(root)
    ours = {v["dev"] for v in m["files"].values()} | set(m.get("playlists", {}).values())
    ours |= {str(Path(d).with_suffix(".lrc")) for d in list(ours)}
    foreign = []
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_file() and not PROTECTED.match(p.relative_to(root).parts[0]) and rel not in ours \
                and p.suffix.lower() in AUDIO | {".lrc", ".m3u", ".m3u8"}:
            foreign.append(rel)
    return sorted(v["dev"] for v in m["files"].values()), foreign


def clean(root, apply, out=print):
    root = Path(root)
    pl = clean_plan(root)
    for f in pl["files"]:
        out(f"  remove {f}")
    for f in pl["skipped"]:
        out(f"  KEEP   {f}  (inside a test folder but not a test file)")
    if not apply:
        out(f"dry run: {len(pl['files'])} files would be removed (add --apply)")
        return pl
    for f in pl["files"]:
        (root / f).unlink()
    for d in pl["dirs"]:
        try:
            (root / d).rmdir()
        except OSError:
            pass                                              # not empty: something of ours or the user's is in it
    os.sync()
    out(f"removed {len(pl['files'])} files")
    return pl


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rune player", description=__doc__.split("\n\n")[0])
    ap.add_argument("--dest", help="player mount point (default: the mounted disk with MUSIC.LIB)")
    ap.add_argument("--src", help="music library folder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("send", help="copy albums/artists/tracks/playlists to the player")
    s.add_argument("items", nargs="*", help="library paths: Artist, Artist/Album or a file")
    s.add_argument("--playlist", action="append", default=[], metavar="NAME", help="master playlist to send (repeatable)")
    s.add_argument("--kbps", type=int, default=DEFAULT_KBPS, help=f"MP3 bit rate for non-MP3 sources (default {DEFAULT_KBPS})")
    s.add_argument("--apply", action="store_true")
    sub.add_parser("ls", help="what is on the player")
    c = sub.add_parser("clean", help="remove the test pack and the factory demo songs")
    c.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    root = find_player(a.dest)
    if a.cmd == "ls":
        ours, foreign = listing(root)
        print(f"{len(ours)} tracks from rune, {len(foreign)} other files")
        for f in foreign:
            print("  other:", f)
        return 0
    if a.cmd == "clean":
        clean(root, a.apply)
        return 0
    src = find_src(a.src)
    try:
        rels = expand(src, a.items) if a.items else []
        pls = {}
        for n in a.playlist:
            rs, missing = master_playlist(src, n)
            pls[n] = rs
            if missing:
                print(f"playlist {n}: {len(missing)} entries are not in the library and are skipped")
        if not rels and not pls:
            ap.error("nothing to send: give library paths and/or --playlist")
        r = send(src, root, rels, pls, a.kbps, a.apply)
    except ValueError as e:
        sys.exit(str(e))
    return 1 if r["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
