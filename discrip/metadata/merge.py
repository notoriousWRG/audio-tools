"""Merge metadata sources by priority (user cache > MusicBrainz > CD-Text > guesses) and guess the disc type."""
from pathlib import Path

from . import cache, cdtext, musicbrainz
from .model import DiscInfo, TrackInfo

SPOKEN_TYPES = {"audiobook", "spoken word", "audio drama"}


def guess_type(title: str, track_titles: list[str], mb: dict | None, has_disc_no: bool,
               library_root: Path | None) -> tuple[str, list[str]]:
    """Score audiobook signals; returns (type, reasons)."""
    score, why = 0, []
    if mb and SPOKEN_TYPES & {t.lower() for t in mb.get("secondary_types", [])}:
        score += 3
        why.append("MusicBrainz marks it audiobook/spoken word")
    if has_disc_no:
        score += 1
        why.append('"Disc N" in the title')
    low = title.lower()
    if any(k in low or any(k in t.lower() for t in track_titles[:3]) for k in ("chapter", "unabridged", "read by")):
        score += 2
        why.append("audiobook keyword in titles")
    prefixes = [t.strip()[:3] for t in track_titles[:2]]
    if prefixes[:1] == ["000"] or prefixes[:1] == ["001"]:
        score += 1
        why.append("track titles are numbered from 000/001")
    if library_root and title and (library_root / "Audio Books").is_dir():
        for p in (library_root / "Audio Books").glob("*/*"):
            if p.name.lower() == title.lower():
                score += 2
                why.append(f"existing folder under Audio Books/ ({p.parent.name}/{p.name})")
                break
        else:
            if (library_root / "Audio Books" / title).exists():
                score += 2
                why.append("existing folder under Audio Books/")
    return ("audiobook" if score >= 2 else "music"), why


def build(toc, ids, offline=False, library_root: Path | None = None, use_cache=True) -> DiscInfo:
    info = DiscInfo()
    info.ids = {"freedb": ids.freedb, "musicbrainz": ids.musicbrainz, "toc": ids.mb_toc}
    audio = toc.audio_tracks
    cd_titles = [t.text.get("TITLE", "") for t in audio]

    # --- lowest priority first; later layers overwrite earlier ones ---
    layers: list[tuple[str, dict]] = []
    album_raw = toc.text.get("TITLE", "")
    title, disc_no = cdtext.split_disc_number(album_raw) if album_raw else ("", None)
    cd_layer = {}
    if title:
        cd_layer["title"] = title
    if toc.text.get("PERFORMER"):
        cd_layer["artist"] = toc.text["PERFORMER"]
    layers.append(("CD-Text", cd_layer))
    layers.append(("guess from album name", {"disc": disc_no} if disc_no else {}))

    mbd = None
    if not offline:
        try:
            mbd = musicbrainz.lookup(ids.musicbrainz)
            info.notes.append(f"MusicBrainz: matched release {mbd['mbid']}")
        except musicbrainz.NoMatch:
            info.notes.append("MusicBrainz: no match for this disc ID")
        except Exception as e:  # network down, etc.; the rip must still work
            info.notes.append(f"MusicBrainz lookup failed ({e}); continuing without it")
    if mbd:
        layers.append(("MusicBrainz", {k: mbd[k] for k in ("title", "artist", "year", "disc", "disc_total")
                                       if mbd.get(k)}))
        if mbd.get("cover"):
            info.cover, info.cover_source = mbd["cover"], "Cover Art Archive"
    cached = cache.load(ids.musicbrainz) if use_cache else {}
    if cached:
        layers.append(("user cache", cached.get("values", {})))
        info.path_override = cached.get("path_override")
        info.cover = cached.get("cover", info.cover)
    for src, vals in layers:
        for k, v in vals.items():
            info.set(k, v, src)

    # --- type guess ---
    if "type" not in info.values:
        typ, why = guess_type(info.values.get("title", ""), cd_titles, mbd, disc_no is not None, library_root)
        info.set("type", typ, "guess: " + ("; ".join(why) or "no audiobook signals"))

    # --- session memory: previous disc of the same title ---
    last = cache.load_last()
    lt, mt = (last.get("title") or "").lower(), info.values.get("title", "").lower()
    if last and (not mt or lt == mt):
        for k in cache.CARRY:
            if info.values.get(k) in (None, "") and last.get(k):
                info.set(k, last[k], "previous disc")
        if not mt and last.get("title"):
            info.set("title", last["title"], "previous disc")
        if "disc" not in info.values and last.get("disc"):
            info.set("disc", int(last["disc"]) + 1, "previous disc + 1")
    info.values.setdefault("disc", 1)
    info.sources.setdefault("disc", "default")

    # --- tracks: MusicBrainz titles, else cleaned CD-Text ---
    cleaned = cdtext.clean_titles(cd_titles)
    for i, t in enumerate(audio):
        if mbd and i < len(mbd["tracks"]) and len(mbd["tracks"]) == len(audio):
            title_i, src = mbd["tracks"][i], "MusicBrainz"
        elif cleaned[i]:
            title_i, src = cleaned[i], "CD-Text"
        else:
            title_i, src = f"Track {t.number}", "default"
        info.tracks.append(TrackInfo(t.number, title_i, src, t.start, t.length, t.text.get("PERFORMER", "")))
    for f in ("narrator", "publisher", "year", "series", "genre", "disc_total", "artist"):
        info.values.setdefault(f, None)
    if info.is_audiobook and not info.values.get("genre"):
        info.set("genre", "Audiobook", "default for audiobooks")
    return info
