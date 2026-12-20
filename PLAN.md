# `discrip`: build plan

A terminal tool for backing up the family's audio CDs and audiobooks, organizing and tagging
them, and **burning replacement CDs** so the kids can listen without phones. Video DVDs come later.

This file is the build spec. Work through the milestones in order. Each one ends in something
runnable and has acceptance criteria.

---

## 1. Goals and use case (read first)

- **The archive is the master copy.** Lossless FLAC, one file per CD track, one folder per
  disc. Nothing in the pipeline may lose audio or track boundaries.
- **CDs stay first-class.** The kids listen on CD players, so every archived disc must be
  re-burnable to an audio CD that plays and sorts like the original: same tracks, same order,
  same gaps, with CD-Text titles shown on players that support it. This is why the archive is
  per-disc and per-track, never merged.
- **Phone copies are optional extras.** Single-file M4B audiobooks and MP3/Opus copies are
  generated *from* the archive into a separate folder, and are off by default.
- **The user stays in control.** Show what was found, propose a path, and let them edit
  anything. Only ask about fields that are actually missing.
- **Be safe.** Never overwrite or delete the user's existing files without confirming.
  `--dry-run` is available everywhere.

## 2. Environment facts (verified 2026-11-20)

- OS: Pop!_OS 24.04 LTS. Python 3 and `uv` are installed (`~/.local/bin/uv`).
- Drive: `/dev/sr0` (symlink `/dev/cdrom`), Panasonic UJ890AS USB DVD-RAM. It **can write
  CD-R/RW and DVD-R**. The user can access it without sudo (device ACL).
- Installed: `ffmpeg`, `ffprobe`, `udisksctl`, `eject`, `blkid`, `gio`.
- **Not installed** (all available in apt). The tool must check for these and print the exact
  `sudo apt install …` line if any are missing:
  - Audio ripping: `cdparanoia flac cd-discid libdiscid0 cdrdao`
  - Burning: `cdrdao` (DAO with CD-Text), plus `wodim` as a fallback
  - Video, later: `lsdvd handbrake-cli libdvd-pkg`
- GNOME auto-mounts audio CDs at `/run/user/$UID/gvfs/cdda:host=sr0`, which can hold the
  drive. Release it with `gio mount -u cdda://sr0` before ripping or burning (ignore errors if
  it isn't mounted).
- CD-Text is readable through gvfs (`gio info <track> | grep org.gnome.audio.title`) or
  through `cdrdao read-toc`. Prefer the `cdrdao` route, because it doesn't depend on GNOME.

## 3. Test fixture: Action Bible, Disc 1

The disc is in the drive. **The first real test is ripping this disc from scratch with
`discrip rip`.** The user is deleting the earlier file-manager copy (untagged
`Track N.wav` files in `~/Music/Audio Books/Action Bible/Disc 1/`). If that folder still
exists when you get there, it is stale; don't rely on it, and don't delete it yourself.

- Audio CD, 28 tracks, 79:24 total, 16-bit/44.1 kHz/stereo.
- CD-Text: album `Action Bible - Disc 1`, artist blank, track titles `000 Intro`,
  `001 In the Beginning`, … `027 Bringing Benjamin` (the number prefix = track − 1).
- Author, narrator, publisher, year, and set size are **unknown**. Ask the user for these;
  don't guess.
- **Reference checksums:** `tests/fixtures/action-bible-disc1.json` was saved from the old copy
  before it was deleted. It holds each track's CD-Text title, sample count, PCM MD5, and
  CRC32. The old copy was unverified, so use it as a cross-check, not ground truth:
  - All tracks match: great.
  - Every track is off: probably a read-offset difference.
  - A few tracks differ: look at the paranoia warnings and the double-read result to decide
    which rip is right.

## 4. Defaults (the user hasn't decided yet, so make these configurable)

| Setting | Default |
|---|---|
| Library root | `~/Music` |
| Audiobook path | `{root}/Audio Books/{author}/{series/}{title}/Disc {disc:02}/` |
| Music path | `{root}/Music/{albumartist}/{year - }{album}/` (multi-disc: `Disc {disc:02}/`) |
| Track filename | `{track:02} - {title}.flac` |
| Archive format | FLAC `-8`, verified (`flac --verify`) |
| Extras | none (`m4b`, `mp3`, and `opus` are opt-in into `{root}/_listening/…`) |
| Verify mode | `double` (read twice and compare CRCs); `accuraterip` once implemented |

When a template field is empty, drop it along with its separator (no `Unknown Artist/` folders
unless the user accepts that). Config lives at `~/.config/discrip/config.toml`, and the
tool writes it with defaults on first run.

## 5. Architecture

A uv project in this directory, run as `uv run discrip …` (also installable with
`uv tool install .`).

```
pyproject.toml          # deps: discid, musicbrainzngs, mutagen, rich, questionary, tomli-w
discrip/
  cli.py                # argparse subcommands, top-level flow
  deps.py               # check external binaries, print apt install line
  drive.py              # find drives, wait for disc, gvfs release, eject, drive status ioctl
  disc.py               # classify disc; read TOC + CD-Text (cdrdao read-toc), disc IDs
  metadata/
    model.py            # DiscInfo / TrackInfo dataclasses (each field remembers its source)
    cdtext.py           # parse cdrdao TOC CD-Text; title cleanup ("000 Intro" → 1 "Intro")
    musicbrainz.py      # lookup by discid; cover art archive
    openlibrary.py      # audiobook author/year/cover by title (milestone 5)
    merge.py            # merge sources by priority; detect audiobook vs music
    cache.py            # ~/.cache/discrip/<discid>.json: remembered answers
  review.py             # interactive review/edit screen (rich + questionary)
  paths.py              # template rendering, filename sanitizing
  rip.py                # cdparanoia per track, CRC, double-read verify, resume
  encode.py             # flac encode + mutagen tagging + cover embed
  archive.py            # write disc.toc, disc.cue, info.json, rip.log; catalog.csv
  burn.py               # FLAC → WAV temp → cdrdao write (DAO + CD-Text)
  importer.py           # import existing WAV folder
  extras.py             # m4b / mp3 builders (milestone 7)
tests/                  # pytest; no drive needed (fixtures = saved TOC text, fake dirs)
```

Run every subprocess through a single helper that logs the command line to `rip.log` and
raises an error that includes stderr when the process fails.

## 6. On-disk output per disc

```
~/Music/Audio Books/<Author>/Action Bible/Disc 01/
  01 - Intro.flac
  02 - In the Beginning.flac
  …
  cover.jpg            # if found or provided
  disc.toc             # cdrdao TOC from the original disc, including CD-Text and pregaps
  disc.cue             # cue sheet referencing the FLAC files (other players/burners)
  info.json            # full merged metadata + source of each field + disc IDs + CRCs
  rip.log              # commands, per-track CRCs, verify results, warnings
```
Library-wide catalog: append one row per disc to `~/Music/.discrip/catalog.csv`, with columns
`date, discid, mb_discid, type, title, disc, disc_total, tracks, length, path, verify`.

**FLAC tags** (Vorbis comments): `TITLE, ALBUM, ARTIST, ALBUMARTIST, COMPOSER` (narrator, for
audiobooks), `TRACKNUMBER, TRACKTOTAL, DISCNUMBER, DISCTOTAL, DATE, GENRE` (`Audiobook` for
audiobooks), `MUSICBRAINZ_*` (when known), `CDTOC`/`DISCID`, and
`COMMENT=Ripped by discrip <date>; verify=<result>`, plus an embedded front-cover picture.
Set each file's mtime to the rip time.

## 7. Commands

```
discrip scan                 # read-only: what's in the drive + all metadata found
discrip rip [--dry-run]      # detect → identify → review → rip → encode → tag → archive → eject
discrip import DIR [--match-drive]  # adopt rips made by other tools into the library
discrip burn DIR [--copies N] [--simulate]   # burn an archived disc back to an audio CD
discrip batch                # rip loop: after each disc, eject and prompt for the next
discrip verify [PATH]        # flac -t over the library; report bad files
discrip extras DIR --m4b|--mp3   # optional phone copies (milestone 7)
```

---

## 8. Milestones

### M1. Skeleton, dependency checks, and `scan`
- `pyproject.toml`, the CLI skeleton, `deps.py`, `drive.py`, and `disc.py`.
- `scan`: list drives, report the disc status (no disc / tray open / loaded), and classify the
  disc. Classifications: audio CD; enhanced CD (audio + data session); video DVD (`VIDEO_TS`
  present); data disc with audio files; other data disc.
- For audio CDs: run `cdrdao read-toc --fast-toc --device /dev/sr0 <tmp>.toc` and parse the
  track count, lengths, pregaps, and CD-Text. Compute the MusicBrainz disc ID and freedb ID
  with `discid`. Print a table.
- **Accept when:** with Disc 1 inserted, `uv run discrip scan` shows 28 tracks, 79:24, album
  "Action Bible - Disc 1", and all 28 CD-Text titles. With no disc, it says so cleanly. With
  the tools missing, it prints the apt line. Unit tests cover TOC/CD-Text parsing from a saved
  fixture file.

### M2. Metadata merge and the review screen
- MusicBrainz lookup by disc ID (set a user-agent of `discrip/0.1` with no personal contact details,
  respect the 1 request/second limit, and handle "no match"). Get cover art from the Cover Art
  Archive.
- Clean up titles: strip numeric prefixes like `000 `, `01.`, `1 -` from track titles. Split
  `"<Title> - Disc N"` / `"(Disc N)"` / `"CD N"` in the album into a title plus a disc number.
- Merge sources by priority: user cache > MusicBrainz > CD-Text > parsed guesses. Keep the
  source of each field.
- Guess audiobook vs music from these signals: MusicBrainz release type or secondary type
  (Audiobook / Spoken Word / Audio drama), "Disc N" in the title, title keywords (Chapter,
  Unabridged, Read by), numbered titles that start at 000/001, and an existing folder under
  `Audio Books/` with the same title. Show the guess; the user can toggle it.
- Review screen: show the type, all fields with their source, missing fields highlighted, the
  output path rendered live, and the track list. Actions: rip / edit field / edit tracks /
  change path (free text, which overrides the template) / set cover (URL or file) / quit.
- **Session memory:** if the previous disc was title X, disc N, pre-fill this one as title X,
  disc N+1 when its title matches or is missing. Save confirmed answers to the cache under
  the disc ID.
- **Accept when:** with Disc 1, the screen proposes Audiobook, title "Action Bible", disc 1,
  tracks "Intro" … "Bringing Benjamin", and asks for the author/narrator/year/disc count, all
  of which can be skipped. The path updates as fields are edited.

### M3. `rip`: first real test on Disc 1
- Release gvfs, then rip each track with `cdparanoia -B` (or `cdparanoia N file.wav` per track)
  into a temp dir inside the library root's filesystem (a large temp dir, not tmpfs).
- **Verify:** `double` mode reads each track a second time and compares CRC32s; if they
  differ, re-read up to 3 times and report which version is the majority.
  - Log any track with paranoia warnings (parse the stderr progress symbols) as
    "suspect, possible scratch".
  - If a track keeps failing, offer three options: skip and mark it, keep the best read, or
    abort.
  - Store per-track CRCs in `info.json`.
- Encode with `flac -8 --verify`, tag, and move the files into place atomically (write in a
  temp dir in the same filesystem, then rename). Write the archive files, append to the
  catalog, eject, and send `notify-send`.
- Resume: when rerun on the same disc, skip tracks whose verified WAV or FLAC already exists
  in the temp/work dir.
- **Accept when:** `discrip rip` on Disc 1 produces the audiobook layout with tagged FLACs,
  `info.json`, `disc.toc`, `disc.cue`, `rip.log`, and a catalog row. Every track passes double-read
  verification, and the PCM MD5s are compared against `tests/fixtures/action-bible-disc1.json`,
  with any differences explained (see section 3). Pulling the USB cable mid-rip gives a clean
  error, and the rip resumes on rerun.

### M4. `batch`, `verify`, and `import`
- `batch`: repeat until the user quits. After each disc, show "Insert next disc (Action Bible,
  Disc 2?)" and poll for the tray.
- `verify`: run `flac -t` over every FLAC under the path and summarize OK/bad results.
- `import DIR`: adopt rips made by other tools (a folder of WAV/FLAC).
  - With `--match-drive`, check that the disc in the drive has the same track count and lengths
    (±1 frame), then use its TOC, CD-Text, and disc IDs. Without it, metadata comes from the
    folder name and prompts.
  - Then run the same review, encode, tag, and archive steps as `rip`.
  - Keep the originals unless the new files pass `flac -t` and their PCM MD5s match. Even then,
    only offer to delete the originals (default: no).
- **Accept when:** `batch` handles two disc swaps, `verify` flags a deliberately corrupted
  copy of a FLAC, and `import` of a scratch folder made from the M3 output (FLACs decoded back
  to WAVs) reproduces the same PCM MD5s.

### M5. `burn`: replacement CDs for the kids
- Input: an archived disc folder. Decode the FLACs to 16/44.1 WAV in a temp dir.
- Build a cdrdao TOC: `CD_DA`, one `TRACK AUDIO` per file, and **CD-Text** (album title,
  performer = author/artist, per-track titles in ASCII; transliterate non-ASCII characters).
  Don't add extra pregaps: cdparanoia appends each gap to the end of the previous track, so
  zero-gap DAO playback matches the original. Keep the 2-second lead-in that track 1 requires.
- Check before burning: the total length fits on the blank (`cdrdao disk-info`, which reports
  74 or 80 min), and the blank is empty, or is CD-RW with an offer to blank it.
  - If the disc is too long, refuse and suggest splitting it (milestone 6).
  - Add `--simulate` for a test write, and `--copies N` with an eject-and-prompt between copies.
  - Command: `cdrdao write --device /dev/sr0 --driver generic-mmc:0x10 -n --eject disc.toc`.
    Pick the driver/speed options by testing; a moderate speed (e.g. `--speed 16`) gives
    better results in old players.
- After burning, optionally read back the TOC to confirm the track count.
- **Accept when:** `discrip burn <Disc 01 folder> --simulate` succeeds. A real burn plays in a
  regular CD player with 28 tracks, and a CD-Text-capable player or `cdrdao read-toc` shows
  the titles.

### M6. Kid-friendly burn options (once M5 works)
- `burn --playlist FILE|DIR…`: a custom compilation CD (favorite stories or songs from several
  discs), packed to fit under 79:50, with a CD-Text title the user picks.
- Splitting an over-long set across discs, and printing a simple track-list label or insert
  (a text or HTML page, sized for a jewel case) so kids can find stories.
- Normalize volume across a compilation (ReplayGain analysis → ffmpeg `volume` filter), so
  tracks from different discs are equally loud. This is off by default for exact copies.

### M7. Optional extras: phone copies and video
- `extras --m4b`: join one disc or a whole set into one AAC `.m4b` with a chapter per track
  (ffmpeg concat plus an FFMETADATA chapters file) and the cover. `--mp3`: per-track V2 MP3s
  with tags. Output goes under `{root}/_listening/`, never inside the archive.
- Openlibrary lookup for audiobook author, year, and cover.
- AccurateRip verify mode: read the drive offset for the UJ890AS from the AccurateRip drive
  list, compute ARv1 and ARv2 CRCs, and fetch the `dBAR` file by disc ID.
- Video DVD: `lsdvd` title listing, with a choice between an ISO backup (`ddrescue`) and a
  `HandBrakeCLI` transcode to MKV. Output goes to `~/Videos/{Title} ({Year})/`.
- Data/MP3 discs: copy the files, then run them through the same tag and review flow.

---

## 9. Engineering notes

- Use Python 3.12. Use `subprocess.run([...], check=True)` with argument lists, never
  `shell=True` (titles contain quotes and apostrophes, like "Leavin' Labin").
- Filename sanitizing: replace `/ \ : * ? " < > |` and control characters, map curly quotes to
  straight ones, trim trailing dots and spaces, cap each name at about 120 bytes, and keep
  apostrophes.
- Every prompt needs a non-interactive path (`--yes`, values from flags or the cache) so the
  flow can be tested.
- Only the unit tests run in CI. Integration steps that need the drive are documented in
  `README.md` as manual checks, using the Disc 1 fixture.
- Keep the code small and readable. No GUI.

## 10. Open questions (ask the user when you reach them; don't block earlier milestones)

1. Library location: `~/Music` on the SSD, or an external or NAS drive? A second backup copy
   should exist somewhere.
2. Action Bible: the author/publisher/narrator, the year, and how many discs are in the set?
3. CD-R blanks on hand: 80-min CD-R, and are there CD-RWs for testing?
4. Are phone copies (M4B/MP3) wanted at all, and for which players?
