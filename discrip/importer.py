"""`discrip import DIR`: adopt WAV/FLAC rips made by other tools into the library."""
import re
from pathlib import Path

from rich.console import Console

from . import cli_rip, config, deps, disc, drive, review, rip, runner
from .metadata import cache, cdtext, merge
from .metadata.cdtext import Toc, TocTrack, fmt_msf

console = Console()
SECTOR_SAMPLES = 588
EXTS = {".wav", ".flac"}


def natural_key(p: Path):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", p.name)]


def find_audio(folder: Path) -> list[Path]:
    files = sorted((p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in EXTS), key=natural_key)
    if not files:
        raise RuntimeError(f"No .wav or .flac files in {folder}")
    return files


def sums_for(path: Path, work: Path) -> rip.TrackResult:
    """PCM checksums of a WAV or FLAC source, as an 'imported' result."""
    wav = path
    if path.suffix.lower() == ".flac":
        wav = work / (path.stem + ".dec.wav")
        runner.run(["flac", "--decode", "--silent", "--force", "-o", wav, path])
    crc, md5, n = rip.pcm_sums(wav)
    return rip.TrackResult(0, str(wav), crc, md5, n, "imported")


def clean_stems(files: list[Path]) -> list[str]:
    stems = cdtext.clean_titles([f.stem for f in files])
    return [s if not re.fullmatch(r"(?i)track\s*\d+", s) else "" for s in stems]


def synthetic_toc(folder: Path, files: list[Path], results: list[rip.TrackResult]) -> tuple[Toc, bool]:
    """A TOC built from file lengths (tracks back to back from sector 0), plus whether it is exact."""
    name = folder.name
    album = f"{folder.parent.name} - {name}" if re.fullmatch(r"(?i)(disc|cd|disk)\s*\d+", name) else name
    tracks, pos, exact = [], 0, True
    for i, (r, title) in enumerate(zip(results, clean_stems(files)), 1):
        sectors, rem = divmod(r.samples, SECTOR_SAMPLES)
        exact &= rem == 0
        sectors += rem > 0
        tracks.append(TocTrack(i, "AUDIO", pos, sectors, 0, {"TITLE": title} if title else {}))
        pos += sectors
    return Toc(tracks, {"TITLE": album}), exact


def match_drive(toc: Toc, results: list[rip.TrackResult], drive_toc: Toc):
    """Require the same track count and lengths (within one frame) as the disc in the drive."""
    audio = drive_toc.audio_tracks
    if len(audio) != len(results):
        raise RuntimeError(f"Disc in the drive has {len(audio)} tracks but the folder has {len(results)}.")
    for r, t in zip(results, audio):
        if abs(r.samples / SECTOR_SAMPLES - t.length) > 1:
            raise RuntimeError(f"Track {t.number} length differs: folder {fmt_msf(round(r.samples / SECTOR_SAMPLES))}"
                               f" vs disc {fmt_msf(t.length)}. This is not the same disc.")


def cmd_import(args) -> int:
    cfg = config.load()
    root = config.root(cfg)
    deps.check(["flac"])
    folder = Path(args.dir).expanduser().resolve()
    files = find_audio(folder)
    device = args.device or cfg["device"]
    work = root / ".discrip-work" / ("import-" + re.sub(r"\W+", "_", folder.name))
    work.mkdir(parents=True, exist_ok=True)
    runner.set_log(work / "rip.log")
    runner.log(f"== discrip import {folder}")
    console.print(f"Reading {len(files)} files ...")
    results = []
    for i, f in enumerate(files, 1):
        r = sums_for(f, work)
        r.number = i
        results.append(r)

    toc_raw = None
    if args.match_drive:
        deps.check(deps.SCAN)
        if drive.status(device).state != "disc loaded":
            console.print(f"[red]--match-drive needs the disc in {device}[/red]")
            return 1
        drive.release_gvfs(device)
        toc, toc_raw = disc.read_toc(device)
        match_drive(toc, results, toc)
        console.print("[green]Track count and lengths match the disc in the drive.[/green]")
    else:
        toc, exact = synthetic_toc(folder, files, results)
    ids = disc.disc_ids(toc)
    info = merge.build(toc, ids, offline=args.offline, library_root=root)
    if not args.match_drive:
        info.notes.append("No drive match: IDs/TOC derived from file lengths" + ("" if exact else " (approximate: lengths are not whole sectors)"))
        if not exact:
            info.ids = {**info.ids, "musicbrainz": "", "freedb": ""}
    cli_rip.apply_flags(info, args)
    for n in info.notes:
        console.print(f"[dim]{n}[/dim]")
    if not cli_rip.confirm_metadata(info, cfg, args):
        console.print("Nothing imported.")
        return 0
    dest = review.output_dir(info, cfg)
    if dest.exists() and any(dest.iterdir()):
        console.print(f"[red]{dest} already exists and is not empty. Pick another path (--path).[/red]")
        return 1
    if not args.match_drive:
        info.ids = {**info.ids, "toc": info.ids.get("toc", "")}
    cache.save_last(info.values)
    args.no_eject = True  # import never ejects; the disc is only used for matching
    rc = cli_rip._finish(args, cfg, info, toc, ids, results, work, dest, device if args.match_drive else None,
                         toc_raw=toc_raw, extra={"imported_from": str(folder)})
    if rc in (0, 3):
        console.print("Originals were not touched. Each new FLAC's PCM MD5 equals its original's; "
                      "delete the originals yourself if you want them gone.")
    return rc


def add_parser(sub):
    i = sub.add_parser("import", help="adopt rips made by other tools (a folder of WAV/FLAC)")
    i.add_argument("dir")
    i.add_argument("--match-drive", action="store_true", help="use the TOC/CD-Text/IDs of the disc in the drive")
    i.add_argument("--offline", action="store_true", help="skip MusicBrainz")
    cli_rip.common_flags(i)
    i.set_defaults(func=cmd_import, dry_run=False, on_fail=None)
