"""argparse subcommands and top-level flow."""
import argparse
import sys

from rich.console import Console
from rich.table import Table

from . import config, deps, disc, drive
from .metadata.cdtext import fmt_msf
from .runner import RunError

console = Console()


def cmd_scan(args) -> int:
    cfg = config.load()
    device = args.device or cfg["device"]
    drives = drive.find_drives()
    if not drives:
        console.print("No optical drives found.")
        return 1
    for d in drives:
        st = drive.status(d)
        console.print(f"{d}: {st.state}")
    st = drive.status(device)
    if st.state != "disc loaded":
        console.print(f"No disc to scan in {device} ({st.state}).")
        return 0
    deps.check(deps.SCAN)
    kind = disc.classify(st)
    console.print(f"Disc type: [bold]{kind}[/bold]")
    if kind not in (disc.AUDIO_CD, disc.ENHANCED_CD):
        return 0
    drive.release_gvfs(device)
    toc, _ = disc.read_toc(device)
    ids = disc.disc_ids(toc)
    info = _build_info(toc, ids, args)
    _print_scan(toc, ids, info)
    return 0


def _build_info(toc, ids, args):
    from .metadata import merge
    return merge.build(toc, ids, offline=args.offline)


def _print_scan(toc, ids, info):
    audio = toc.audio_tracks
    console.print(
        f"{len(audio)} audio tracks, total {fmt_msf(toc.leadout)}\n"
        f"CD-Text album: {toc.text.get('TITLE') or '(none)'}   artist: {toc.text.get('PERFORMER') or '(blank)'}\n"
        f"MusicBrainz disc ID: {ids.musicbrainz}   freedb ID: {ids.freedb}"
    )
    for note in info.notes:
        console.print(f"[dim]{note}[/dim]")
    t = Table()
    for col in ("#", "Start", "Length", "Pregap", "CD-Text title"):
        t.add_column(col, justify="right" if col in ("#", "Length", "Pregap") else "left")
    for tr in audio:
        t.add_row(str(tr.number), fmt_msf(tr.start), fmt_msf(tr.length),
                  fmt_msf(tr.pregap) if tr.pregap else "", tr.text.get("TITLE", ""))
    console.print(t)
    console.print("[bold]Proposed metadata[/bold]")
    for name, val in info.values.items():
        console.print(f"  {name:10} {val if val not in (None, '') else '[red](missing)[/red]'}  [dim]{info.sources.get(name, '')}[/dim]")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="discrip", description="Back up audio CDs and audiobooks.")
    p.add_argument("--device", help="optical drive (default from config: /dev/sr0)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="read-only: show what is in the drive and all metadata found")
    s.add_argument("--offline", action="store_true", help="skip MusicBrainz")
    s.set_defaults(func=cmd_scan)
    from . import cli_rip
    cli_rip.add_parser(sub)
    from . import burn, importer, verify
    verify.add_parser(sub)
    importer.add_parser(sub)
    burn.add_parser(sub)
    from .dvd import cli as dvd_cli
    dvd_cli.add_parser(sub)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args) or 0
    except deps.MissingTools as e:
        console.print(f"[red]{e}[/red]")
        return 2
    except (RunError, RuntimeError, OSError) as e:
        console.print(f"[red]Error:[/red] {e}")
        return 1
    except KeyboardInterrupt:
        console.print("\nInterrupted. Work files are kept so the rip can resume.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
