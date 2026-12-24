"""Keeping an SD card alive and honest (card-safety).

A card that is failing, or was pulled without being flushed, corrupts quietly: copies land in the kernel's cache,
the app says "done", and the data never reaches the card. This module is the set of checks that stop that:

  preflight(dest)     refuse to send to a read-only / erroring / unmounted card; test a never-seen card once
  mount_problem(dest) cheap per-file check during a send: has the card gone read-only or disappeared?
  fsync_file/dir      make one file (and its folder entry) really reach the card, raising EIO if it can't
  flush(dest)         flush the whole card and report failure instead of swallowing it
  readback(...)       re-read written files from the card itself (cache dropped) and compare hashes
  eject(dest)         flush, unmount, wait, power the reader off; say plainly when it is safe to unplug
  card_test(path)     write known data to free space, read it back (fake capacity, bad blocks); `rune cardtest`

Pure helpers (parse_mountinfo, find_mount, scan_log, pattern) take plain data so tests need no hardware.
"""
import argparse, errno, hashlib, json, os, re, subprocess, sys, time
from pathlib import Path

CACHE = Path.home() / ".cache" / "rune-sync" / "cards-tested.json"
FAULT_ERRNOS = {errno.EIO, errno.EROFS, errno.ENODEV, errno.ENXIO, errno.ESHUTDOWN, errno.ENOMEDIUM}
QUICK_MB = 128                      # the first-use test of a never-seen card


# ---------- mount state (pure parsing + a thin reader) ----------
def _unescape(s):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def parse_mountinfo(text):
    """/proc/self/mountinfo -> [{mount, opts, fstype, source}]; `opts` is the per-mount options plus the
    super-block options, so a read-only remount (errors=remount-ro) shows up as 'ro'."""
    out = []
    for line in text.splitlines():
        if " - " not in line:
            continue
        pre, post = line.split(" - ", 1)
        a, b = pre.split(), post.split()
        if len(a) < 6 or len(b) < 3:
            continue
        out.append({"mount": _unescape(a[4]), "opts": set(a[5].split(",")) | set(b[2].split(",")),
                    "fstype": b[0], "source": b[1]})
    return out


def find_mount(mounts, path):
    """The mount `path` lives on: the longest mount point that is a prefix of it."""
    path = os.path.realpath(str(path))
    best = None
    for m in mounts:
        mp = m["mount"]
        if path == mp or path.startswith(mp.rstrip("/") + "/") or mp == "/":
            if best is None or len(mp) > len(best["mount"]):
                best = m
    return best


def mount_of(path):
    try:
        return find_mount(parse_mountinfo(Path("/proc/self/mountinfo").read_text()), path)
    except OSError:
        return None


def is_gvfs(path):
    return "/gvfs/" in str(path)


def mount_problem(dest):
    """'' when the card is mounted read-write; otherwise what is wrong, in words for the person plugging it in."""
    if is_gvfs(dest):
        return "" if Path(dest).is_dir() else "the phone's storage is not available (phone locked or unplugged?)"
    if not Path(dest).is_dir():
        return f"{dest} is not there any more (card removed?)"
    m = mount_of(dest)
    if m is None:
        return ""                                     # can't tell: don't block
    if m["mount"] == "/":
        return ""                                     # a plain folder on the computer's own disk (tests, dry runs)
    if "ro" in m["opts"]:
        return ("the card is mounted read-only (the computer sets this after it finds errors on it). "
                "Eject it, then check it with fsck.exfat on a copy, or replace it")
    return ""


# ---------- the kernel's view of the card (pure scan + a thin reader) ----------
BAD_LOG = re.compile(r"(exFAT-fs|FAT-fs|EXT4-fs|ext4).*\b(error|corrupt|should be unused|Please run fsck)|"
                     r"(Medium Error|I/O error|device offline|Incompatible medium|Buffer I/O error|writeback error|"
                     r"reset .*USB device)", re.I)


def scan_log(lines, devnames):
    """Kernel log lines that mention this card (sdb, sdb1, ...) and look like trouble; newest few, de-duplicated."""
    names = [d for d in devnames if d]
    hits = []
    for ln in lines:
        if names and not any(re.search(rf"\b{re.escape(n)}\d*\b", ln) for n in names):
            continue
        if BAD_LOG.search(ln):
            hits.append(re.sub(r"^\w{3} +\d+ [\d:]+ \S+ kernel: ", "", ln.strip()))
    seen, out = set(), []
    for h in hits:
        k = re.sub(r"\d+", "#", h)
        if k not in seen:
            seen.add(k)
            out.append(h)
    return out[-3:]


def _devnames(source):
    """/dev/sdb1 -> ['sdb1', 'sdb']"""
    n = os.path.basename(source or "")
    base = re.sub(r"p?\d+$", "", n) if re.match(r"(sd[a-z]+|mmcblk\d+|nvme\d+n\d+)", n) else n
    return [n, base]


def log_trouble(source, since="-3 hours"):
    try:
        r = subprocess.run(["journalctl", "-k", "--no-pager", "--since", since], capture_output=True, text=True, timeout=10)
    except Exception:
        return []
    if r.returncode or not r.stdout:
        return []                                     # no permission or no journal: say nothing rather than guess
    return scan_log(r.stdout.splitlines(), _devnames(source))


def removable(source):
    """True for a USB / SD device (sysfs says removable, or it is a USB-attached disk)."""
    n = _devnames(source)[1]
    try:
        if Path(f"/sys/block/{n}/removable").read_text().strip() == "1":
            return True
        return "/usb" in os.path.realpath(f"/sys/block/{n}")
    except OSError:
        return False


# ---------- making writes real ----------
def fsync_file(path):
    """Force a file's data to the card. Raises OSError(EIO) when the card refuses, which is the point."""
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fsync_dir(path):
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno in FAULT_ERRNOS:
            raise
    finally:
        os.close(fd)


def drop_cache(path):
    """Ask the kernel to forget its cached copy so the next read comes from the card (clean pages only)."""
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    except (OSError, AttributeError):
        pass
    finally:
        os.close(fd)


def flush(dest):
    """Flush everything for the card's filesystem. Returns '' when it worked, else the problem. (`sync` alone
    forgets errors; `sync -f` flushes just this filesystem and fails when the card did not take the data.)"""
    if is_gvfs(dest):
        return ""
    try:
        r = subprocess.run(["sync", "-f", str(dest)], capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return "the card did not finish saving within 10 minutes"
    except OSError as e:
        return str(e)
    if r.returncode:
        return (r.stderr or r.stdout).strip() or "the card did not accept the data"
    return ""


def sha_of(path, chunk=1 << 20):
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def pick_sample(paths, n=40, recent=20):
    """Which written files to read back: the newest `recent` (most likely to be still in flight when a card
    dies) plus an even spread through the rest. Everything when there are few."""
    paths = list(paths)
    if len(paths) <= n:
        return paths
    tail = paths[-recent:]
    rest = paths[:-recent]
    k = max(1, n - len(tail))
    step = len(rest) / k
    return [rest[int(i * step)] for i in range(k)] + tail


def readback(dest, expected, n=40, deep=False):
    """Re-read written files from the card itself and compare with the sha1 taken when they were written.
    expected = {card path: sha1}. Returns [{path, why}] for the ones that are wrong or unreadable."""
    keys = list(expected) if deep else pick_sample(expected, n)
    bad = []
    for cp in keys:
        f = Path(dest) / cp
        drop_cache(f)
        try:
            got = sha_of(f)
        except OSError as e:
            bad.append({"path": cp, "why": f"could not be read back from the card: {e.strerror or e}"})
            continue
        if got != expected[cp]:
            bad.append({"path": cp, "why": "read back from the card, the contents are different from what was written"})
    return bad


# ---------- a card that has never been seen ----------
def _uuid(path):
    try:
        return subprocess.run(["findmnt", "-no", "UUID", "-T", str(path)], capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except Exception:
        return ""


def _tested():
    try:
        return json.loads(CACHE.read_text())
    except (OSError, ValueError):
        return {}


def _mark_tested(uid):
    t = _tested()
    t[uid] = time.strftime("%Y-%m-%d")
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(t))


def preflight(dest, quick_test=True, log=None):
    """Everything to check before the first byte is sent. Returns '' to go ahead, else a message that says what
    to do. MTP (the phone's own storage) has no kernel filesystem to inspect, so only presence is checked."""
    p = mount_problem(dest)
    if p:
        return p
    if is_gvfs(dest):
        return ""
    m = mount_of(dest)
    if m is None or m["mount"] == "/" or not m["source"].startswith("/dev/"):
        return ""
    trouble = log_trouble(m["source"])
    if trouble:
        return ("the computer logged errors for this card: " + " / ".join(trouble) +
                ". Stop writing to it; check it (fsck.exfat on a copy) or replace it")
    uid = _uuid(dest)
    if quick_test and uid and removable(m["source"]) and uid not in _tested():
        r = card_test(dest, mb=QUICK_MB, log=log or (lambda *_: None))
        if r["problem"]:
            return "first-use card test failed: " + r["problem"]
        _mark_tested(uid)
    return ""


# ---------- eject ----------
def eject(dest):
    """Flush, unmount, wait until it is really gone, then power the reader off. Returns
    {ok, message}; ok=True only when it is safe to pull the card."""
    if is_gvfs(dest):
        r = subprocess.run(["gio", "mount", "-e", str(dest)], capture_output=True, text=True, timeout=300)
        if r.returncode:
            return {"ok": False, "message": (r.stderr or r.stdout).strip() or "could not eject"}
        return {"ok": True, "message": "ejected: safe to unplug"}
    m = mount_of(dest)
    source = m["source"] if m and m["source"].startswith("/dev/") else ""
    mount = m["mount"] if m else str(dest)
    bad = flush(mount)
    if bad:
        return {"ok": False, "message": f"the card did not save everything ({bad}). Do not unplug it yet; try ejecting again"}
    try:
        r = subprocess.run(["gio", "mount", "-e", mount], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "the card is still saving. Wait a minute and press eject again; do not unplug it yet"}
    if r.returncode:
        return {"ok": False, "message": (r.stderr or r.stdout).strip() or "could not eject"}
    for _ in range(50):                               # up to ~5 s for the mount to disappear
        m2 = mount_of(mount)
        if m2 is None or m2["mount"] != mount:
            break
        time.sleep(0.1)
    else:
        return {"ok": False, "message": "the card is still mounted. Do not unplug it yet"}
    if source and removable(source):                   # switch the reader off so the card is idle when pulled
        disk = "/dev/" + _devnames(source)[1]
        subprocess.run(["udisksctl", "power-off", "-b", disk], capture_output=True, text=True, timeout=30)
    return {"ok": True, "message": "ejected: safe to unplug"}


# ---------- a test you can run on any card ----------
def pattern(index, size=1 << 20):
    """Deterministic, non-repeating data for block `index`: a fake-capacity card that wraps around returns the
    wrong block's pattern, and a bad block returns something else."""
    out, i = bytearray(), 0
    while len(out) < size:
        out += hashlib.blake2b(f"rune-cardtest:{index}:{i}".encode(), digest_size=64).digest()
        i += 1
    return bytes(out[:size])


def card_test(path, mb=QUICK_MB, full=False, log=print, keep_free_mb=64):
    """Write `mb` MiB (or all the free space, minus a little) in 1 MiB blocks, flush, drop the cache, read it
    back and compare. Returns {problem, written_mb, write_mbps, read_mbps}. Writes only inside .rune-cardtest/."""
    path = Path(path)
    free_mb = os.statvfs(path).f_bavail * os.statvfs(path).f_frsize >> 20
    if free_mb < keep_free_mb + 16:
        return {"problem": "", "written_mb": 0, "write_mbps": 0, "read_mbps": 0, "skipped": "not enough free space to test"}
    n = max(1, (free_mb - keep_free_mb) if full else min(mb, free_mb - keep_free_mb))
    d = path / ".rune-cardtest"
    d.mkdir(exist_ok=True)
    files = []
    problem = ""
    t0 = time.time()
    written = 0
    try:
        per = 256                                       # MiB per file, so no one file gets enormous
        idx = 0
        while idx < n:
            f = d / f"t{len(files):04d}.bin"
            files.append((f, idx, min(per, n - idx)))
            with open(f, "wb") as fh:
                for _ in range(min(per, n - idx)):
                    fh.write(pattern(idx))
                    idx += 1
                fh.flush()
                os.fsync(fh.fileno())
            written = idx
            log(f"  wrote {written} of {n} MiB", ) if (len(files) % 4 == 0 or idx >= n) else None
        wsec = max(time.time() - t0, 1e-6)
        t1 = time.time()
        read = 0
        for f, start, count in files:
            drop_cache(f)
            with open(f, "rb") as fh:
                for k in range(count):
                    blk = fh.read(1 << 20)
                    if blk != pattern(start + k):
                        problem = (f"block {start + k} came back wrong. The card is damaged or its capacity is fake "
                                   "(it reports more space than it has). Do not trust it with your music")
                        break
                    read += 1
            if problem:
                break
        rsec = max(time.time() - t1, 1e-6)
    except OSError as e:
        problem = f"the card refused a write or read ({e.strerror or e}). It is failing or was removed"
        wsec = max(time.time() - t0, 1e-6)
        rsec, read = 1e-6, 0
    finally:
        for f, _, _ in files:
            try:
                f.unlink()
            except OSError:
                pass
        try:
            d.rmdir()
        except OSError:
            pass
    return {"problem": problem, "written_mb": written, "write_mbps": round(written / wsec, 1),
            "read_mbps": round(read / rsec, 1)}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rune cardtest", description="Check an SD card before trusting it with your music: "
                                 "writes known data to free space, reads it back, reports fake capacity or bad blocks. "
                                 "Writes only inside .rune-cardtest/ on the card and removes it afterwards.")
    ap.add_argument("path", help="the mounted card (its folder)")
    ap.add_argument("--full", action="store_true", help="fill all the free space (finds fake capacity; slow: about 1 hour for 64 GB)")
    ap.add_argument("--mb", type=int, default=1024, help="how many MiB to test when not --full (default 1024)")
    a = ap.parse_args(argv)
    if not Path(a.path).is_dir():
        print(f"{a.path} is not a folder", file=sys.stderr)
        return 2
    p = mount_problem(a.path)
    if p:
        print("not testing:", p, file=sys.stderr)
        return 2
    print(f"testing {a.path}: {'all free space' if a.full else str(a.mb) + ' MiB'}")
    r = card_test(a.path, mb=a.mb, full=a.full)
    if r.get("skipped"):
        print(r["skipped"])
        return 2
    print(f"wrote {r['written_mb']} MiB at {r['write_mbps']} MiB/s, read at {r['read_mbps']} MiB/s")
    if r["problem"]:
        print("FAILED:", r["problem"], file=sys.stderr)
        return 1
    m = mount_of(a.path)
    uid = _uuid(a.path)
    if uid and a.full:
        _mark_tested(uid)
    print("passed" + ("" if a.full else " (a short test; --full checks the whole card's capacity)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
