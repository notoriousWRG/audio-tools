"""`discrip dvd plan|build|burn`: video files to playable DVD-Video discs."""
import dataclasses
import json
import shutil
import sys
import tempfile
from pathlib import Path

from rich.console import Console

from .. import config, deps, drive, runner
from . import author, burn, encode, pack, probe

console = Console()
DVD_TOOLS = ["ffmpeg", "ffprobe", "dvdauthor", "genisoimage"]
BURN_TOOLS = ["growisofs", "eject"]
CAPACITY = {"sl": pack.SL_BYTES, "dl": pack.DL_BYTES}


def cmd_plan(args) -> int:
    deps.check(["ffprobe"])
    files = probe.sort_files(probe.find_videos([Path(p).expanduser() for p in args.inputs]), args.sort)
    if not files:
        console.print("[red]No video files found.[/red]")
        return 1
    media = []
    for f in files:
        try:
            m = probe.probe(f)
            if args.crop:
                m = probe.apply_crop(m, probe.detect_crop(m))
            media.append(m)
        except (ValueError, runner.RunError) as e:
            console.print(f"[yellow]skipping {f.name}: {e}[/yellow]")
    std = args.standard or encode.pick_standard(media)
    capacity = CAPACITY[args.layers]
    by_path = {m.path: m for m in media}
    items = [pack.Item(m.path, m.title, m.duration, m.aspect) for m in media]
    discs = pack.pack(items, capacity, args.min_vbr)
    manifest = {"standard": std, "capacity": capacity, "min_vbr": args.min_vbr, "discs": []}
    for n, d in enumerate(discs, 1):
        aspect = args.aspect or pack.disc_aspect(d)
        manifest["discs"].append({
            "number": n, "vbr": d.vbr, "aspect": aspect,
            "items": [{**{k: v for k, v in dataclasses.asdict(by_path[i.key]).items() if k != "path"},
                       "path": str(i.key)} for i in d.items]})
        console.print(f"[bold]Disc {n}[/bold]: {len(d.items)} titles, {d.seconds / 3600:.2f} h, "
                      f"{d.vbr} kbps video, {aspect}")
        for i in d.items:
            console.print(f"   {i.title}  [dim]{i.duration / 60:.1f} min {i.aspect}[/dim]")
    out = Path(args.output)
    out.write_text(json.dumps(manifest, indent=1))
    console.print(f"{len(discs)} disc(s) planned ({std.upper()}). Manifest: {out}")
    return 0


def _media(d: dict) -> probe.Media:
    crop = tuple(d["crop"]) if d.get("crop") else None
    return probe.Media(**{**d, "path": Path(d["path"]), "crop": crop})


def cmd_build(args) -> int:
    deps.check(DVD_TOOLS)
    mf = json.loads(Path(args.manifest).read_text())
    disc = next((d for d in mf["discs"] if d["number"] == args.disc), None)
    if disc is None:
        console.print(f"[red]No disc {args.disc} in the manifest ({len(mf['discs'])} discs).[/red]")
        return 1
    std, aspect, capacity = mf["standard"], disc["aspect"], mf["capacity"]
    usable = int(capacity * (1 - pack.OVERHEAD))
    items = [_media(i) for i in disc["items"]]
    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = config.load()
    scratch = config.root(cfg) / ".discrip-work"
    scratch.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(scratch).free < capacity * 3:
        raise RuntimeError(f"Need about {capacity * 3 / 1e9:.0f} GB free in {scratch} "
                           "(encoded video, authored VIDEO_TS, and the ISO).")
    work = Path(tempfile.mkdtemp(prefix="dvd-", dir=scratch))
    runner.set_log(work / "dvd.log")
    try:
        vbr = disc["vbr"]
        mpgs = {}
        for n, m in enumerate(items, 1):
            mpg = work / f"{n:02}.mpg"
            console.print(f"[bold]Encoding {n}/{len(items)}[/bold] {m.title} at {vbr} kbps")
            encode.encode(m, mpg, vbr, aspect, std)
            mpgs[n] = mpg
        for _ in range(3):  # re-encode the largest file if the mux came out over budget
            sizes = {n: p.stat().st_size for n, p in mpgs.items()}
            fix = encode.shrink_plan(sizes, usable, vbr)
            if not fix:
                break
            n, new = fix
            console.print(f"Over budget by {(sum(sizes.values()) - usable) / 1e6:.0f} MB; "
                          f"re-encoding title {n} at {new} kbps")
            encode.encode(items[n - 1], mpgs[n], new, aspect, std)
        else:
            raise RuntimeError("Could not get the encoded video under the disc capacity.")
        dest = work / "disc"
        xml = work / "disc.xml"
        xml.write_text(author.authoring_xml(
            [(mpgs[n], items[n - 1].duration) for n in mpgs], dest, std, aspect, args.chapter_min,
            loop=args.loop,
            marks=author.parse_marks(args.chapters) if args.chapters else None))
        console.print("Authoring VIDEO_TS...")
        author.author(xml, dest, std)
        (dest / "AUDIO_TS").mkdir(exist_ok=True)
        if not (dest / "VIDEO_TS" / "VIDEO_TS.IFO").exists():
            raise RuntimeError("dvdauthor did not produce VIDEO_TS/VIDEO_TS.IFO")
        iso = out_dir / f"disc-{args.disc:02}.iso"
        size = author.build_iso(dest, iso, args.label or f"DISC_{args.disc:02}")
        if size > capacity:
            iso.unlink()
            raise RuntimeError(f"ISO is {size / 1e6:.0f} MB, over the {capacity / 1e6:.0f} MB capacity.")
        console.print(f"[green]ISO ready:[/green] {iso}  ({size / 1e9:.2f} GB of {capacity / 1e9:.2f} GB). "
                      f"Preview it with: mpv dvd://  --dvd-device={iso}")
        if args.burn:
            return burn_iso(iso, args.device, args)
        return 0
    finally:
        runner.set_log(None)
        if args.keep_temp:
            console.print(f"Kept work files in {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)


def burn_iso(iso: Path, device: str | None, args) -> int:
    cfg = config.load()
    device = device or cfg["device"]
    deps.check(BURN_TOOLS)
    for n in range(1, args.copies + 1):
        if n > 1 or drive.status(device).state != "disc loaded":
            input(f"Insert a blank DVD for copy {n} of {args.copies} and press Enter...")
            drive.wait_for_disc(device)
        drive.release_gvfs(device)
        burn.preflight(iso.stat().st_size, device)
        if not args.yes and input(f"Burn {iso.name} (copy {n}/{args.copies})? A DVD-R can only be "
                                  "written once. [y/N] ").lower() != "y":
            console.print("Aborted.")
            return 1
        burn.run_live(burn.write_cmd(iso, device, args.speed))
        if not args.no_check:
            if sys.stdin.isatty() and drive.status(device).state != "disc loaded":
                input("Close the drive tray (it opens after writing), then press Enter to verify...")
            if problem := burn.verify(iso, device):
                console.print(f"[red]Read-back check FAILED:[/red] {problem}")
                drive.eject(device)
                return 1
            console.print("[green]Read-back check OK[/green] (disc matches the ISO byte for byte).")
        drive.eject(device)
        console.print(f"[green]Copy {n} done.[/green]")
    return 0


def cmd_verify(args) -> int:
    iso = Path(args.iso).expanduser()
    device = args.device or config.load()["device"]
    if problem := burn.verify(iso, device):
        console.print(f"[red]FAILED:[/red] {problem}")
        return 1
    console.print("[green]Disc matches the ISO byte for byte.[/green]")
    return 0


def cmd_burn(args) -> int:
    iso = Path(args.iso).expanduser()
    if not iso.is_file():
        console.print(f"[red]{iso} not found[/red]")
        return 1
    return burn_iso(iso, args.device, args)


def add_parser(sub):
    d = sub.add_parser("dvd", help="make playable DVD-Video discs from video files")
    ds = d.add_subparsers(dest="dvd_cmd", required=True)

    p = ds.add_parser("plan", help="probe files and decide which go on which disc (writes a manifest)")
    p.add_argument("inputs", nargs="+", help="video files or folders")
    p.add_argument("-o", "--output", default="dvd-manifest.json")
    p.add_argument("--sort", choices=["natural", "name", "mtime", "input"], default="natural")
    p.add_argument("--layers", choices=["sl", "dl"], default="sl", help="single (4.7 GB) or dual layer disc")
    p.add_argument("--min-vbr", type=int, default=pack.MIN_VBR, help="lowest video kbps before a disc counts as full")
    p.add_argument("--standard", choices=["ntsc", "pal"], help="default: from the sources' frame rates")
    p.add_argument("--no-crop", dest="crop", action="store_false",
                   help="don't detect and remove black bars baked into the files")
    p.add_argument("--aspect", choices=["4:3", "16:9"], help="default: per disc, the aspect with the most runtime")
    p.set_defaults(func=cmd_plan)

    b = ds.add_parser("build", help="encode, author and build the ISO for one disc of a manifest")
    b.add_argument("manifest")
    b.add_argument("--disc", type=int, default=1)
    b.add_argument("--out", default=".", help="where to put disc-NN.iso")
    b.add_argument("--chapter-min", type=int, default=5, help="chapter every N minutes (0 = none)")
    b.add_argument("--chapters", help="exact chapter times for a single-title disc, e.g. 0,6,36.3,1:52 "
                                      "(seconds or m:ss; overrides --chapter-min)")
    b.add_argument("--loop", action="store_true",
                   help="play the disc over and over: the last title jumps back to the first")
    b.add_argument("--label", help="ISO volume label")
    b.add_argument("--keep-temp", action="store_true")
    b.add_argument("--burn", action="store_true", help="burn the ISO once it is built")
    _burn_opts(b)
    b.set_defaults(func=cmd_build)

    r = ds.add_parser("burn", help="burn a finished DVD-Video ISO")
    r.add_argument("iso")
    _burn_opts(r)
    r.set_defaults(func=cmd_burn)


    v = ds.add_parser("verify", help="compare the disc in the drive with its ISO, byte for byte")
    v.add_argument("iso")
    v.set_defaults(func=cmd_verify)


def _burn_opts(p):
    p.add_argument("--copies", type=int, default=1)
    p.add_argument("--speed", type=int, default=4)
    p.add_argument("--yes", action="store_true", help="don't ask before burning")
    p.add_argument("--no-check", action="store_true", help="skip the read-back comparison")
