"""`discrip burn DIR`: burn an archived disc folder back to an audio CD (DAO, with CD-Text)."""
import re
import shutil
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from mutagen.flac import FLAC
from rich.console import Console

from . import config, deps, disc, drive, runner
from .metadata.cdtext import fmt_msf

console = Console()
SECTOR_SAMPLES = 588
SECTOR_BYTES = 2352
CDTEXT_MAX = 80  # keep each CD-Text field well inside what players display
BAD_STATUS = {"skipped"}  # tracks with no audio at all
SUSPECT_STATUS = {"best-read", "suspect"}


@dataclass
class BurnTrack:
    number: int
    title: str
    flac: Path
    sectors: int
    suspect: bool = False
    wav: Path | None = None


@dataclass
class BurnDisc:
    title: str
    performer: str
    tracks: list[BurnTrack]
    warnings: list[str] = field(default_factory=list)

    @property
    def sectors(self) -> int:
        return sum(t.sectors for t in self.tracks)


@dataclass
class DiskInfo:
    blocks: int | None
    empty: bool
    rewritable: bool
    medium: str = ""


_TRANSLIT = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"',
    "–": "-", "—": "-", "…": "...", "ß": "ss", "æ": "ae", "Æ": "AE",
    "ø": "o", "Ø": "O", "œ": "oe", "Œ": "OE", " ": " ",
})


def ascii_text(s: str, limit: int = CDTEXT_MAX) -> str:
    """CD-Text is ASCII here: transliterate accents and punctuation, drop anything left over."""
    s = unicodedata.normalize("NFKD", s.translate(_TRANSLIT))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = "".join(c for c in s if 32 <= ord(c) < 127)
    return re.sub(r"\s+", " ", s).strip()[:limit].strip()


def toc_quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def load_disc(folder: Path, allow_suspect: bool = False, skip: tuple[int, ...] = ()) -> BurnDisc:
    """Read an archived disc folder (FLACs + info.json) into something burnable."""
    import json
    flacs = sorted(folder.glob("*.flac"))
    if not flacs:
        raise RuntimeError(f"No FLAC files in {folder}. Pass an archived disc folder, e.g. '.../Disc 01'.")
    try:
        info = json.loads((folder / "info.json").read_text())
    except (OSError, ValueError):
        info = {}
    by_number = {t["track"]: t for t in info.get("tracks", []) if "track" in t}

    tracks, warnings = [], []
    for f in flacs:
        audio = FLAC(f)
        tags = audio.tags or {}
        try:
            num = int(tags["TRACKNUMBER"][0].split("/")[0])
        except (KeyError, ValueError, IndexError):
            raise RuntimeError(f"{f.name} has no usable TRACKNUMBER tag") from None
        meta = by_number.get(num, {})
        if audio.info.total_samples % SECTOR_SAMPLES:
            warnings.append(f"track {num}: {audio.info.total_samples} samples is not a whole number of CD "
                            "sectors; the last sector will be padded with silence")
        title = (tags.get("TITLE") or [meta.get("title", "")])[0]
        suspect = bool(meta.get("suspect")) or meta.get("status") in SUSPECT_STATUS
        tracks.append(BurnTrack(num, title, f, -(-audio.info.total_samples // SECTOR_SAMPLES), suspect))
    if skip:
        tracks = [t for t in tracks if t.number not in skip]
        by_number = {n: t for n, t in by_number.items() if n not in skip}
        warnings.append(f"leaving out track(s) {', '.join(map(str, sorted(skip)))}; the rest play back-to-back "
                        "and are renumbered on the disc")
    tracks.sort(key=lambda t: t.number)

    numbers = [t.number for t in tracks]
    expected = sorted(by_number) or list(range(1, max(numbers) + 1))
    missing = [n for n in expected if n not in numbers]
    if len(set(numbers)) != len(numbers):
        raise RuntimeError(f"Duplicate track numbers in {folder}: {numbers}")
    if missing:
        raise RuntimeError(f"Cannot burn a faithful copy: no audio for track(s) {', '.join(map(str, missing))} "
                           "(skipped or missing). Re-rip them first.")
    if bad := [n for n in expected if by_number.get(n, {}).get("status") in BAD_STATUS]:
        raise RuntimeError(f"Track(s) {', '.join(map(str, bad))} were skipped when ripping. Re-rip them first.")
    if suspects := [t.number for t in tracks if t.suspect]:
        msg = f"track(s) {', '.join(map(str, suspects))} are suspect (not verified; may click or skip)"
        if not allow_suspect:
            raise RuntimeError(f"Refusing to burn: {msg}. Re-rip, or pass --allow-suspect.")
        warnings.append(msg)

    meta = info.get("metadata", {})
    cdt = info.get("cdtext", {}).get("disc", {})
    book = meta.get("title") or ""
    n = meta.get("disc")
    title = cdt.get("TITLE") or (f"{book} - Disc {n}" if book and n else book or folder.name)
    performer = meta.get("artist") or cdt.get("PERFORMER", "")
    return BurnDisc(ascii_text(title), ascii_text(performer), tracks, warnings)


def build_toc(d: BurnDisc) -> str:
    """cdrdao TOC: DAO, zero extra pregaps (gaps live at the end of the previous track, as ripped)."""
    def text(title, performer):
        # cdrdao refuses CD-Text without PERFORMER; the original discs use a single space
        return f"    TITLE {toc_quote(title)}\n    PERFORMER {toc_quote(performer or ' ')}"

    out = ["CD_DA", "", "CD_TEXT {", "  LANGUAGE_MAP { 0 : EN }", "  LANGUAGE 0 {", text(d.title, d.performer),
           "  }", "}"]
    for t in d.tracks:
        if t.wav is None:
            raise RuntimeError(f"track {t.number} has not been decoded yet")
        out += ["", f"// Track {t.number}", "TRACK AUDIO", "NO COPY", "NO PRE_EMPHASIS", "TWO_CHANNEL_AUDIO",
                "CD_TEXT {", "  LANGUAGE 0 {", text(ascii_text(t.title), d.performer), "  }", "}",
                f"FILE {toc_quote(str(t.wav))} 0"]
    return "\n".join(out) + "\n"


def parse_disk_info(text: str) -> DiskInfo:
    """Parse `cdrdao disk-info` output."""
    def field_(name):
        m = re.search(rf"^{re.escape(name)}\s*:\s*(.*)$", text, re.M)
        return m.group(1).strip() if m else ""
    blocks = re.search(r"\((\d+) blocks", field_("Total Capacity"))
    return DiskInfo(
        blocks=int(blocks.group(1)) if blocks else None,
        empty=field_("CD-R empty").lower() == "yes",
        rewritable=field_("CD-RW").lower() == "yes",
        medium=field_("CD-R medium"),
    )


def read_disk_info(device: str) -> DiskInfo:
    return parse_disk_info(runner.run(["cdrdao", "disk-info", "--device", device]).stdout)


def preflight(d: BurnDisc, info: DiskInfo, device: str, assume_yes: bool = False) -> None:
    """Raise unless this disc will fit on, and can be written to, the blank in the drive."""
    if info.blocks is None:
        raise RuntimeError("Could not read the capacity of the disc in the drive. Is it a blank CD-R?")
    total = d.sectors
    spare = info.blocks - total
    console.print(f"Blank: {fmt_msf(info.blocks)} capacity {info.medium and f'({info.medium})'}; "
                  f"disc needs {fmt_msf(total)}, spare {spare / 75:.1f}s")
    if spare < 0:
        raise RuntimeError(
            f"Disc is {-spare / 75:.0f}s too long for this blank ({fmt_msf(total)} vs {fmt_msf(info.blocks)}). "
            "Splitting it across discs is not implemented yet (milestone 6).")
    if not info.empty:
        if not info.rewritable:
            raise RuntimeError("The disc in the drive is not blank and cannot be erased. Insert a blank CD-R.")
        if not assume_yes and input("CD-RW is not empty. Erase it? [y/N] ").strip().lower() != "y":
            raise RuntimeError("Not erasing; aborted.")
        runner.run(["cdrdao", "blank", "--device", device, "--blank-mode", "minimal", "-n"])


def decode(d: BurnDisc, work: Path) -> None:
    for t in d.tracks:
        t.wav = work / f"{t.number:02}.wav"
        runner.run(["flac", "--decode", "--silent", "--force", "-o", t.wav, t.flac])


def run_live(cmd) -> None:
    """Run a long command with its progress output on the terminal; log the command line."""
    cmd = [str(c) for c in cmd]
    runner.log("$ " + " ".join(cmd))
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        runner.log(f"  -> exit {rc}")
        raise runner.RunError(cmd, rc, "(see output above)")


def write_cmd(device: str, toc: Path, speed: int | None, driver: str | None, simulate: bool) -> list:
    cmd = ["cdrdao", "simulate" if simulate else "write", "--device", device]
    if driver:
        cmd += ["--driver", driver]
    if speed:
        cmd += ["--speed", speed]
    return cmd + ["-n", toc]


def check_readback(d: BurnDisc, device: str) -> list[str]:
    """Read the TOC back from the written disc; return problems (empty when it matches)."""
    drive.release_gvfs(device)
    toc, _ = disc.read_toc(device, fast=False)
    audio = toc.audio_tracks
    problems = []
    if len(audio) != len(d.tracks):
        problems.append(f"disc has {len(audio)} tracks, expected {len(d.tracks)}")
        return problems
    for want, got in zip(d.tracks, audio):
        if got.length != want.sectors:
            problems.append(f"track {want.number}: {got.length} sectors on disc, expected {want.sectors}")
        if got.text.get("TITLE", "") != ascii_text(want.title):
            problems.append(f"track {want.number}: CD-Text title {got.text.get('TITLE', '')!r}, "
                            f"expected {ascii_text(want.title)!r}")
    return problems


def cmd_burn(args) -> int:
    cfg = config.load()
    device = args.device or cfg["device"]
    folder = Path(args.folder).expanduser()
    if not folder.is_dir():
        console.print(f"[red]{folder} is not a folder[/red]")
        return 1
    deps.check(deps.BURN)
    d = load_disc(folder, args.allow_suspect, tuple(args.skip_tracks))
    console.print(f"[bold]{d.title}[/bold]  performer: {d.performer or '(none)'}  "
                  f"{len(d.tracks)} tracks, {fmt_msf(d.sectors)}")
    for w in d.warnings:
        console.print(f"[yellow]warning:[/yellow] {w}")
    speed = args.speed or cfg["burn_speed"]
    driver = args.driver if args.driver is not None else cfg["burn_driver"]
    mode = "simulation (nothing is written)" if args.simulate else "REAL burn"
    console.print(f"{args.copies} cop{'y' if args.copies == 1 else 'ies'}, {mode}, speed {speed}x, "
                  f"driver {driver or 'auto'}")

    scratch = config.root(cfg) / ".discrip-work"
    scratch.mkdir(parents=True, exist_ok=True)
    need = d.sectors * SECTOR_BYTES
    if shutil.disk_usage(scratch).free < need * 1.1:
        raise RuntimeError(f"Need about {need / 1e6:.0f} MB free in {scratch} for the decoded audio")
    work = Path(tempfile.mkdtemp(prefix="burn-", dir=scratch))
    runner.set_log(work / "burn.log")
    try:
        decode(d, work)
        toc_path = work / "disc.toc"
        toc_path.write_text(build_toc(d))
        runner.run(["cdrdao", "show-toc", toc_path])  # syntax/length sanity check, no drive needed
        if args.dry_run:
            console.print(toc_path.read_text(), markup=False, highlight=False)
            console.print("Dry run: command would be: " + " ".join(
                map(str, write_cmd(device, Path("disc.toc"), speed, driver, args.simulate))),
                markup=False, highlight=False, soft_wrap=True)
            return 0

        for n in range(1, args.copies + 1):
            if n > 1 or drive.status(device).state != "disc loaded":
                input(f"Insert a blank CD-R for copy {n} of {args.copies} and press Enter...")
                drive.wait_for_disc(device)
            drive.release_gvfs(device)
            preflight(d, read_disk_info(device), device, args.yes)
            if not args.yes and not args.simulate:
                if input(f"Burn copy {n} of {args.copies} now? This cannot be undone. [y/N] ").lower() != "y":
                    console.print("Aborted.")
                    return 1
            console.print(f"[bold]Copy {n}/{args.copies}[/bold]: {'simulating' if args.simulate else 'burning'}...")
            run_live(write_cmd(device, toc_path, speed, driver, args.simulate))
            if args.simulate:
                console.print("[green]Simulation succeeded.[/green]")
                continue
            if not args.no_check:
                if problems := check_readback(d, device):
                    for p in problems:
                        console.print(f"[red]check:[/red] {p}")
                    drive.eject(device)
                    return 1
                console.print("[green]Read-back check OK[/green] (track count, lengths, CD-Text titles).")
            drive.eject(device)
            console.print(f"[green]Copy {n} done.[/green] Label it: {d.title}")
        return 0
    finally:
        runner.set_log(None)
        if args.keep_temp:
            console.print(f"Kept work files in {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)


def add_parser(sub):
    b = sub.add_parser("burn", help="burn an archived disc folder to a blank audio CD (CD-Text included)")
    b.add_argument("folder", help="archived disc folder, e.g. '~/Music/Audio Books/Action Bible/Disc 05'")
    b.add_argument("--copies", type=int, default=1, help="number of discs to burn (default 1)")
    b.add_argument("--simulate", action="store_true", help="laser-off test write; the blank is not used up")
    b.add_argument("--dry-run", action="store_true", help="decode and show the TOC and command; no drive access")
    b.add_argument("--speed", type=int, help="write speed (default from config, 16)")
    b.add_argument("--driver", help="cdrdao driver, e.g. generic-mmc:0x10 ('' for auto-detect)")
    b.add_argument("--yes", action="store_true", help="don't ask before burning or erasing a CD-RW")
    b.add_argument("--allow-suspect", action="store_true", help="burn even if some tracks were not verified")
    b.add_argument("--skip-tracks", type=lambda v: [int(x) for x in v.split(",")], default=[], metavar="N,N",
                   help="leave these archive track numbers off the disc (no silence is inserted)")
    b.add_argument("--no-check", action="store_true", help="skip the read-back check after burning")
    b.add_argument("--keep-temp", action="store_true", help="keep the decoded WAVs and TOC")
    b.set_defaults(func=cmd_burn)
