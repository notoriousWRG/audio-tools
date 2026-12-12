"""cdparanoia per track, PCM checksums, double-read verification and resume."""
import hashlib
import json
import re
import subprocess
import threading
import time
import wave
import zlib
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import runner

CALLBACK = re.compile(r"##: (-?\d+) \[(\w+)\]")
SUSPECT = {"scratch", "repair", "skip", "dropped", "duped", "fixup_dropped", "fixup_duped", "readerr"}
IGNORED = {"wrote", "read", "verify", "finished"}  # routine progress, not warnings
MAX_READS = 5  # 2 initial reads + up to 3 re-reads


class RipAborted(RuntimeError):
    pass


@dataclass
class Read:
    path: str
    crc32: str
    md5: str
    samples: int
    warnings: dict = field(default_factory=dict)  # callback name -> count (non-routine only)

    @property
    def suspect(self) -> bool:
        return bool(SUSPECT & self.warnings.keys())


@dataclass
class TrackResult:
    number: int
    wav: str
    crc32: str
    md5: str
    samples: int
    status: str  # verified | majority | best-read | skipped
    reads: list[Read] = field(default_factory=list)
    suspect: bool = False

    def to_json(self):
        d = asdict(self)
        d["reads"] = [{"crc32": r.crc32, "warnings": r.warnings} for r in self.reads]
        return d


def pcm_sums(path: Path) -> tuple[str, str, int]:
    crc, md5, n = 0, hashlib.md5(), 0
    with wave.open(str(path)) as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (2, 2, 44100):
            raise RuntimeError(f"{path.name}: not 16-bit/44.1 kHz stereo")
        while chunk := w.readframes(44100):
            crc = zlib.crc32(chunk, crc)
            md5.update(chunk)
            n += len(chunk) // 4
    return f"{crc:08x}", md5.hexdigest(), n


class ReadTimeout(RuntimeError):
    """cdparanoia ran too long or went silent (usually a damaged spot on the disc)."""


@dataclass
class Limits:
    total: float | None = None  # seconds one read of the track may take
    stall: float | None = None  # seconds without any cdparanoia output before giving up

    @staticmethod
    def for_track(cfg: dict, sectors: int, total: float | None = None, stall: float | None = None) -> "Limits":
        seconds = sectors / 75
        auto = max(cfg.get("read_timeout_min", 180), cfg.get("read_timeout_factor", 4) * seconds)
        return Limits(total or auto, stall or cfg.get("stall_timeout", 90))


def read_track(device: str, number: int, dest: Path, on_progress=None, limits: Limits | None = None) -> Read:
    """One cdparanoia pass over a single track into dest (written via a .part file).
    Raises ReadTimeout (after killing cdparanoia) when the limits are exceeded."""
    limits = limits or Limits()
    part = dest.with_suffix(".part.wav")
    cmd = ["cdparanoia", "-d", device, "-e", "-w", str(number), str(part)]
    runner.log("$ " + " ".join(cmd))
    counts: Counter = Counter()
    tail: list[str] = []
    state = {"wrote": 0, "last": time.monotonic()}

    def pump(stream):
        for line in stream:
            state["last"] = time.monotonic()
            if m := CALLBACK.match(line):
                name = m.group(2)
                if name not in IGNORED:
                    counts[name] += 1
                elif name == "wrote":
                    state["wrote"] += 1
                    if on_progress and state["wrote"] % 500 == 0:
                        on_progress(state["wrote"])
            elif line.strip():
                tail.append(line.strip())
                del tail[:-8]

    p = subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True, errors="replace", bufsize=1)
    reader = threading.Thread(target=pump, args=(p.stderr,), daemon=True)
    reader.start()
    started, why = time.monotonic(), None
    try:
        while p.poll() is None:
            time.sleep(0.5)
            now = time.monotonic()
            if limits.total and now - started > limits.total:
                why = f"exceeded {limits.total:.0f}s for one read"
            elif limits.stall and now - state["last"] > limits.stall:
                why = f"no output for {limits.stall:.0f}s"
            if why:
                break
    finally:
        if p.poll() is None:  # timeout, or Ctrl-C while waiting
            p.kill()
            try:
                p.wait(timeout=30)  # a drive stuck in I/O can ignore the kill for a while
            except subprocess.TimeoutExpired:
                runner.log("  cdparanoia did not exit after kill; continuing")
    reader.join(timeout=5)
    if why:
        part.unlink(missing_ok=True)
        runner.log(f"  track {number}: TIMEOUT, {why} (warnings so far: {dict(counts)})")
        raise ReadTimeout(f"track {number}: {why}")
    if p.returncode != 0:
        part.unlink(missing_ok=True)
        raise runner.RunError(cmd, p.returncode, "\n".join(tail))
    part.rename(dest)
    crc, md5, n = pcm_sums(dest)
    r = Read(str(dest), crc, md5, n, dict(counts))
    runner.log(f"  track {number}: crc32={crc} md5={md5} samples={n} warnings={dict(counts) or 'none'}")
    return r


MAX_TIMEOUTS = 2  # give up on a track after this many timed-out reads


def verify_track(device: str, number: int, workdir: Path, choose_on_fail, on_progress=None,
                 limits: Limits | None = None) -> TrackResult:
    """Double-read verification. choose_on_fail(number, reads) -> 'best' | 'skip' | 'abort'.
    A read that times out counts as a failed attempt; after MAX_TIMEOUTS the chooser decides."""
    done = workdir / f"{number:02}.json"
    wav = workdir / f"{number:02}.wav"
    if done.exists() and wav.exists():  # resume
        d = json.loads(done.read_text())
        crc, md5, n = pcm_sums(wav)
        if crc == d["crc32"]:
            runner.log(f"  track {number}: resumed from verified {wav.name}")
            return TrackResult(number, str(wav), crc, md5, n, d["status"], suspect=d.get("suspect", False),
                               reads=[Read(str(wav), r["crc32"], "", n, r["warnings"]) for r in d["reads"]])
    reads: list[Read] = []
    timeouts, attempts = 0, 0
    status = chosen = None
    while chosen is None and attempts < MAX_READS and timeouts < MAX_TIMEOUTS:
        try:
            reads.append(read_track(device, number, workdir / f"{number:02}.r{attempts}.wav", on_progress, limits))
        except ReadTimeout as e:
            timeouts += 1
            runner.log(f"  {e} (timeout {timeouts}/{MAX_TIMEOUTS})")
        attempts += 1
        if len(reads) >= 2:
            top, count = Counter(r.crc32 for r in reads).most_common(1)[0]
            if count >= 2:
                chosen = next(r for r in reads if r.crc32 == top)
                status = "verified" if len(reads) == 2 else "majority"
                if status == "majority":
                    runner.log(f"  track {number}: majority CRC {top} ({count}/{len(reads)} reads)")
            elif attempts < MAX_READS:
                runner.log(f"  track {number}: reads differ, re-reading ({attempts}/{MAX_READS})")
    timed_out = chosen is None and timeouts >= MAX_TIMEOUTS
    if chosen is None:
        choice = choose_on_fail(number, reads)
        if choice == "abort":
            raise RipAborted(f"track {number} could not be read " + ("(timed out)" if timed_out else "consistently"))
        if choice == "best" and reads:
            status, chosen = "best-read", min(reads, key=lambda r: sum(r.warnings.values()))
        else:
            status = "skipped"
    suspect = status in ("best-read", "skipped") or any(r.suspect for r in reads)
    if suspect:
        runner.log(f"  track {number}: SUSPECT, possible scratch ({[r.warnings for r in reads]})")
    if chosen:
        Path(chosen.path).replace(wav)
    for r in reads:
        Path(r.path).unlink(missing_ok=True)
    res = TrackResult(number, str(wav) if chosen else "", chosen.crc32 if chosen else "",
                      chosen.md5 if chosen else "", chosen.samples if chosen else 0, status, reads, suspect)
    if status != "skipped":  # a skipped track is retried when the rip is rerun
        done.write_text(json.dumps(res.to_json()))
    return res
