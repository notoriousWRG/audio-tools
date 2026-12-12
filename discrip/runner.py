"""Single subprocess helper: logs the command line and raises errors that carry stderr."""
import subprocess
from pathlib import Path
from typing import TextIO


class RunError(RuntimeError):
    def __init__(self, cmd, returncode, stderr):
        self.cmd, self.returncode, self.stderr = cmd, returncode, stderr
        super().__init__(f"{cmd[0]} failed (exit {returncode}): {' '.join(map(str, cmd))}\n{stderr.strip()}")


_log: TextIO | None = None


def set_log(path: Path | None):
    """Send command logging to this file (None disables it)."""
    global _log
    if _log:
        _log.close()
    _log = open(path, "a", encoding="utf-8") if path else None


def log(msg: str):
    if _log:
        _log.write(msg.rstrip("\n") + "\n")
        _log.flush()


def run(cmd, *, check=True, binary=False, **kw) -> subprocess.CompletedProcess:
    cmd = [str(c) for c in cmd]
    log("$ " + " ".join(cmd))
    p = subprocess.run(cmd, capture_output=True, text=not binary, **kw)
    if check and p.returncode != 0:
        err = p.stderr if not binary else p.stderr.decode(errors="replace")
        log(f"  -> exit {p.returncode}: {err.strip()[-500:]}")
        raise RunError(cmd, p.returncode, err)
    return p
