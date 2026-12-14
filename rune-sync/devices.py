"""Devices (#88): what rune-sync can send music to, and the pure parts of sending.

A device dict (what /api/devices returns) has: id, kind (card | mtp | disc), label, state, mounted, path, fs,
capacity {total, free, used}, tracks, albums, can_send, last_send, slow, note. Only the phone card (SD or MTP)
can send today; the optical drive reports its state so the burn work (#83) has a place to plug in.

Everything here is pure or takes its inputs as arguments, so it is tested without a server or a card.
"""
import hashlib, json, subprocess, threading, time
from pathlib import Path

SENT = Path.home() / ".cache" / "rune-sync" / "sent.json"   # card path -> fingerprint of what we last wrote there
_lock = threading.Lock()


# ---------- fingerprints: "has this track changed since we sent it?" ----------
def fingerprint(tags, cover=""):
    """Hash of the source tags plus the album cover (name:size). A tag or cover edit changes it; a plain
    re-index of an untouched file does not."""
    blob = json.dumps([tags or {}, cover or ""], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def load_sent(path=None):
    try:
        return json.loads(Path(path or SENT).read_text())
    except Exception:
        return {}


def record_sent(updates, drop=(), path=None):
    """updates: {card_path: fingerprint}. Safe to call from the worker threads."""
    p = Path(path or SENT)
    with _lock:
        cur = load_sent(p)
        cur.update(updates)
        for k in drop:
            cur.pop(k, None)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".part")
        tmp.write_text(json.dumps(cur, separators=(",", ":")))
        tmp.replace(p)


# ---------- the send planner ----------
def plan_send(rels, card_path, on_card, fp_now, fp_old, est):
    """Sort what the user picked into new / changed / same. Pure.

    rels       track ids (source relative paths); FLAC/ALAC twins that map to one card file count once
    card_path  rel -> path on the device
    on_card    {device path: size} of what is physically there
    fp_now     rel -> fingerprint of the source now
    fp_old     {device path: fingerprint recorded when we wrote it}
    est        rel -> estimated bytes on the device

    A file on the device with no recorded fingerprint (put there before this existed) counts as the same:
    we never re-send on a guess. Returns {new, changed, same: [rel], bytes, rewrite: [device path]}.
    """
    new, changed, same, seen = [], [], [], set()
    nbytes = 0
    for rel in rels:
        cp = card_path(rel)
        if cp in seen:
            continue
        seen.add(cp)
        if cp not in on_card:
            new.append(rel)
            nbytes += est(rel)
        elif cp in fp_old and fp_old[cp] != fp_now(rel):
            changed.append(rel)
            nbytes += max(0, est(rel) - (on_card.get(cp) or 0))
        else:
            same.append(rel)
    return {"new": new, "changed": changed, "same": same, "bytes": nbytes,
            "rewrite": [card_path(r) for r in changed]}


# ---------- optical drive ----------
def parse_optical(props):
    """State of a drive from `udevadm info --query=property` lines (a dict of KEY -> value).
    Returns {state: no disc | blank | audio cd | data disc | mixed disc, audio_tracks, writable}."""
    g = lambda k: props.get(k, "")
    if g("ID_CDROM_MEDIA") != "1":
        return {"state": "no disc", "audio_tracks": 0, "writable": False}
    audio = int(g("ID_CDROM_MEDIA_TRACK_COUNT_AUDIO") or 0)
    data = int(g("ID_CDROM_MEDIA_TRACK_COUNT_DATA") or 0)
    if g("ID_CDROM_MEDIA_STATE") == "blank":
        state = "blank"
    elif audio and data:
        state = "mixed disc"
    elif audio:
        state = "audio cd"
    else:
        state = "data disc"
    return {"state": state, "audio_tracks": audio, "writable": state == "blank" or g("ID_CDROM_MEDIA_STATE") == "appendable"}


def optical_drives(run=subprocess.run):
    """Optical drives on this machine as device dicts (state only; ripping/burning is #83). [] when none."""
    try:
        out = run(["lsblk", "-dn", "-o", "NAME,TYPE"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return []
    found = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[1] != "rom":
            continue
        name = parts[0]
        try:
            txt = run(["udevadm", "info", "--query=property", f"--name=/dev/{name}"], capture_output=True, text=True, timeout=5).stdout
        except Exception:
            txt = ""
        props = dict(l.split("=", 1) for l in txt.splitlines() if "=" in l)
        info = parse_optical(props)
        found.append({"id": f"disc:{name}", "kind": "disc", "label": (props.get("ID_MODEL") or name).replace("_", " "),
                      "state": info["state"], "mounted": info["state"] != "no disc", "path": f"/dev/{name}", "fs": "",
                      "capacity": None, "tracks": info["audio_tracks"], "albums": 0, "can_send": False,
                      "last_send": None, "slow": False,
                      "note": "burning and ripping arrive with the disc work (#83)"})
    return found


def now():
    return int(time.time())
