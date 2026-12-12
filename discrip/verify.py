"""`discrip verify`: flac -t over the library, plus a check against the PCM MD5s in info.json."""
import json
from pathlib import Path

from mutagen.flac import FLAC
from rich.console import Console

from . import config, runner

console = Console()


def find_flacs(path: Path) -> list[Path]:
    return sorted(p for p in path.rglob("*.flac") if ".discrip-work" not in p.parts)


def check_file(flac: Path, expected_md5: str | None = None) -> str | None:
    """Return None when the file is good, else a short problem description."""
    r = runner.run(["flac", "--test", "--silent", flac], check=False)
    if r.returncode != 0:
        return "flac -t failed: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1]
    if expected_md5:
        try:
            if f"{FLAC(flac).info.md5_signature:032x}" != expected_md5:
                return "PCM MD5 differs from info.json"
        except Exception as e:  # mutagen raises assorted errors on damaged headers
            return f"unreadable tags/header: {e}"
    return None


def expected_md5s(folder: Path) -> dict[str, str]:
    """track number -> md5 from the folder's info.json (empty when there is none)."""
    try:
        data = json.loads((folder / "info.json").read_text())
        return {str(t["track"]): t["pcm_md5"] for t in data["tracks"]}
    except (OSError, ValueError, KeyError):
        return {}


def verify_tree(path: Path) -> tuple[int, list[tuple[Path, str]]]:
    flacs = find_flacs(path)
    bad, cache = [], {}
    for f in flacs:
        if f.parent not in cache:
            cache[f.parent] = expected_md5s(f.parent)
        expect = None
        try:
            expect = cache[f.parent].get(str(int(FLAC(f)["TRACKNUMBER"][0])))
        except Exception:
            pass  # damaged tags: flac -t will report the real problem
        if problem := check_file(f, expect):
            bad.append((f, problem))
    return len(flacs), bad


def cmd_verify(args) -> int:
    path = Path(args.path).expanduser() if args.path else config.root(config.load())
    if not path.exists():
        console.print(f"[red]{path} does not exist[/red]")
        return 1
    total, bad = verify_tree(path)
    for f, why in bad:
        console.print(f"[red]BAD[/red] {f}: {why}")
    console.print(f"{total - len(bad)} OK, {len(bad)} bad, {total} FLAC files under {path}")
    return 1 if bad else 0


def add_parser(sub):
    v = sub.add_parser("verify", help="flac -t over the library; report bad files")
    v.add_argument("path", nargs="?", help="folder to check (default: library root)")
    v.set_defaults(func=cmd_verify)
