#!/usr/bin/env python3
"""Test pack for the M6 MP3 player: short tone clips laid out to answer what the player supports.

    python3 rune-sync/m6testpack.py /media/wr/M6 [--dry-run]

Everything goes into folders/files named T1..T5 (and *.m3u starting "T5"), so it is easy to see and to delete.
The player's own files (*.LIB, the three original test songs) are never touched. Needs ffmpeg and mutagen.
Each clip is a 10 s sine tone, a different pitch per file, so you can tell which file is playing; the title tag
says what the test is. Questions it answers are printed at the end (and live in QUESTIONS below).
"""
import argparse, shutil, subprocess, sys, tempfile
from pathlib import Path

from mutagen.id3 import ID3, TIT2, TPE1, TALB, TRCK, TCON, APIC, USLT, Encoding, ID3NoHeaderError
from mutagen.mp3 import MP3

QUESTIONS = """\
T1 codecs   Which of these play? (mp3 cbr, mp3 vbr, flac, opus, aac/m4a, ogg, wav) Do they show in All songs / Albums?
T2 tags     Do accents and CJK display? Which ID3 version/encoding works? Does the cover show? Does a long name work?
T3 lyrics   Which lyrics source scrolls: .lrc beside the file, lyrics embedded in the tags, or both?
T4 folders  Is the 7th top-level item a Folders view? Do nested folders show? Do T1-T4 also appear by Artist/Album?
T5 lists    Which "T5 ..." playlists appear under Playlists, and do they play? (root vs Playlists/, relative vs absolute, CRLF/UTF-8)
T0 refresh  After unplugging, did the new files show at once, or only after a 'refresh library' menu action / reboot?"""

ARTIST, SR = "Rune Test", 44100


def ff(*args):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True)
    if r.returncode:
        sys.exit("ffmpeg failed: " + r.stderr.strip()[-300:])


def tone(path, n, codec_args):
    """10 s sine at 300 + 60*n Hz, encoded with codec_args."""
    ff("-f", "lavfi", "-i", f"sine=frequency={300 + 60 * n}:duration=10:sample_rate={SR}", "-ac", "2", *codec_args, str(path))


def cover(path):
    ff("-f", "lavfi", "-i", "color=c=0x6a3fb5:s=240x240", "-vf", "drawbox=x=60:y=60:w=120:h=120:color=0xf2c14e:t=fill",
       "-frames:v", "1", str(path))


def id3(path, title, album, track, version=3, enc=Encoding.LATIN1, art=None, lyrics=None, artist=ARTIST, genre="Test"):
    try:
        t = ID3(str(path))
    except ID3NoHeaderError:
        t = ID3()
    t.delete()
    t.add(TIT2(encoding=enc, text=title)); t.add(TPE1(encoding=enc, text=artist)); t.add(TALB(encoding=enc, text=album))
    t.add(TRCK(encoding=enc, text=str(track))); t.add(TCON(encoding=enc, text=genre))
    if art:
        t.add(APIC(encoding=enc, mime="image/jpeg", type=3, desc="", data=Path(art).read_bytes()))
    if lyrics:
        t.add(USLT(encoding=enc, lang="eng", desc="", text=lyrics))
    t.save(str(path), v2_version=version)


LRC = "[00:00.00]T3 lyrics line one\n[00:03.00]line two (3 s)\n[00:06.00]line three (6 s)\n[00:09.00]line four (9 s)\n"
MP3_CBR = ["-c:a", "libmp3lame", "-b:a", "192k", "-id3v2_version", "3"]
MP3_VBR = ["-c:a", "libmp3lame", "-q:a", "2"]


def build(out):
    """Write the pack under `out`; returns the file list (relative paths)."""
    jpg = out / "_cover.jpg"
    cover(jpg)
    n = 0

    def nxt():
        nonlocal n
        n += 1
        return n

    # T1 codecs (all tagged, same album)
    d = out / "T1 codecs"; d.mkdir()
    codecs = [("1 mp3 cbr192", "mp3", MP3_CBR), ("2 mp3 vbr", "mp3", MP3_VBR), ("3 flac", "flac", ["-c:a", "flac"]),
              ("4 opus", "opus", ["-c:a", "libopus", "-b:a", "96k"]), ("5 aac m4a", "m4a", ["-c:a", "aac", "-b:a", "128k"]),
              ("6 ogg vorbis", "ogg", ["-c:a", "libvorbis", "-q:a", "4"]), ("7 wav", "wav", ["-c:a", "pcm_s16le"])]
    for label, ext, args in codecs:
        f = d / f"T1 {label}.{ext}"
        tone(f, nxt(), [*args, "-metadata", f"title=T1 {label}", "-metadata", f"artist={ARTIST}", "-metadata", "album=T1 Codecs",
                        "-metadata", f"track={label[0]}", "-metadata", "genre=Test"])

    # T2 tags
    d = out / "T2 tags"; d.mkdir()
    cases = [("1 v23 latin1 accents", 3, Encoding.LATIN1, "Café Ñandú Ça va", jpg, None),
             ("2 v24 utf8 accents", 4, Encoding.UTF8, "Café Ñandú Ça va", jpg, None),
             ("3 v23 utf16 cjk", 3, Encoding.UTF16, "你好 世界 こんにちは", jpg, None),
             ("4 v23 latin1 no cover", 3, Encoding.LATIN1, "T2 plain ascii", None, None),
             ("5 v23 big cover", 3, Encoding.LATIN1, "T2 cover 800px", "BIG", None)]
    for label, ver, enc, title, art, _ in cases:
        f = d / f"T2 {label}.mp3"
        tone(f, nxt(), MP3_CBR)
        if art == "BIG":
            big = out / "_big.jpg"
            ff("-f", "lavfi", "-i", "color=c=0x2a9d8f:s=800x800", "-frames:v", "1", str(big))
            art = big
        id3(f, title, "T2 Tags", label[0], ver, enc, art)
    long = d / ("T2 6 long name " + "x" * 120 + ".mp3")
    tone(long, nxt(), MP3_CBR); id3(long, "T2 long filename (140+ chars)", "T2 Tags", 6)

    # T3 lyrics
    d = out / "T3 lyrics"; d.mkdir()
    a = d / "T3 1 lrc beside.mp3"; tone(a, nxt(), MP3_CBR); id3(a, "T3 lrc beside file", "T3 Lyrics", 1)
    (d / "T3 1 lrc beside.lrc").write_text(LRC, encoding="utf-8")
    b = d / "T3 2 embedded only.mp3"; tone(b, nxt(), MP3_CBR); id3(b, "T3 lyrics embedded USLT", "T3 Lyrics", 2, lyrics=LRC)
    c = d / "T3 3 both.mp3"; tone(c, nxt(), MP3_CBR); id3(c, "T3 lrc and embedded", "T3 Lyrics", 3, lyrics=LRC)
    (d / "T3 3 both.lrc").write_text(LRC, encoding="utf-8")
    e = d / "T3 4 lrc gbk.mp3"; tone(e, nxt(), MP3_CBR); id3(e, "T3 lrc in GBK (like the Bilibili ones)", "T3 Lyrics", 4)
    (d / "T3 4 lrc gbk.lrc").write_bytes(("[00:00.00]你好\n[00:03.00]世界\n[00:06.00]ok").encode("gbk"))

    # T4 folders: nested, different artist/album tags than the folder names say
    d = out / "T4 folders" / "Folder Artist" / "Folder Album"; d.mkdir(parents=True)
    for i in (1, 2):
        f = d / f"0{i} T4 nested.mp3"; tone(f, nxt(), MP3_CBR)
        id3(f, f"T4 nested {i}", "T4 Tag Album", i, artist="T4 Tag Artist")
    f = out / "T4 root file.mp3"; tone(f, nxt(), MP3_CBR); id3(f, "T4 file in root", "T4 Root", 1)

    # T5 playlists: variants of location, path style, encoding, line ends
    p1, p2 = "T1 codecs/T1 1 mp3 cbr192.mp3", "T2 tags/T2 4 v23 latin1 no cover.mp3"
    pl = out
    (pl / "T5 a root relative.m3u").write_text(f"{p1}\n{p2}\n")
    (pl / "T5 b root absolute.m3u").write_text(f"/{p1}\n/{p2}\n")
    (pl / "T5 c root crlf extm3u.m3u").write_bytes(f"#EXTM3U\r\n#EXTINF:10,T1 mp3\r\n{p1}\r\n#EXTINF:10,T2 plain\r\n{p2}\r\n".encode())
    (pl / "T5 d root utf8.m3u8").write_text(f"#EXTM3U\n{p1}\n{p2}\n", encoding="utf-8")
    (pl / "T5 e root backslash.m3u").write_bytes(f"{p1}\r\n{p2}\r\n".replace("/", "\\").encode())
    (pl / "Playlists").mkdir()
    (pl / "Playlists" / "T5 f sub dotdot.m3u").write_text(f"../{p1}\n../{p2}\n")
    (pl / "Playlists" / "T5 g sub absolute.m3u").write_text(f"/{p1}\n/{p2}\n")
    for p in (jpg, out / "_big.jpg"):
        p.unlink(missing_ok=True)
    return sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())


def build_round2(out):
    """Round 2: playlists only. In round 1 all 7 listed but only 'e' (root, backslashes, CRLF, no #EXTM3U) opened.
    These split backslash vs CRLF vs absolute vs BOM vs folder. They point at the T1/T2 files already on the player."""
    p1, p2 = "T1 codecs/T1 1 mp3 cbr192.mp3", "T2 tags/T2 4 v23 latin1 no cover.mp3"

    def lst(path, lines, nl="\n", bs=False, head="", bom=False):
        body = head + nl.join(lines) + nl
        if bs:
            body = body.replace("/", "\\")
        f = out / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes((b"\xef\xbb\xbf" if bom else b"") + body.encode("utf-8"))
    lst("T6 a root bs lf.m3u", [p1, p2], "\n", True)
    lst("T6 b root fs crlf.m3u", [p1, p2], "\r\n")
    lst("T6 c root bs absolute crlf.m3u", ["/" + p1, "/" + p2], "\r\n", True)
    lst("T6 d root bs crlf extm3u.m3u", [p1, p2], "\r\n", True, head="#EXTM3U\r\n")
    lst("T6 e root bs crlf bom.m3u", [p1, p2], "\r\n", True, bom=True)
    lst("Playlists/T6 f sub bs dotdot crlf.m3u", ["../" + p1, "../" + p2], "\r\n", True)
    lst("Playlists/T6 g sub bs absolute crlf.m3u", ["/" + p1, "/" + p2], "\r\n", True)
    return sorted(str(q.relative_to(out)) for q in out.rglob("*") if q.is_file())


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("dest", help="mount point of the M6 (e.g. /media/wr/M6)")
    ap.add_argument("--dry-run", action="store_true", help="build the pack and list it; copy nothing")
    ap.add_argument("--round", type=int, default=1, choices=(1, 2), help="2 = playlist-only follow-up (T6)")
    ap.add_argument("--keep", metavar="DIR", help="also leave the generated pack in DIR")
    a = ap.parse_args()
    dest = Path(a.dest)
    for tool in ("ffmpeg",):
        if not shutil.which(tool):
            sys.exit(f"{tool} is not installed")
    if not a.dry_run and not (dest / "MUSIC.LIB").exists():
        sys.exit(f"{dest} does not look like the M6 (no MUSIC.LIB); refusing to write there")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "pack"; out.mkdir()
        files = build(out) if a.round == 1 else build_round2(out)
        size = sum((out / f).stat().st_size for f in files)
        print(f"{len(files)} files, {size / 1e6:.1f} MB")
        for f in files:
            print("  ", f)
        if a.keep:
            shutil.copytree(out, a.keep, dirs_exist_ok=True)
        if a.dry_run:
            print("dry run: nothing copied")
        else:
            for f in files:
                t = dest / f
                if t.exists():
                    sys.exit(f"{t} already exists; remove the T* files first")
            for f in files:
                (dest / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(out / f, dest / f)
            subprocess.run(["sync"])
            print(f"copied to {dest} and flushed; eject it from the file manager before unplugging")
    print("\n" + QUESTIONS)


if __name__ == "__main__":
    main()
