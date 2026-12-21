"""Match Spotify (Exportify) playlist rows against the library, and track what is still missing.

Shared by playlist-match/match.py (writes the master .m3u files) and the rune-sync server (shows the
missing tracks in the playlist view), so both always agree on what counts as "have it".
Stdlib only.
"""
import csv, difflib, hashlib, json, re, unicodedata
from collections import defaultdict
from pathlib import Path

CACHE = Path.home() / ".cache" / "rune-sync" / "spotify-status.json"


def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return s.strip()


def loose(s):
    s = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", s)                     # (feat. x), [Remastered]
    s = re.sub(r"\s-\s.*(remaster|version|mix|edit|mono|stereo|feat|live).*$", "", s, flags=re.I)
    s = re.sub(r"\b(feat|ft|featuring)\b.*$", "", s, flags=re.I)
    return norm(s)


def file_title(name):
    stem = Path(name).stem
    return re.sub(r"^\s*(\d+[-.]\s*)?\d+[\s._-]+", "", stem)          # "01 ", "1-02 ", "01. "


def pretty(stem):
    """CSV file stem -> playlist name (matches the master .m3u names)."""
    s = re.sub(r"\s+", " ", stem.replace("_", " ")).strip().title()
    return s.replace("(Clean)", "(clean)")


class Matcher:
    def __init__(self, rels, dur):
        """rels: library paths (order matters for tie-breaks); dur(rel) -> seconds."""
        self.rels, self.dur = list(rels), dur
        self.pos = {r: i for i, r in enumerate(self.rels)}
        self.by_strict, self.by_loose, self.info = defaultdict(list), defaultdict(list), {}
        for rel in self.rels:
            name = rel.split("/")[-1]
            t = file_title(name)
            self.by_strict[norm(t)].append(rel)
            self.by_loose[loose(t)].append(rel)
            parts = [norm(x) for x in rel.split("/")[:-1]]
            ft = loose(t)
            self.info[rel] = (parts, " ".join(parts), norm(name), ft, re.findall(r"\d+", ft))
        self._af = {}

    def _artist_files(self, a):
        """Library files whose path / filename mentions artist `a` (already normalised)."""
        if a not in self._af:
            a2 = re.sub(r"^the ", "", a)
            self._af[a] = {r for r, (_, pathn, fn, _, _) in self.info.items()
                           if a in pathn or a in fn or (a2 and a2 in pathn)}
        return self._af[a]

    def artist_ok(self, rel, artists, album, need_artist=False):
        parts, pathn, fn, _, _ = self.info[rel]
        for a in artists:
            a = norm(a)
            if not a:
                continue
            if a in pathn or a in fn:
                return True
            a2 = re.sub(r"^the ", "", a)
            if a2 and a2 in pathn:
                return True
        if need_artist:      # same album name under another artist is a different recording
            return False
        alb = norm(album)
        return bool(alb) and any(alb == p or alb in p for p in parts[1:])

    def fuzzy(self, title, artists, album):
        """Last resort for slightly-different names: similar title inside a file whose path matches the artist."""
        lt = loose(title)
        if len(lt) < 4:
            return None
        cand = set()
        for a in artists:
            a = norm(a)
            if a:
                cand |= self._artist_files(a)
        best, score = None, 0.0
        lt_digits = re.findall(r"\d+", lt)
        for rel in sorted(cand, key=self.pos.get):
            ft, fd = self.info[rel][3], self.info[rel][4]
            if not ft:
                continue
            r = 1.0 if lt.replace(" ", "") == ft.replace(" ", "") else difflib.SequenceMatcher(None, lt, ft).ratio()
            a, b = (lt, ft) if len(lt) <= len(ft) else (ft, lt)
            if r < 0.86 and a in b and len(a) >= 10:        # "Hallelujah" vs "Hallelujah Live Version"
                r = 0.86
            if lt_digits and fd and lt_digits != fd:        # "No. 0" vs "No 1" are different songs
                continue
            if "/" in title and r < 0.9:                    # medley/mashup titles: don't match just one half
                continue
            if r > score:
                best, score = rel, r
        return (best, round(score, 2)) if score >= 0.86 else None

    def find(self, row):
        """-> (rel, ("exact", durdiff) | ("fuzzy", score)) or (None, None)."""
        title = row["Track Name"]
        artists = [x.strip() for x in re.split(r";", row["Artist Name(s)"]) if x.strip()]
        artists += [x.strip() for x in re.split(r";", row.get("Album Artist Name(s)") or "") if x.strip()]
        album = row["Album Name"]
        cands = []
        for idx, key in ((self.by_strict, norm(title)), (self.by_loose, loose(title))):
            cands = [r for r in idx.get(key, []) if self.artist_ok(r, artists, album)]
            if cands:
                break
        if not cands:
            fz = self.fuzzy(title, artists, album)
            return (fz[0], ("fuzzy", fz[1])) if fz else (None, None)
        want = int(row["Track Duration (ms)"] or 0) / 1000
        best = min(cands, key=lambda r: abs(self.dur(r) - want))
        return best, ("exact", abs(self.dur(best) - want))


# Newer Exportify exports name some columns differently (and start with a BOM); map them onto the old names.
ALIASES = {"Duration (ms)": "Track Duration (ms)", "Release Date": "Album Release Date"}


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        for new, old in ALIASES.items():
            if new in row and old not in row:
                row[old] = row[new]
        row.setdefault("Album Artist Name(s)", "")
    return rows


class Tracker:
    """Per-playlist have/missing status from the saved Spotify exports; cached on disk."""

    def __init__(self, data_dir, index):
        self.dir, self.index = Path(data_dir), index
        self.status = {}        # playlist name -> {"total", "rows": [{title, artist, album, uri, dur, rel|None}]}
        self.ready = False
        self.manual_file = self.dir.parent / "manual-matches.json"
        try:
            self.manual = json.loads(self.manual_file.read_text())      # {track uri: library path}, picked by hand
        except Exception:
            self.manual = {}

    def set_manual(self, uri, rel):
        if rel:
            self.manual[uri] = rel
        else:
            self.manual.pop(uri, None)
        self.manual_file.write_text(json.dumps(self.manual, indent=1, sort_keys=True))

    def eff(self, row):
        """Library path for a Spotify row: the hand-picked one if it still exists, else the automatic match."""
        m = self.manual.get(row.get("uri"))
        return m if m in self.index else row["rel"]

    def names(self):
        return {pretty(p.stem): p for p in sorted(self.dir.glob("*.csv"))} if self.dir.is_dir() else {}

    def _fingerprint(self):
        h = hashlib.sha1(b"v2")
        for r in sorted(self.index):
            h.update(r.encode()); h.update(b"\0")
        for n, p in sorted(self.names().items()):
            h.update(n.encode()); h.update(str(p.stat().st_size).encode())
        return h.hexdigest()

    def refresh(self, force=False):
        fp = self._fingerprint()
        if not force:
            try:
                c = json.loads(CACHE.read_text())
                if c.get("fp") == fp:
                    self.status, self.ready = c["status"], True
                    return
            except Exception:
                pass
        m = Matcher(self.index, lambda r: self.index[r].get("dur") or 0)
        out = {}
        for name, p in self.names().items():
            rows = []
            for row in read_csv(p):
                rel, _ = m.find(row)
                rows.append({"title": row["Track Name"], "artist": row["Artist Name(s)"].replace(";", ", "),
                             "album": row["Album Name"], "uri": row["Track URI"],
                             "dur": round(int(row["Track Duration (ms)"] or 0) / 1000), "rel": rel})
            out[name] = {"total": len(rows), "rows": rows}
        self.status, self.ready = out, True
        try:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            CACHE.write_text(json.dumps({"fp": fp, "status": out}))
        except OSError:
            pass

    def summary(self, name):
        s = self.status.get(name)
        if not s:
            return None
        have = sum(1 for r in s["rows"] if self.eff(r))
        return {"total": s["total"], "have": have, "missing": s["total"] - have}
