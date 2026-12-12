"""Interactive review/edit screen (rich + questionary)."""
import questionary
from rich.console import Console
from rich.table import Table

from . import paths
from .metadata.cdtext import fmt_msf
from .metadata.model import FIELDS, LABELS, OPTIONAL, TYPES, DiscInfo

console = Console()
INT_FIELDS = {"disc", "disc_total"}


def show(info: DiscInfo, cfg: dict):
    ids = info.ids
    console.rule(f"[bold]{info.values.get('title') or '(untitled)'}[/bold]")
    t = Table(show_header=True, header_style="bold")
    t.add_column("Field")
    t.add_column("Value")
    t.add_column("Source", style="dim")
    for f in FIELDS:
        v = info.values.get(f)
        if v in (None, ""):
            shown = "[bold red]— missing —[/bold red]" if f not in OPTIONAL or f in ("narrator", "year") else "[yellow]— (optional) —[/yellow]"
        else:
            shown = str(v)
        t.add_row(LABELS.get(f, f), shown, info.sources.get(f, ""))
    console.print(t)
    console.print(f"Cover: {info.cover or '(none)'}   IDs: MB {ids.get('musicbrainz')}  freedb {ids.get('freedb')}")
    console.print(f"[bold]Output:[/bold] {output_dir(info, cfg)}" + ("  [dim](custom path)[/dim]" if info.path_override else ""))
    tt = Table(show_header=True, header_style="bold")
    for c in ("#", "Title", "Length", "Source"):
        tt.add_column(c)
    for tr in info.tracks:
        tt.add_row(str(tr.number), tr.title, fmt_msf(tr.length), tr.source)
    console.print(tt)


def output_dir(info: DiscInfo, cfg: dict):
    return paths.disc_dir(cfg, info.values, info.path_override)


def coerce(field: str, text: str):
    text = text.strip()
    if field in INT_FIELDS:
        return int(text) if text else None
    return text or None


def edit_field(info: DiscInfo, name: str, text: str):
    if name == "type" and text not in TYPES:
        raise ValueError(f"type must be one of {TYPES}")
    info.set(name, coerce(name, text), "user")


def interactive(info: DiscInfo, cfg: dict) -> str:
    """Loop until the user picks rip or quit. Returns 'rip' or 'quit'."""
    while True:
        show(info, cfg)
        missing = [f for f in info.missing() if f in ("artist", "narrator", "year", "disc_total")]
        hint = f" (not set: {', '.join(LABELS.get(m, m) for m in missing)} — can be skipped)" if missing else ""
        action = questionary.select(
            "What next?" + hint,
            choices=["rip", "edit field", "edit tracks", "change path", "set cover", "quit"],
        ).ask()
        if action in (None, "quit"):
            return "quit"
        if action == "rip":
            return "rip"
        if action == "edit field":
            name = questionary.select("Field", choices=[questionary.Choice(LABELS.get(f, f), f) for f in FIELDS]).ask()
            if not name:
                continue
            if name == "type":
                val = questionary.select("Type", choices=list(TYPES)).ask()
            else:
                val = questionary.text(f"{LABELS.get(name, name)} (blank to clear)", default=str(info.values.get(name) or "")).ask()
            if val is not None:
                try:
                    edit_field(info, name, val)
                except ValueError as e:
                    console.print(f"[red]{e}[/red]")
        elif action == "edit tracks":
            for tr in info.tracks:
                new = questionary.text(f"Track {tr.number}", default=tr.title).ask()
                if new is None:
                    break
                if new != tr.title:
                    tr.title, tr.source = new, "user"
        elif action == "change path":
            val = questionary.text("Output folder (blank = use the template)", default=info.path_override or "").ask()
            if val is not None:
                info.path_override = val.strip() or None
        elif action == "set cover":
            val = questionary.text("Cover URL or file (blank = none)", default=info.cover or "").ask()
            if val is not None:
                info.cover, info.cover_source = val.strip() or None, "user"
