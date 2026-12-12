# discrip

Back up audio CDs and audiobooks to verified, tagged, re-burnable FLAC (one folder per disc,
one file per track). See `PLAN.md` for the full design; milestones M1–M3 are implemented
(`scan`, metadata + review screen, `rip`).

```
sudo apt install cdparanoia flac cd-discid libdiscid0 cdrdao wodim libnotify-bin
uv run discrip scan                  # what's in the drive + proposed metadata
uv run discrip rip --dry-run         # review screen + planned output, writes nothing
uv run discrip rip                   # interactive review, then rip/verify/encode/tag/archive
uv run discrip rip --yes --author "Name" --disc-total 8   # non-interactive
uv run pytest                        # unit tests, no drive needed
```

Config: `~/.config/discrip/config.toml` (created on first run). Library root defaults to `~/Music`.
Unreadable tracks: reads that time out or never agree keep the best read and are marked suspect (or skipped
when nothing could be read) so a batch never hangs; use `--on-fail ask|skip|abort` to change that, and
`--read-timeout`/`--stall-timeout` to tune the limits. Re-running `rip` retries skipped tracks.
Existing folder: if the output folder already has a rip, `rip` shows what `info.json` says (skipped / best-guess tracks)
and asks: re-read only the failed/missing tracks (needs the same disc; improved tracks replace the old ones and
`info.json`/`disc.cue` are updated), re-rip the whole disc (old copy is moved to `<root>/.discrip-work/replaced/`, not
deleted), save to a different folder, or cancel. Non-interactive: `--on-exists all|failed|cancel`.
Resume: re-running `rip` on the same disc reuses verified tracks from `<root>/.discrip-work/<discid>/`.

## Manual checks (need a drive)

Using Action Bible Disc 1 (`tests/fixtures/action-bible-disc1.{toc,json}`):

1. `uv run discrip scan` shows 28 tracks, 79:24, album "Action Bible - Disc 1", all CD-Text titles.
2. `uv run discrip rip --yes --disc-total 8` produces `Audio Books/Action Bible/Disc 01/` with FLACs,
   `info.json`, `disc.toc`, `disc.cue`, `rip.log`, and a row in `<root>/.discrip/catalog.csv`.
3. Compare `info.json` `pcm_md5` per track with `tests/fixtures/action-bible-disc1.json`.
4. Pull the USB cable mid-rip: a clean error is printed and the rerun resumes.

## DVD-Video discs from video files (`discrip dvd`)

Any folder of video files in, standard DVD-Video discs out. See `PLAN-dvd.md`.

```
sudo apt install dvdauthor dvd+rw-tools genisoimage ffmpeg
discrip dvd plan FOLDER -o manifest.json     # probe, crop baked-in bars, pack onto discs
discrip dvd build manifest.json --disc 1     # encode, author, build disc-01.iso
mpv dvd:// --dvd-device=disc-01.iso          # preview before burning
discrip dvd burn disc-01.iso                 # growisofs, then a byte-for-byte read-back check
```

## Music library + SD card (`beets/`, `bin/card-sync`)

Separate from discrip: a tidy music library for the phone (Symphonium), managed with beets.

```
uv tool install beets --with requests --with pylast --with mediafile   # once
ln -sfn "$PWD/beets/config.yaml" ~/.config/beets/config.yaml           # once
beet import ~/Downloads/some-album      # tag, fetch art, copy into ~/Music/Library
beet splupdate                          # regenerate playlists (defined in beets/config.yaml)
bin/card-sync /media/$USER/CARD --all -n   # dry run; drop -n to copy to <card>/Music/
bin/card-sync /media/$USER/CARD kids --prune   # one playlist; remove card tracks no longer wanted
```

Playlists are `.m3u` files in the library root with relative paths; they land in `<card>/Music/`
next to the tracks so they resolve on the phone. `~/Music/Audio Books` (discrip) is untouched.

## Spotify playlists -> m3u (`playlist-match/`)

```
python3 playlist-match/match.py ~/Downloads/playlist\ exports --write   # Exportify CSVs -> <lib>/_playlists/*.m3u
python3 playlist-match/issues.py report.json                           # one GitHub issue per playlist for missing tracks
```

Only tracks already in the library are written. Each playlist gets a normal `.m3u` and a `(phone).m3u`
whose paths use `.opus` where `rune-sync` converts; copy `_playlists/` to the card by hand.

## Rune tag writes (`bin/rune tags`)

Write tag fixes (title, artist, album, albumartist, track, disc, year, genre; genre/artist take several values) into the music
files with mutagen. Tags only, audio untouched. Dry run unless `--apply`; every change is journalled in
`rune-sync/data/tag-journal.jsonl`; `--undo` reverts the last batch. See `rune-sync/PLAN.md` ("Tag writes").

```
bin/rune tags "Artist/Album/01 Song.flac" --genre Rock --genre Pop          # shows the diff
bin/rune tags "Artist/Album/01 Song.flac" --genre Rock --genre Pop --apply
bin/rune tags --undo --apply
```

## Rune missing-metadata report (`bin/rune check metadata`)

Read-only worklist of tracks whose file tags lack title, artist, album, album artist, track number, year, genre or cover,
grouped by field and album folder. `--field genre`, `--tracks`, `--all`, `--json`, `--artists-no-genre`. The desktop page has
the same list under **missing tags**. Details: `rune-sync/PLAN.md` ("Missing-metadata report").
