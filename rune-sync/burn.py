"""Audio-CD burning for the device pane (#83). Stdlib only; drives ffmpeg and cdrdao.

Pure parts (planning, CD-Text, TOC text, progress parsing) are tested without a drive. `run_burn` is the
worker: decode to CD audio, write a cdrdao TOC with CD-Text, burn (or simulate), then read the disc back.
Burning is irreversible, so callers must pass confirm=True; the page asks first.
"""
import re, shutil, subprocess, tempfile, unicodedata
from pathlib import Path

SECTOR_BYTES = 2352
CD_80MIN = 360000                      # sectors on an 80-minute blank, used until the drive reports the real size
CDTEXT_MAX = 80
_TRANSLIT = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "...",
                           "ß": "ss", "æ": "ae", "Æ": "AE", "ø": "o", "Ø": "O", "œ": "oe", "Œ": "OE"})


def ascii_text(s, limit=CDTEXT_MAX):
    """CD-Text is ASCII here: transliterate accents and punctuation, drop the rest."""
    s = unicodedata.normalize("NFKD", (s or "").translate(_TRANSLIT))
    s = "".join(c for c in s if not unicodedata.combining(c) and 32 <= ord(c) < 127)
    return re.sub(r"\s+", " ", s).strip()[:limit].strip()


def sectors_of(secs):
    return -(-int(round(float(secs) * 75 * 1000)) // 1000)       # ceil, tolerant of float noise


def plan(tracks, capacity=CD_80MIN):
    """tracks: [{id, title, secs}] in disc order. Returns per-track sectors, total, spare and whether it fits."""
    out = [{**t, "sectors": sectors_of(t["secs"])} for t in tracks]
    total = sum(t["sectors"] for t in out)
    return {"tracks": out, "sectors": total, "secs": round(total / 75, 1), "capacity": capacity,
            "spare": round((capacity - total) / 75, 1), "fits": 0 < total <= capacity}


def _q(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_toc(title, performer, tracks):
    """cdrdao TOC for a DAO audio CD with CD-Text. tracks: [{title, wav}]."""
    def text(t, p):
        return f"    TITLE {_q(ascii_text(t))}\n    PERFORMER {_q(ascii_text(p) or ' ')}"      # cdrdao wants a PERFORMER
    out = ["CD_DA", "", "CD_TEXT {", "  LANGUAGE_MAP { 0 : EN }", "  LANGUAGE 0 {", text(title, performer), "  }", "}"]
    for i, t in enumerate(tracks, 1):
        out += ["", f"// Track {i}", "TRACK AUDIO", "NO COPY", "NO PRE_EMPHASIS", "TWO_CHANNEL_AUDIO",
                "CD_TEXT {", "  LANGUAGE 0 {", text(t["title"], performer), "  }", "}", f"FILE {_q(str(t['wav']))} 0"]
    return "\n".join(out) + "\n"


def parse_disk_info(text):
    """`cdrdao disk-info` -> {blocks, empty, rewritable}."""
    def f(name):
        m = re.search(rf"^{re.escape(name)}\s*:\s*(.*)$", text, re.M)
        return m.group(1).strip() if m else ""
    b = re.search(r"\((\d+) blocks", f("Total Capacity"))
    return {"blocks": int(b.group(1)) if b else None, "empty": f("CD-R empty").lower() == "yes",
            "rewritable": f("CD-RW").lower() == "yes"}


def parse_progress(line):
    """One line of cdrdao output -> {track} or {mb, of} or {phase}, else None."""
    if m := re.search(r"Writing track (\d+)", line):
        return {"track": int(m.group(1))}
    if m := re.search(r"Wrote (\d+) of (\d+) MB", line):
        return {"mb": int(m.group(1)), "of": int(m.group(2))}
    if "Writing lead-out" in line or "Flushing cache" in line:
        return {"phase": "finishing"}
    return None


def lines(stream):
    """Split a pipe on \\r as well as \\n (cdrdao redraws its progress line in place)."""
    buf = b""
    while chunk := stream.read(1):
        if chunk in (b"\r", b"\n"):
            if buf:
                yield buf.decode("latin-1")
            buf = b""
        else:
            buf += chunk
    if buf:
        yield buf.decode("latin-1")


def check_readback(want_sectors, got_sectors):
    """Problems (empty when the disc matches what we meant to write)."""
    if len(want_sectors) != len(got_sectors):
        return [f"disc has {len(got_sectors)} tracks, expected {len(want_sectors)}"]
    return [f"track {i}: {g} sectors on disc, expected {w}" for i, (w, g) in enumerate(zip(want_sectors, got_sectors), 1) if g != w]


def run_burn(device, srcs, title, performer, simulate, report, speed=None, run=subprocess.run, popen=subprocess.Popen, workdir=None):
    """The worker. srcs: [{path, title, secs}] in disc order. report(**state) is called as it goes.
    Raises RuntimeError with a plain message on any failure; always removes the decoded audio."""
    work = Path(tempfile.mkdtemp(prefix="rune-burn-", dir=workdir))
    try:
        info = parse_disk_info(run(["cdrdao", "disk-info", "--device", device], capture_output=True, text=True, timeout=60).stdout)
        if info["blocks"] is None:
            raise RuntimeError("could not read the blank disc in the drive")
        if not info["empty"] and not simulate:
            raise RuntimeError("the disc in the drive is not blank")
        sectors = [sectors_of(s["secs"]) for s in srcs]
        if sum(sectors) > info["blocks"]:
            raise RuntimeError(f"too long for this disc: {sum(sectors) / 75:.0f}s of {info['blocks'] / 75:.0f}s")
        if shutil.disk_usage(work).free < sum(sectors) * SECTOR_BYTES * 1.1:
            raise RuntimeError("not enough free disk space to decode the audio")
        wavs = []
        for i, s in enumerate(srcs, 1):
            report(phase="preparing", current=s["title"], done=i - 1, total=len(srcs))
            w = work / f"{i:02}.wav"
            r = run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(s["path"]), "-vn", "-ar", "44100", "-ac", "2",
                     "-c:a", "pcm_s16le", "-f", "wav", str(w)], capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError(f"could not decode {s['title']}: {(r.stderr or '').strip()[-200:]}")
            wavs.append(w)
        toc = work / "disc.toc"
        toc.write_text(build_toc(title, performer, [{"title": s["title"], "wav": w} for s, w in zip(srcs, wavs)]))
        r = run(["cdrdao", "show-toc", str(toc)], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("the track list was rejected: " + (r.stderr or r.stdout).strip()[-200:])
        subprocess.run(["gio", "mount", "-u", f"cdda://{Path(device).name}"], capture_output=True)   # let go of the drive; errors are fine
        cmd = ["cdrdao", "simulate" if simulate else "write", "--device", device] + (["--speed", str(speed)] if speed else []) + ["-n", str(toc)]
        report(phase="simulating" if simulate else "burning", current="", done=0, total=len(srcs))
        p = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        tail = []
        for ln in lines(p.stdout):
            tail = (tail + [ln])[-6:]
            if (g := parse_progress(ln)):
                if "track" in g:
                    report(done=g["track"] - 1, current=srcs[min(g["track"], len(srcs)) - 1]["title"])
                elif "mb" in g:
                    report(mb=g["mb"], of=g["of"])
                else:
                    report(phase=g["phase"])
        if p.wait():
            raise RuntimeError("the burner stopped: " + " | ".join(tail[-3:]))
        if not simulate:
            report(phase="verifying", current="")
            out = Path(work / "readback.toc")
            r = run(["cdrdao", "read-toc", "--fast-toc", "--device", device, str(out)], capture_output=True, text=True, timeout=300)
            if r.returncode or not out.exists():
                raise RuntimeError("burned, but the disc could not be read back to check it")
            import sys
            sys.path.append(str(Path(__file__).resolve().parent.parent))
            from discrip.metadata.cdtext import parse_toc
            got = [t.length for t in parse_toc(out.read_text(encoding="latin-1")).audio_tracks]
            if (bad := check_readback(sectors, got)):
                raise RuntimeError("read-back check failed: " + "; ".join(bad))
        report(phase="done", current="", done=len(srcs), total=len(srcs))
    finally:
        shutil.rmtree(work, ignore_errors=True)
