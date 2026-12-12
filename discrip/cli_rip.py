"""`discrip rip`: detect -> identify -> review -> rip -> encode -> tag -> archive -> eject."""
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import questionary
from rich.console import Console

from . import archive, config, deps, disc, drive, encode, paths, redo, review, rip, runner
from .metadata import cache, merge
from .metadata.cdtext import fmt_msf

console = Console()


def common_flags(r):
    """Flags shared by rip, batch and import."""
    r.add_argument("--yes", "-y", action="store_true", help="no prompts: use detected/flag/cached values")
    r.add_argument("--path", help="output folder (overrides the template)")
    r.add_argument("--cover", help="cover image file or URL")
    r.add_argument("--type", dest="f_type", choices=["audiobook", "music"])
    for f in ("title", "author", "narrator", "publisher", "year", "series", "genre"):
        r.add_argument(f"--{f}")
    r.add_argument("--disc", type=int)
    r.add_argument("--disc-total", type=int)
    r.add_argument("--no-eject", action="store_true")


def rip_flags(r):
    common_flags(r)
    r.add_argument("--dry-run", action="store_true", help="show what would happen; write nothing")
    r.add_argument("--offline", action="store_true", help="skip MusicBrainz")
    r.add_argument("--read-timeout", type=float, metavar="SECS",
                   help="max seconds for one read of a track (default: max(180, 4x track length))")
    r.add_argument("--stall-timeout", type=float, metavar="SECS",
                   help="give up on a read after this long with no output (default 90)")
    r.add_argument("--on-exists", choices=["ask", "all", "failed", "cancel"], default=None,
                   help="when the output folder already has a rip: ask (default), re-rip everything "
                        "(old copy is set aside), re-rip only failed/missing tracks, or cancel")
    r.add_argument("--on-fail", choices=["ask", "best", "skip", "abort"], default=None,
                   help="when a track cannot be read consistently: keep the best read and mark it suspect "
                        "(default; skips the track if nothing could be read), skip it, abort, or ask")


def add_parser(sub):
    r = sub.add_parser("rip", help="rip the audio CD in the drive to verified, tagged FLAC")
    rip_flags(r)
    r.set_defaults(func=cmd_rip)
    b = sub.add_parser("batch", help="rip disc after disc: eject, prompt for the next, repeat")
    rip_flags(b)
    b.add_argument("--max-discs", type=int, help="stop after this many discs")
    b.set_defaults(func=cmd_batch, dry_run=False)


def apply_flags(info, args):
    m = {"title": args.title, "artist": args.author, "narrator": args.narrator, "publisher": args.publisher,
         "year": args.year, "series": args.series, "genre": args.genre, "disc": args.disc,
         "disc_total": args.disc_total, "type": args.f_type}
    for k, v in m.items():
        if v is not None:
            info.set(k, v, "flag")
    if args.path:
        info.path_override = args.path
    if args.cover:
        info.cover, info.cover_source = args.cover, "flag"


def confirm_metadata(info, cfg, args) -> bool:
    """Show the review screen (interactive unless --yes/--dry-run). False means the user quit."""
    if args.yes or getattr(args, "dry_run", False):
        review.show(info, cfg)
        if info.values.get("artist") in (None, ""):
            console.print("[yellow]No author/artist set; the folder will have no author level.[/yellow]")
        return True
    return review.interactive(info, cfg) != "quit"


def cmd_rip(args) -> int:
    cfg = config.load()
    device = args.device or cfg["device"]
    root = config.root(cfg)
    deps.check(deps.RIP)
    st = drive.status(device)
    if st.state != "disc loaded":
        console.print(f"No disc in {device} ({st.state}).")
        return 1
    kind = disc.classify(st)
    if kind != disc.AUDIO_CD:
        console.print(f"This is a {kind}; only plain audio CDs are supported so far.")
        return 1
    drive.release_gvfs(device)
    toc, fast_raw = disc.read_toc(device)
    ids = disc.disc_ids(toc)
    info = merge.build(toc, ids, offline=args.offline, library_root=root)
    apply_flags(info, args)
    for n in info.notes:
        console.print(f"[dim]{n}[/dim]")

    if not confirm_metadata(info, cfg, args):
        console.print("Nothing ripped.")
        return 4 if getattr(args, "in_batch", False) else 0

    dest = review.output_dir(info, cfg)
    mode, dest = _resolve_existing(args, cfg, ids, dest)
    if mode in ("cancel", "quit"):
        console.print("Nothing ripped.")
        if getattr(args, "in_batch", False):
            return 4
        return 0 if mode == "quit" else 1
    plan = [(t, paths.track_filename(cfg, info.values, t.number, t.title)) for t in info.tracks]
    if mode == "failed":
        existing = redo.load(dest)
        plan = [p for p in plan if p[0].number in existing.bad]
    if args.dry_run:
        console.print(f"\n[bold]Dry run.[/bold] Would rip {len(plan)} tracks to {dest}:")
        for t, name in plan:
            console.print(f"  {name}  ({fmt_msf(t.length)})")
        return 0

    cache.save(ids.musicbrainz, {"values": {k: v for k, v in info.values.items() if v not in (None, "")},
                                 "path_override": info.path_override, "cover": info.cover})
    cache.save_last(info.values)

    work = root / ".discrip-work" / ids.freedb  # same filesystem as the library, not tmpfs
    work.mkdir(parents=True, exist_ok=True)
    runner.set_log(work / "rip.log")
    runner.log(f"== discrip rip {datetime.now():%Y-%m-%d %H:%M:%S} device={device} disc={ids.musicbrainz}/{ids.freedb}")
    choose = _chooser(args)
    results = []
    try:
        t0 = time.monotonic()
        for tr in (t for t, _ in plan):
            console.print(f"Track {tr.number:2}/{len(info.tracks)} {tr.title} ({fmt_msf(tr.length)}) ... ", end="")
            res = rip.verify_track(device, tr.number, work, choose,
                                   limits=rip.Limits.for_track(cfg, tr.length, args.read_timeout, args.stall_timeout))
            results.append(res)
            flag = " [yellow]SUSPECT[/yellow]" if res.suspect else ""
            console.print(f"{res.status}{flag}  crc {res.crc32}  [{time.monotonic() - t0:.0f}s]")
    except (rip.RipAborted, runner.RunError) as e:
        console.print(f"\n[red]Rip stopped:[/red] {e}\nVerified tracks are kept in {work}; rerun to resume.")
        return 1

    if mode == "failed":
        return _finish_failed(args, cfg, info, toc, existing, results, work, device)
    return _finish(args, cfg, info, toc, ids, results, work, dest, device)


def _resolve_existing(args, cfg, ids, dest: Path) -> tuple[str, Path]:
    """Decide what to do when dest already holds a rip. Returns (mode, dest) with mode one of
    new (folder is free), all (full re-rip, old copy set aside), failed (only bad tracks), cancel."""
    while dest.exists() and any(dest.iterdir()):
        existing = redo.load(dest)
        console.print(f"\n[yellow]{dest} already has a rip:[/yellow]")
        for line in existing.describe():
            console.print(f"  {line}")
        usable = bool(existing.bad) and existing.same_disc(ids)
        if existing.data and existing.bad and not usable:
            console.print("  [yellow]The disc in the drive is not the one this folder was ripped from, "
                          "so only the whole disc can be re-ripped.[/yellow]")
        choice = args.on_exists
        if choice == "failed" and not usable:
            console.print("[red]Nothing to re-read in that folder (no failed tracks, or a different disc).[/red]")
            return "cancel", dest
        if choice in (None, "ask") and getattr(args, "dry_run", False):
            console.print("[dim](dry run: the real run would ask what to do with it)[/dim]")
            return "new", dest
        if choice in (None, "ask") and args.yes:
            console.print("[red]Pick --on-exists all|failed, use --path for another folder, or run without --yes.[/red]")
            return "cancel", dest
        if choice in (None, "ask"):
            choices = []
            if usable:
                choices.append(questionary.Choice(f"re-rip only the failed/missing tracks ({', '.join(map(str, existing.bad))})", "failed"))
            choices += [questionary.Choice("re-rip the whole disc (old copy is set aside, not deleted)", "all"),
                        questionary.Choice("save to a different folder", "path"),
                        questionary.Choice("cancel", "cancel")]
            choice = questionary.select("What now?", choices=choices).ask() or "cancel"
        if choice == "cancel" and args.on_exists in (None, "ask"):
            return "quit", dest  # the user chose to stop, not an error
        if choice == "path":
            text = questionary.path("New output folder:", default=str(dest)).ask()
            if not text:
                return "quit", dest
            dest = Path(text).expanduser()
            args.on_exists = None  # a flag meant for the first folder must not decide for this one
            continue
        return choice, dest
    return "new", dest


def _chooser(args):
    mode = args.on_fail or "best"

    def choose(number, reads):
        if mode != "ask":
            return {"best": "best", "skip": "skip", "abort": "abort"}[mode]
        console.print(f"\n[red]Track {number}: reads never agreed[/red] ({[r.crc32 for r in reads]})")
        return questionary.select("What now?", choices=[
            questionary.Choice("keep the best read (mark suspect)", "best"),
            questionary.Choice("skip this track (mark it missing)", "skip"),
            questionary.Choice("abort", "abort")]).ask() or "abort"
    return choose


def _finish(args, cfg, info, toc, ids, results, work, dest, device, toc_raw=None, extra=None) -> int:
    now = datetime.now()
    kept = [r for r in results if r.status != "skipped"]
    bad = [r.number for r in results if r.status in ("best-read", "skipped")]
    verify = archive.verify_label({r.number: r.status for r in results})
    runner.log(f"verify: {verify}")

    stage = work / "out"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir()
    cover = encode.fetch_cover(info.cover, stage / "cover.jpg")
    if info.cover and not cover:
        console.print("[yellow]Cover could not be fetched; continuing without it.[/yellow]")
    files = {}
    for r in kept:
        tr = info.tracks[r.number - 1]
        name = paths.track_filename(cfg, info.values, tr.number, tr.title)
        out = stage / name
        encode.encode(Path(r.wav), out, cfg["flac_level"])
        encode.tag(out, info=info, track=tr, total=len(info.tracks), ids=info.ids,
                   verify="double-read OK" if r.status == "verified" else r.status, cover=cover, now=now)
        from mutagen.flac import FLAC
        if f"{FLAC(out).info.md5_signature:032x}" != r.md5:
            raise RuntimeError(f"{name}: FLAC PCM MD5 does not match the ripped WAV")
        files[r.number] = name
        runner.log(f"  encoded {name} (md5 ok)")

    # full TOC (pregaps, ISRC) for the archive; fall back to the fast one
    if toc_raw is None and device:
        try:
            _, toc_raw = disc.read_toc(device, fast=False)
        except runner.RunError as e:
            console.print(f"[yellow]Full TOC read failed ({e.returncode}); archiving the fast TOC.[/yellow]")
            _, toc_raw = disc.read_toc(device, fast=True)
    if toc_raw:
        (stage / "disc.toc").write_text(toc_raw, encoding="latin-1")
    (stage / "disc.cue").write_text(archive.cue_sheet(toc, info, files))
    archive.write_info(stage, info, results, verify, toc, now, {"drive": device, **(extra or {})})
    runner.log("== done")
    runner.set_log(None)
    shutil.copyfile(work / "rip.log", stage / "rip.log")

    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if any(dest.iterdir()):  # full re-rip, confirmed earlier: keep the old copy outside the library scan
            old = config.root(cfg) / ".discrip-work" / "replaced" / f"{now:%Y%m%d-%H%M%S} {dest.name}"
            old.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(dest, old)
            console.print(f"[dim]Previous copy moved to {old}[/dim]")
        else:
            dest.rmdir()
    os.rename(stage, dest)
    archive.append_catalog(config.root(cfg), {
        "date": now.strftime("%Y-%m-%d %H:%M"), "discid": ids.freedb, "mb_discid": ids.musicbrainz,
        "type": info.values.get("type"), "title": info.values.get("title"), "disc": info.values.get("disc"),
        "disc_total": info.values.get("disc_total") or "", "tracks": len(kept), "length": fmt_msf(toc.leadout),
        "path": str(dest), "verify": verify})
    shutil.rmtree(work, ignore_errors=True)
    console.print(f"\n[green]Done:[/green] {len(kept)} tracks -> {dest}\nVerify: {verify}")
    if not args.no_eject and device:
        drive.eject(device)
    runner.run(["notify-send", "discrip", f"Finished ripping {info.values.get('title')} (disc {info.values.get('disc')})"],
               check=False)
    return 0 if not bad else 3


def _finish_failed(args, cfg, info, toc, existing, results, work, device) -> int:
    """Encode the re-read tracks that came out better and fold them into the existing folder."""
    now, dest = datetime.now(), existing.dest
    accepted = [r for r in results if redo.improves(existing.status(r.number), r.status)]
    kept_old = [r.number for r in results if r not in accepted]
    runner.log(f"re-read: improved {[r.number for r in accepted]}, unchanged {kept_old}")
    if accepted:
        stage = work / "out"
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir()
        cover = dest / "cover.jpg" if (dest / "cover.jpg").exists() else encode.fetch_cover(info.cover, stage / "cover.jpg")
        from mutagen.flac import FLAC
        new_files = {}
        for r in accepted:
            tr = info.tracks[r.number - 1]
            name = paths.track_filename(cfg, info.values, tr.number, tr.title)
            out = stage / name
            encode.encode(Path(r.wav), out, cfg["flac_level"])
            encode.tag(out, info=info, track=tr, total=len(info.tracks), ids=info.ids,
                       verify="double-read OK" if r.status == "verified" else r.status, cover=cover, now=now)
            if f"{FLAC(out).info.md5_signature:032x}" != r.md5:
                raise RuntimeError(f"{name}: FLAC PCM MD5 does not match the ripped WAV")
            new_files[r.number] = out
        for n, out in new_files.items():  # everything encoded fine: now touch the library
            old = existing.flacs.get(n)
            shutil.move(out, dest / out.name)
            if old and old.name != out.name:
                old.unlink(missing_ok=True)
        redo.update_info(existing, accepted, info, now)
        files = {n: p.name for n, p in redo.flacs_by_track(dest).items()}
        (dest / "disc.cue").write_text(archive.cue_sheet(toc, info, files))
    final = redo.load(dest)
    verify = final.data["verify"]
    runner.log(f"verify: {verify}")
    runner.set_log(None)
    with open(dest / "rip.log", "a", encoding="utf-8") as f:
        f.write(f"\n== re-read of tracks {[r.number for r in results]} ==\n" + (work / "rip.log").read_text())
    if accepted:
        archive.append_catalog(config.root(cfg), {
            "date": now.strftime("%Y-%m-%d %H:%M"), "discid": info.ids.get("freedb"), "mb_discid": info.ids.get("musicbrainz"),
            "type": info.values.get("type"), "title": info.values.get("title"), "disc": info.values.get("disc"),
            "disc_total": info.values.get("disc_total") or "", "tracks": len(final.flacs),
            "length": fmt_msf(toc.leadout), "path": str(dest), "verify": verify})
    shutil.rmtree(work, ignore_errors=True)
    console.print(f"\n[green]Updated {dest}:[/green] {len(accepted)} of {len(results)} re-read track(s) improved.\nVerify: {verify}")
    if kept_old:
        console.print(f"[yellow]Still not clean (old result kept): {', '.join(map(str, kept_old))}[/yellow]")
    if not args.no_eject and device:
        drive.eject(device)
    runner.run(["notify-send", "discrip", f"Re-read finished for {info.values.get('title')} (disc {info.values.get('disc')})"],
               check=False)
    return 0 if not final.bad else 3


def cmd_batch(args) -> int:
    cfg = config.load()
    device = args.device or cfg["device"]
    args.no_eject, args.in_batch = False, True
    done = 0
    if drive.status(device).state != "disc loaded":
        console.print("[bold]Insert the first disc[/bold]  (Ctrl-C to cancel)")
        try:
            wait_for_disc(device)
        except KeyboardInterrupt:
            return 0
    while True:
        rc = cmd_rip(args)
        done += 1
        if rc == 4:
            break
        if rc not in (0, 3) and (args.yes or not questionary.confirm("That disc failed. Continue with the next?", default=False).ask()):
            return rc
        if args.max_discs and done >= args.max_discs:
            break
        # per-disc flags must not repeat for the next disc
        args.disc = args.path = args.cover = None
        last = cache.load_last()
        nxt = f"{last.get('title', 'next disc')}, Disc {int(last.get('disc', 0)) + 1}?" if last.get("title") else "next disc"
        console.print(f"\n[bold]Insert next disc ({nxt})[/bold]  (Ctrl-C to finish)")
        try:
            wait_for_disc(device)
        except KeyboardInterrupt:
            break
    console.print(f"Batch finished: {done} disc(s).")
    return 0


def wait_for_disc(device: str):
    drive.wait_for_disc(device, timeout=float("inf"), poll=2)
    time.sleep(3)  # let the drive spin up before the TOC read
