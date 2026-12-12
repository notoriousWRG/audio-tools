"""Master playlists (<music>/_playlists/*.m3u) and their generated phone copies. Stdlib only.

The master is the only copy anyone edits; paths are relative to the _playlists folder and point at
the source files (../Artist/Album/01 Song.flac). The phone copy lives in <card>/Playlists/<Name>.m3u
with each path rewritten to what is actually on the card, in the same relative shape.
"""
import hashlib, os, posixpath, re, shutil, time, unicodedata
from pathlib import Path

DIRNAME = "_playlists"
TRASH = "_deleted"          # deleted masters are moved here, never unlinked
FAVORITES = "Favorites"
CARD_DIR = "Playlists"
BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def clean_name(name):
    n = BAD.sub("_", (name or "").strip()).strip(". ")
    return n[:120]


def _read(path):
    b = Path(path).read_bytes()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            pass
    return b.decode("utf-8", "replace")


def parse(text):
    """Raw path lines, in order (comments / #EXTINF skipped)."""
    return [l.strip() for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]


def _nfc_map(index):
    return {unicodedata.normalize("NFC", r): r for r in index}


def resolve(raw, nfc):
    """Raw playlist path -> index key, or None if it does not point at a known library file."""
    p = posixpath.normpath(posixpath.join(DIRNAME, raw.replace("\\", "/")))
    if p.startswith(("..", "/")):
        return None
    return nfc.get(unicodedata.normalize("NFC", p))


class Playlists:
    def __init__(self, cfg, index, card_path, card_files):
        self.cfg, self.index, self.card_path, self.card_files = cfg, index, card_path, card_files

    # -- masters
    @property
    def root(self):
        return Path(self.cfg["src"]) / DIRNAME

    def names(self):
        try:
            return sorted((f.stem for f in self.root.glob("*.m3u")), key=str.lower)
        except OSError:
            return []

    def _file(self, name):
        n = clean_name(name)
        if not n or n != name.strip():
            raise ValueError("bad playlist name")
        return self.root / f"{n}.m3u"

    def entries(self, name):
        """[{raw, id|None}] for one master."""
        f = self._file(name)
        if not f.is_file():
            return []
        nfc = _nfc_map(self.index)
        return [{"raw": r, "id": resolve(r, nfc)} for r in parse(_read(f))]

    def _write(self, name, raws):
        self.root.mkdir(exist_ok=True)
        lines = ["#EXTM3U"]
        nfc = _nfc_map(self.index)
        for r in raws:
            rel = resolve(r, nfc)
            info = self.index.get(rel) if rel else None
            if info:
                t = info.get("tags") or {}
                lines.append(f"#EXTINF:{round(info.get('dur') or 0)},{t.get('artist') or ''} - {t.get('title') or ''}")
            lines.append(r)
        f = self._file(name)
        tmp = f.with_name(f.name + ".part")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.replace(f)

    def create(self, name):
        f = self._file(name)
        if f.exists():
            raise ValueError("a playlist with that name exists")
        self._write(name, [])

    def add(self, name, rels):
        f = self._file(name)
        if not f.exists():
            if name != FAVORITES:
                raise ValueError("no such playlist")
        cur = [e["raw"] for e in self.entries(name)]
        nfc = _nfc_map(self.index)
        have = {resolve(r, nfc) for r in cur}
        for rel in rels:
            if rel in self.index and rel not in have:
                cur.append("../" + rel)
                have.add(rel)
        self._write(name, cur)

    def remove(self, name, rels=(), raws=()):
        nfc = _nfc_map(self.index)
        drop, dropraw = set(rels), set(raws)
        keep = [e["raw"] for e in self.entries(name) if not ((e["id"] and e["id"] in drop) or e["raw"] in dropraw)]
        self._write(name, keep)

    def delete(self, name):
        f = self._file(name)
        if f.is_file():
            t = self.root / TRASH
            t.mkdir(exist_ok=True)
            f.replace(t / f"{f.stem}.{int(time.time())}.m3u")

    # -- phone copy
    def _card_file(self, name):
        return Path(self.cfg["dest"]) / CARD_DIR / f"{clean_name(name)}.m3u"

    def card_text(self, name):
        """What the phone copy should say right now (only tracks actually on the card), plus counts."""
        cf = self.card_files()
        lines, missing = ["#EXTM3U"], 0
        for e in self.entries(name):
            rel = e["id"]
            if not rel:
                continue
            cp = self.card_path(rel)
            if cp in cf:
                lines.append("../" + cp)
            else:
                missing += 1
        return "\n".join(lines) + "\n", missing

    def device_state(self, name):
        """none | current | stale, and how many master tracks are not on the card yet."""
        text, missing = self.card_text(name)
        f = self._card_file(name)
        if not Path(self.cfg["dest"]).is_dir() or not f.is_file():
            return {"state": "none", "missing": missing}
        try:
            same = hashlib.sha1(f.read_bytes()).digest() == hashlib.sha1(text.encode()).digest()
        except OSError:
            same = False
        return {"state": "current" if same and not missing else "stale", "missing": missing}

    def write_card(self, name):
        text, missing = self.card_text(name)
        f = self._card_file(name)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".part")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(f)
        return missing

    def remove_card(self, name):
        """Delete only the phone's .m3u; tracks stay (they may be in other playlists)."""
        f = self._card_file(name)
        if f.is_file():
            f.unlink()

    def tracks_of(self, name):
        return [e["id"] for e in self.entries(name) if e["id"]]

    def summary(self):
        out = []
        for n in self.names():
            es = self.entries(n)
            out.append({"name": n, "n": len(es), "bad": sum(1 for e in es if not e["id"]),
                        "device": self.device_state(n)})
        return out
