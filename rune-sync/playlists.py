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


direct = lambda: False      # set by runesync: True when the card is an MTP mount (no atomic rename there)


def write_direct(f, data):
    """Replace a small file on an MTP card, which can't rename. Stage the new bytes beside it first: if the phone
    won't take a write the old file is still there (unlinking first used to leave library.json deleted)."""
    f = Path(f)
    tmp = f.with_name(f.name + ".new")
    tmp.unlink(missing_ok=True)
    try:
        tmp.write_bytes(data)
        if tmp.stat().st_size != len(data):
            raise OSError(f"size mismatch on card ({tmp.stat().st_size} != {len(data)})")
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise                                   # the old file is untouched
    f.unlink(missing_ok=True)
    try:
        f.write_bytes(data)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def write_text_atomic(f, text):
    """Write a text file via a .part rename, or straight over the old file on MTP (rename is unreliable there)."""
    f = Path(f)
    f.parent.mkdir(parents=True, exist_ok=True)
    if direct():
        write_direct(f, text.encode("utf-8"))
        return
    tmp = f.with_name(f.name + ".part")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(f)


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
    def __init__(self, cfg, index, card_path, card_files, tracker=None, canon=lambda r: r):
        self.cfg, self.index, self.card_path, self.card_files = cfg, index, card_path, card_files
        self.tracker, self.canon = tracker, canon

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
        return [{"raw": r, "id": self._c(resolve(r, nfc))} for r in parse(_read(f))]

    def _c(self, rel):
        return self.canon(rel) if rel else rel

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
        have = {e["id"] for e in self.entries(name)}
        for rel in rels:
            rel = self._c(rel)
            if rel in self.index and rel not in have:
                cur.append("../" + rel)
                have.add(rel)
        self._write(name, cur)

    def remove(self, name, rels=(), raws=()):
        nfc = _nfc_map(self.index)
        drop, dropraw = {self._c(r) for r in rels}, set(raws)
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
        write_text_atomic(self._card_file(name), text)
        return missing

    def remove_card(self, name):
        """Delete only the phone's .m3u; tracks stay (they may be in other playlists)."""
        f = self._card_file(name)
        if f.is_file():
            f.unlink()

    def tracks_of(self, name):
        return [e["id"] for e in self.entries(name) if e["id"]]

    def summary(self):
        tr = self.tracker
        names = set(self.names()) | (set(tr.names()) if tr and tr.ready else set())
        out = []
        for n in sorted(names, key=str.lower):
            es = self.entries(n)
            out.append({"name": n, "n": len(es), "bad": sum(1 for e in es if not e["id"]),
                        "device": self.device_state(n), "sp": tr.summary(n) if tr and tr.ready else None})
        return out

    def view(self, name):
        """Entries for the playlist page. With a saved Spotify export, follows the Spotify order and
        includes tracks not in the library yet ({missing: true}); anything else in the master goes last."""
        entries = self.entries(name)
        st = self.tracker.status.get(name) if self.tracker and self.tracker.ready else None
        if not st:
            return {"entries": entries, "sp": None}
        key = lambda rel: unicodedata.normalize("NFC", str(Path(rel).with_suffix(""))).lower()   # FLAC/ALAC twins
        have = {key(e["id"]): e for e in entries if e["id"]}
        out, used, new = [], set(), []
        for r in st["rows"]:
            rel = self.tracker.eff(r)
            if not rel:
                out.append({"missing": True, "title": r["title"], "artist": r["artist"], "album": r["album"],
                            "uri": r["uri"], "dur": r["dur"]})
                continue
            hand = self.tracker.manual.get(r["uri"]) == rel
            k = key(rel)
            if k in have:
                used.add(k)
                out.append({**have[k], "inList": True, "uri": r["uri"], "manual": hand})
            else:
                rel = self._c(rel)
                out.append({"raw": "../" + rel, "id": rel, "inList": False, "uri": r["uri"], "manual": hand})
                if rel not in new:
                    new.append(rel)
        out += [{**e, "inList": True} for e in entries if not e["id"] or key(e["id"]) not in used]
        miss = sum(1 for r in st["rows"] if not self.tracker.eff(r))
        return {"entries": out, "sp": {"total": st["total"], "have": st["total"] - miss, "missing": miss, "new": new}}
