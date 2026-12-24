# Rune desktop (rune-sync, formerly phone-sync) → local phone-media manager (Zune-style)

Single local tool, run on demand (no always-on server). Python stdlib server + one web page,
mpv as the playback engine. Replaces Strawberry for day-to-day use once it feels good.

## Decisions so far
- Output: Opus 128 kbps on the phone SD card (`/media/wr/MUSIC`, exFAT); small MP3/AAC copied as-is.
- Source library: `/media/wr/Green Media/server/data/media/music` (read-only for playback/sync; the only writer is `tagwrite.py` / `rune tags`, tags only, dry run + journal, #64).
- Playback: server spawns `mpv` (installed, 0.37) with `--input-ipc-server`; page is a remote
  control (play/pause/seek/queue/now-playing). Gapless, ALAC plays natively, media keys work.
- UI: Zune-desktop-inspired look. Copy the *style*, not Microsoft's assets or logo.
- Out of scope: marketplace, social, videos, podcasts, pictures (maybe later), EQ/ReplayGain/
  smart playlists/Last.fm/tag editing (add only if it feels necessary).
- Kids' CD burning stays in discrip; playlists here may feed it later.

## Design requirement: themeable background (not v1, but build for it)
- Background is a swappable asset, not hard-coded: `themes/<name>/theme.json` + `background.svg|png`
  (+ accent colour, text colour). Page reads CSS variables (`--accent`, `--bg-image`, `--fg`).
- Theme picker in settings; `themes/` is a plain folder so new seasonal swirls = drop in a folder.
- v1 ships one default theme (own swirl art in pink/orange) built the same way.

## Playlists: one master, phone copy generated
- **Master** = `<music>/_playlists/<Name>.m3u` (48 today). Paths are relative to that folder,
  e.g. `../Artist/Album/01 Song.flac`, in the *source* formats. This is the only copy anyone
  edits. (The old hand-made `(phone).m3u` variants were deleted 2026-12-11.)
- **Add to device** (button on a playlist, per-playlist phone icon like per-track):
  1. make sure every track in it is on the card (convert/copy any missing ones, reusing the
     normal sync engine; this also pulls in anything the user hadn't ticked yet),
  2. write `MUSIC/Playlists/<Name>.m3u` with each path rewritten to what is actually on the
     card (`.flac`/`.m4a` → `.opus`, or the copied extension; FLAC/ALAC duplicate pairs resolve
     to the one that was converted). Same relative shape `../Artist/Album/File`, so it works
     wherever the card is mounted.
- **Device state** shown in the UI: not on device / on device / out of date (master changed
  since the card copy was generated; compare a hash of the rewritten text) / has missing tracks.
  Remove-from-device deletes only the card's `.m3u`, never tracks (they may be in other playlists
  or picked individually).
- **Checks on the master:** flag entries whose file no longer exists (renames, `_NSync`-style
  folder fixes) instead of silently dropping them; Cleanup milestone can offer to repair paths.
- Hearts/Favorites (milestone 3) are just one more master playlist in the same folder.
- Open question: confirm the phone's player resolves relative `.m3u` paths from a `Playlists/`
  subfolder (Poweramp, VLC, Musicolet do; some stock players don't). Test with one playlist
  before generating all of them.

## Milestones
1. **Browse + play.** ✅ done. Three-column Artists | Albums | Songs, lowercase light headings
   (bundle Selawik), album art (folder.jpg/cover), transport bar, queue, mpv playback.
   Read real tags via ffprobe (cache alongside the existing index); fall back to folder names.
2. **Card view.** ✅ done (old `/sync` checkbox picker retired). Per-track phone icon = on the card; click to add/remove. Show free space,
   what changed since last sync, remove-from-card. Keeps the existing convert/copy engine.
3. **Hearts + playlists.** ✅ built; phone-side relative-path check still open (see above). Heart column → Favorites; named playlists; export `.m3u` to the card.
4. **Cleanup.** Flag missing tags/art, merge FLAC+ALAC duplicates, odd folder names (`_NSync`).
5. **Later:** more themes, pictures tab, audiobooks.

## Current state
Milestones 1-3 are built and committed. Run `python3 rune-sync/runesync.py` -> http://127.0.0.1:8765.
- `runesync.py`: server, ffprobe index (tags cached in `~/.cache/rune-sync/index.json`), convert/copy
  engine, card scan, want/apply/remove API. `library.py`: library grouping, album art (folder image, else
  embedded art extracted + cached), mpv over IPC. `playlists.py`: masters, Favorites, phone copy.
  `library.html`: the page. `themes/default/`: swappable background.
- Card view: phone icon per artist/album/song; card bar shows free space and pending add/remove.
  (#88) The global wanted set is retired: pick artists/albums/songs (ctrl/shift-click), send to the active device from the
  tray or the pane; "on device" is read from the device itself. Device pane = summary, contents, send results, remove.
  Changed tags/cover are detected by a fingerprint kept in `~/.cache/rune-sync/sent.json`. Old selection.json moves to
  `~/.cache/rune-sync/selection.legacy.json` and is offered once as "send them" / "discard".
- Playlists: masters in `<music>/_playlists`; deleting moves to `_playlists/_deleted/`. Phone copy at
  `<card>/Playlists/<Name>.m3u`; state none / current / out of date / tracks missing.
- Not done / known gaps: Selawik font not bundled (drop `Selawik*.ttf` into `rune-sync/fonts/`);
  ~91 albums have no art anywhere; playlists can't be renamed or reordered; phone player not yet
  confirmed to resolve `Playlists/` relative paths; audio output and media keys untested.

## Update 2026-12-12: Rune rename, phone hearts, file-transfer sync
- Renamed phone-sync -> rune-sync (`runesync.py`, launcher `bin/rune`; `bin/music` forwards). Cache is `~/.cache/rune-sync/`.
- Hearts, two-way: each sync (after the copy step) three-way merges the Favorites master with
  `<card>/Playlists/Phone Hearts.m3u`, using the last merged set as the base (`~/.cache/rune-sync/phone-hearts-seen.json`):
  added on either side = added, removed on either side = removed. The merged set is written to both. Only tracks that are on
  the card go in the phone file; the rest stay in Favorites. `--sync-hearts` does only this. The phone app adopts the card
  file when its content differs from what the app last wrote. Card bar: "♥ n hearts to sync".
- File-transfer (MTP) sync: with the card out of the reader and the phone on File transfer and opened once in
  the file manager, the card is found at `/run/user/<uid>/gvfs/mtp:*/MUSIC` (default destination only).
  In that mode files are encoded into `~/.cache/rune-sync/stage/`, copied one at a time (no `.part` rename),
  size-checked, and journalled in `mtp-pending.json` so a cut-short copy is deleted next run.
  Free space comes from `gio info`. Tested on the real phone 2026-12-12: library.json overwrite, small file copy and free space work. A full card scan takes ~80 s over MTP, so MTP mode keeps an inventory (library.json on the card + our own writes) and a cover cache; "rescan" forces a real scan.

## Update 2026-12-12 (2): cleanup rules, aurora theme
- `cleanup.py` + `data/cleanup.json` (tracked): artist spellings that differ only in case/punctuation/"The"/"Last, First"
  merge automatically (most common spelling wins); `artist_aliases` overrides anything else. Applied in the desktop
  library view and in the `library.json` written to the card, so the phone gets cleanups on its next sync.
  `--cleanup-report` lists the merges. Source files are never edited. New rule kinds = new keys in the same file.
- Aurora palette (green / teal / violet over midnight) is the default desktop theme (`themes/aurora`); the pink
  theme stays in `themes/default` for a future picker. Phone uses the same palette.

## Update 2026-12-12: play log (#63, capture + sync only)
- The phone appends listens to `<card>/Rune/plays.jsonl` (format in `phone-app/README.md`). The desktop never writes or deletes it.
- Each sync (card or MTP) copies new events into `rune-sync/data/plays.jsonl` (`plays.py`, append-only, deduped by dev + ts + path). The store is
  gitignored: it is personal, grows on every sync, and the card log is a second copy. It is the history that survives card/phone swaps, so back it up.
- Events are stored as the phone wrote them. Re-linking is done when reading: a `path` that is no longer in `library.json` is matched by `key`
  (only when exactly one library track has it), so retagging/moving files doesn't orphan history. Library comes from the card's `library.json`,
  else `~/.cache/rune-sync/library-last.json` (copy of the last one written).
- `bin/rune plays` (pulls first if the card is mounted; `--no-pull` to skip) prints plays, skips, listened hours and the top 10 songs.
  `runesync.py --sync-plays` does only the pull. Stats page, smart playlists and the yearly wrap are still to do.

## Tag writes into the files (#64) — `tagwrite.py`, `bin/rune tags`
Hybrid: plain tag fixes (title, artist, album, albumartist, track, disc, year, genre) are written into the files;
non-tag rules (album_order, album_art, display aliases) stay in `data/cleanup.json`. Tags only, via mutagen.
- One write path, `tagwrite.write_tags()`: **dry run by default**, `--apply` to write; every field change is appended to
  `data/tag-journal.jsonl` (tracked: file, field, old, new, ts, batch) *before* the file is saved; a file whose size/mtime
  or old value differs from what was read is **refused**; `--undo [BATCH]` (default: last) puts a batch back through the
  same path (so the undo is journalled too, and is refused if the file was edited since). `--verify-audio` hashes the audio
  stream (ffmpeg `-c copy` md5) before and after each write.
- Genre/artist/albumartist take several values: `--genre Rock --genre Pop` writes two GENRE comments (FLAC/Opus), a multi-value
  TCON (MP3, ID3v2.4) or two ©gen atoms (M4A/ALAC). ffprobe (what the index uses) reports them joined with `;`.
- Formats: FLAC, Ogg Opus/Vorbis, MP3, M4A/ALAC/AAC. WAV has no tags: keep using the `album_order` overlay.
- Usage: `rune tags "Artist/Album/01 Song.flac" --genre Rock --genre Pop` (dry run), add `--apply`; bulk:
  `--from-json changes.json` with `[{"file": "A/B/01 x.flac", "genre": ["Rock","Pop"]}]`; `--list-batches`; `--undo --apply`.

Findings behind the design (checked against the real setup, 2026-12-12):
- **Masters** are `/media/wr/Green Media/server/data/media/music` (exFAT, 4561 tracks, ~127 GB: 1850 FLAC, 1713 ALAC `.m4a`,
  976 MP3, 21 WAV, 1 AAC; no Opus). `~/Music/Library` (beets' `directory`) is empty and beets' `library.db` has 0 items, so
  beets does not manage the masters today and cannot overwrite our edits. If the masters are ever imported into beets: its
  `write: yes` rewrites tags from *its* database on import and on `beet write` / `beet update`, and `lastgenre`/`scrub`/
  `embedart` act on import (`auto: yes`), so a tag fix written to the file is lost/reverted unless beets learns it first.
  Avoid it by (a) not running `beet import` on the masters, or (b) importing with `-A`/`--noautotag`-style flows then
  `beet update` *after* our writes so the db picks up the file tags, and not enabling `write` for `lastgenre` (set genres via
  `rune tags`, leave `lastgenre.auto: no`). Our refuse-if-changed check also protects the other direction.
- **Sync impact is small.** The index cache (`~/.cache/rune-sync/index.json`) keys on size+mtime, so only edited files are
  re-probed by ffprobe (header read). The card copy is skipped when the destination exists (`convert_one`), so editing a tag does
  not re-copy or re-encode anything: the phone shows new names through `library.json` (written from the index) at the next sync.
  The embedded tags inside Opus files already on the card stay old until that file is removed from the card and synced again.
- **In place vs rewrite** (scratch copy of 19 real tracks, 309 MB): mutagen saves in place. MP3 and ALAC/M4A fit in existing
  padding (M4A +1 KB, MP3 +0); FLAC had no spare padding so the file grew by 11-32 KB and mutagen rewrote the file (the whole
  ~30 MB). The audio hash was identical before/after for every file and `--undo` restored the tags. Whole run took 0.4 s from
  page cache. A bulk write over the real library therefore reads/writes up to the FLAC share of ~127 GB on a spinning exFAT disk.
- Writes are in place (not temp-file + rename), so a crash or unplug *during* one file's save can damage that file. The journal
  is written first, but it is not a backup. Decision (user, 2026-12-12): no library snapshot or mandatory backup, since only tags are written and the audio is verified
  unchanged. `--backup-dir DIR` is optional: it copies each file about to change to `DIR/<batch>/<path>` first.

## Genre editor on the page (#81) and themed genre filter (#79)
- Header genre filter is a custom dropdown (dark popup, counts, keyboard: arrows/Home/End, Enter or Space picks, Esc closes);
  its last entry **edit genres…** opens the vocabulary view (usage per genre, rename, add, artists with no genre -> click to edit).
- Artist and album rows have a hover **genres** link; the songs menu / selection bar has **edit genres**. The editor shows vocabulary
  chips (several allowed): grey = still from file tags / inherited, coloured = pinned. Artist pin, per-album and per-track overrides
  (resolution track > album > artist > file tags); *unpin / remove override* clears one. **preview tag changes** is a read-only dry run
  of what `rune tags --from-json` would write for the touched items (never applies).
- Server: `GET /api/genres?artist=` (vocabulary, usage, stored albums/tracks, artist pin); `POST /api/genres/accept`
  `{artists, albums, tracks}` (`[]` removes; vocabulary-only; album folders / track paths must exist); `POST /api/genres/vocab`
  `{add}` or `{rename:{from,to}}` (rename rewrites map/artists/albums/tracks and merges onto an existing genre);
  `POST /api/genres/preview`. All writes go to `data/genres.json` only, keeping key order and sorted entries so git diffs stay small.
  After a save the page reloads `/api/library` (filter + counts refresh); the phone gets it via `library.json` on the next sync.

## Missing-metadata report (#65) — `metacheck.py`
Read-only worklist of tracks whose *file tags* lack title, artist, album, album artist, track number, year, genre or cover
(cover = no embedded picture, no folder `cover/folder/front/albumart/album` image, no `album_art` rule). Grouped per field, then
per album folder, with counts.
- CLI: `bin/rune check metadata [--field genre] [--tracks] [--all] [--json]`; `--artists-no-genre` lists artists none of whose
  tracks has a genre. Desktop page: header link **missing tags** (counts per field, folders, artists without genre).
- Reusable: `metacheck.artists_without_genre(index)`, `metacheck.tracks_missing(index, field)`, `metacheck.report(index, src)`;
  `GET /api/check/metadata` serves the same data. Fixing is done with `rune tags` (#64) or a cleanup rule; no fix buttons yet.
- The index now also stores `genre` (list) and `pic` (embedded picture). Cache entries without them are re-probed once
  (ffprobe header reads of the whole library) the first time Rune starts after this change.

## Genres (#77) — `genres.py`, `data/genres.json`, `bin/rune genres`
- Short top-level vocabulary (rock, alternative, punk, metal, hip-hop, pop, country, folk, blues, jazz, soul, electronic,
  christian, soundtrack, kids, holiday) in tracked `data/genres.json`: `map` (raw tag, lower case -> genres; compound tags like
  "Rap, Hip-Hop" fall back to piece-wise lookup), `artists` {name: [genres]} (several allowed; spelling variants share an entry),
  `albums` {"Artist/Album folder": [...]}, `tracks` {"path": [...]}. Resolution: track > album > artist > mapped from the file's own tags.
  A track with nothing resolved has `genres: []` — never hidden.
- `library.json` on the card gets an additive `"genres": [...]` per track (omitted when empty); the desktop `/api/library` has it too,
  with a genre filter in the header and, in "missing tags → genre", a worklist with suggested genres and accept buttons.
- `rune genres` survey of raw tags -> genres; `--genres-worklist [FILE]` artists still without an entry (+suggestions, editable JSON);
  `--genres-accept [FILE]` writes them (FILE = edited worklist, else all suggestions); `--genres-accept-sure` only the unambiguous ones;
  `--genres-tag-json FILE` -> changes for `rune tags --from-json FILE` (dry run unless `--apply`) to put resolved genres into the files.

## Cleanup scans (#69, #70, #71) — read-only reports
New modules, same style as `metacheck.py`; none edits, moves or hides a file (the user keeps the full album experience and uses
playlists for unwanted tracks). Each takes the index plus `canon` (FLAC/ALAC twins count once). `scans.py` is the registry.
- CLI: `bin/rune check duplicates|albums|albumartists [--json] [--all] [--tracks]`; `GET /api/check/<kind>`; header link
  **duplicates & albums** on the desktop page (three tabs, counts).
- **#69 `dupecheck.py`**: same normalised title (feat./edition/remaster tags stripped) + same primary artist + durations within
  3 s. Groups list album, year, album size, format, folder; `*` = suggested canonical copy (original album over compilation/Various
  Artists/single, fuller album, lossless, earlier year). No audio fingerprinting (no tool installed; none added).
- **#70 `albumcheck.py`**: *editions* (one album tagged `X` / `X (Deluxe)` / `X [Explicit]` / case variants; `(Disc 1)` / `(2)`
  alone is multi-disc, not an edition), *split* (same album+artist in several folders; `Disc N`/`CD N`/`Vinyl N` sub-folders
  count as their parent), *mixed* (a folder whose tracks belong to several albums, with a target `Artist/Album` per group and
  other folders where the album already lives, e.g. `Colter Wall/Refugia Blues/`).
- **#71 `albumartists.py`**: albums (folder + album tag) whose tracks lack or disagree on album artist while track artists differ;
  suggests the main artist (feature credits) or `Various Artists` (also for `Various`/`VA` spellings). Each entry carries the
  `bin/rune tags <files> --albumartist X` dry-run command that would fix it.
- Fix route for all three: `rune tags` (dry run, journalled) for tag changes, `cleanup.json` rules for display-only merges.
  Shared helpers (normalisers, disc handling) live in `scanutil.py`. Tests: `tests/test_cleanscans.py`.

## Cleanup checks, second batch (#66, #67, #72, #76) — same registry, one shape
`titlecheck.py`, `tracknumbers.py`, `namecheck.py`, `rulecheck.py` join `scans.KINDS` (`rune check titles|tracknumbers|names|rules`, `/api/check/<kind>`, extra
tabs on the page's **library checks** box, renamed from "duplicates & albums"). `rune check all` runs every check: a count line, then each report.
Entries are `{kind, where, what, suggest, fix?}`; nothing edits, renames or moves a file. Fix route as before: `rune tags` (dry run, journalled).
- **#66 titles**: junk (`(Official Video)`, `[Explicit]`, `(Album Version)`, `(Remastered 2011)`, `- 2011 Remaster`), `feat.` forms -> `(feat. X)`,
  a `01 - ` prefix left in the title, stray spaces; albums get the `[Explicit]`-style junk only (editions are #70's). Casing is flagged only for a lone
  ALL-CAPS/lower-case track in an otherwise mixed-case album (a whole album in one style, leetspeak and spaced-out titles are a deliberate look).
- **#67 tracknumbers**: albums whose files have no track tag: numbers read from the file name (`01 - X`, `1. X`, a `00 01 X` zero pad), else file
  order (flagged `order`: check before writing). Each entry has `changes` for `rune tags --from-json`. Albums with an `album_order` rule are skipped.
- **#72 names**: `unsafe` for FAT/exFAT/MTP (`< > : " / \ | ? *`, control chars, trailing space/dot, device names, >255 characters, path >240), `odd` (not NFC,
  double/stray spaces, leading dot, emoji), `mismatch` (artist/album folder vs tags, compared loosely; Various Artists folders and `(year)` suffixes pass).
- **#76 rules**: `cleanup.json` aliases with no matching tag, `album_order`/`album_art` for folders that are gone, titles that match no file, files not in the
  list, missing `data/art` images, albums that now have embedded covers. Tests in `tests/test_cleanscans.py`.

## Cleanup checks, third batch (#68, #73, #74, #75) — covers, loudness, integrity, orphans
Four more kinds in `scans.KINDS` (now 11): `rune check covers|integrity|loudness|orphans`, tabs on the page's **library checks** box. Checks that read
the disk (`NEEDS_CTX`) get `scans.CTX` (`src`); expensive results are cached in `~/.cache/rune-sync/` by the index's size+mtime stamp, so a re-run only touches new
or changed files and a page load never decodes anything.
- **#68 covers** (`covers.py`): per album, the cover from an `album_art` rule / folder image / embedded picture (ffprobe, cached) -> `missing`,
  `lowres` (shorter side < 500 px; 250/300 px iTunes thumbnails are most of them), `nonsquare` (> 5 % off). Fix: `cover.jpg` in the folder or an `album_art` rule.
- **#74 integrity** (`integrity.py`): instant from the index: `empty` (0 bytes), `short` (< 1 s). `rune check integrity --deep [--jobs N]` decodes every file once with
  ffmpeg: `corrupt` (decode errors / wrong first bytes), `truncated` (decodes > 2 s and 2 % shorter than the header's length). Resumable; cached results show without `--deep`.
- **#73 loudness** (`loudness.py`): `rune loudness [--jobs N]` measures integrated LUFS + true peak with ffmpeg's ebur128 (~1 s per track; resumable). Track gain = -18 LUFS
  (ReplayGain 2.0) minus the track; album gain = duration-weighted energy mean of its tracks. `library.json` rows gain `gain`, `album_gain`, `peak` (additive; the drift check
  and "update phone info" carry them to the card). `rune check loudness`: `clipping` (boost would pass 0 dBFS), `outlier` album (> 8 dB), `mismatch` track (> 7 dB off its album).
  **Not done:** the Android app does not read `gain` yet (ExoPlayer volume scaling, album gain when playing an album, track gain otherwise): a follow-up in phone-app/.
- **#75 orphans** (`orphans.py`): `dead` playlist entries (with the same-name file's new home when there is one), `stale-match` entries in `data/manual-matches.json`. Songs in no playlist are not reported (most of a
  library is in none: noise). Tests: `tests/test_checks2.py`. `rune check all` includes all of them (integrity quick, never deep).

## Buying list: Spotify playlist songs missing from the library — `wanted.py`, `rune check wanted`
Songs on the `data/spotify/*.csv` playlist exports that the library does not have (same matching as the page's playlist view, incl. hand-picked matches), listed once each
and grouped by album artist, then album, ranked for buying: most missing songs first, then most playlists asking for them. Compilations/soundtracks (Various Artists) go last.
Each album says what you already own (other songs of the album / of the artist) so "finish this album" stands out from "new artist". Tab **to buy** in library checks. Read-only.

## Import new music (#84) — `importer.py`, `bin/rune import`, header link **import**
Point at a folder of new music: check the tags, propose fixes, file it into the library. **Dry run by default.**
- **Scan** (read-only): audio files are grouped into albums (same folder + album tag; `Disc N`/`CD N` sub-folders join their parent).
  Per album it proposes album artist (existing tag if consistent, else main artist from the credits, `Various Artists` for a mixed bag,
  else the `Artist - Album (Year)` folder name), album/year/disc, and per track title, track number (tag, else file name `NN - Title`,
  else file order), artist (only filled when empty, never rewritten). Missing tags are filled from names, never invented.
- **Destination** `<Artist>/<Album>/<NN Title>.<ext>` (multi-disc: `<Album>/CD NN/…`), `: / ?` etc. -> `_` like the existing library.
  The artist/album folder reuses the spelling already on disk (matched like cleanup.py: case, "The", punctuation), so `band` lands in `The Band/`.
- **Flags** per file: `exists` (same path), `duplicate` (same normalised title already on that album), `conflict` (two import files collide),
  `error`; per album: no album/album artist tag, no cover image. WAV has no tags: filed by name only.
- **Apply**: per file copy to `<dest>.part`, size check, rename, then the tag fixes go into the *library copy* through `tagwrite.write_tags`
  (so they land in `tag-journal.jsonl` and `rune tags --undo` can revert them), then the source is deleted (move mode, the default; `--copy`
  keeps it). A folder cover image is copied as `cover.<ext>` (skipped if the album has one). Emptied source folders are pruned up to the scanned root.
  A bad file is reported and the rest go on. Never overwrites. After an import the page rescans the library.
- **Undo**: `data/import-journal.jsonl` (gitignored; per batch: src, dest, copied / source-removed). `rune import --undo [BATCH] --apply`
  moves files back to where they came from (or deletes the library copy of a `--copy` import). Tag fixes ride along with the file.
- CLI: `bin/rune import FOLDER [--apply] [--copy] [--no-tags] [--json]`; uses the index cached at Rune's last start for duplicate checks.
  Server: `POST /api/import/scan {path}`, `POST /api/import/apply {path, albums, skip, move}` (rescans server-side, never trusts a client plan,
  refuses folders inside the library), `GET /api/import/progress`. Tests: `tests/test_importer.py`.
- Not done: fuzzy match against MusicBrainz/embedded art, cover-art resolution check, importing straight from the page's file picker
  (browser can't give a real path, so it is a typed path), auto-fixing the ⚠ issues from the page.

## Apply suggestions from the page (#92) — `cleanapply.py`, `POST /api/check/*`
The "library checks" box can now act on three checks (titles & albums, track numbers, stale rules); the rest stay read-only.
- **Titles & albums**: each suggestion has an editable text box (prefilled), an accept checkbox, skip, and "apply N accepted". Only title and album
  tags are written, through `tagwrite.write_tags`, so every change is in `data/tag-journal.jsonl` under a batch id `check-<time>-<rand>`.
- **Track numbers**: per album, the proposed list is shown, then "apply numbers" writes the `track` tag. `order` entries (a guess from file order) are
  flagged and need a browser confirm; the server refuses them without `confirm`. A file that already has a track tag is refused, not overwritten.
- **Stale rules**: "remove this rule" edits `data/cleanup.json` (same layout as the committed file: indent 2, trailing newline). The "update the list"
  case of `album_order` has no button (it needs hand editing).
- **Undo**: the box shows "undo last applied batch" (page batches only, `GET /api/check/batches`, `POST /api/check/undo`); it replays the journal like
  `rune tags --undo`, and refuses files edited since. Import batches are undone with the CLI as before.
- **Never trust the client**: every apply re-runs the check server-side (`scans.report`) and acts only on suggestions that are still current,
  identified by `scans.item_key` (`where | what | suggest`). The client sends keys and, for titles/albums, the edited text; the old tag value from the scan
  is passed as `expect_old`, so a tag changed by another tool after the scan is refused. After a tag write the server re-indexes (`build_index`), the page reloads the library.
- **Skipped suggestions**: `data/check-dismissed.json` (tracked, `{kind: {item key: date}}`). `scans.report` leaves them out (count in `dismissed`,
  "show N skipped" brings them back via `POST /api/check/restore`; `include_dismissed=True` for code). A dismissed suggestion returns on its own only
  if the tag or the suggested value changes (the key changes). Reuse for the other checks: add the kind to `scans.DISMISSABLE` and an apply handler.
- Endpoints: `POST /api/check/{apply/titles,apply/tracknumbers,apply/rules,dismiss,restore,undo}`. Tests: `tests/test_cleanapply.py` (real mp3s via ffmpeg).
- Not done: applying covers/loudness/integrity fixes, WAV tags (tagwrite can't write them), editing track order before applying, file renames (#72).

## Update 2026-12-18: play on Sonos speakers (`sonos.py`, `castserve.py`, `outputs.py`)
Local control over the LAN, no cloud account: SoCo (UPnP, port 1400) drives the speaker, and the speaker *pulls* each track over HTTP.
Checked on three Play:1s (Living Room .112, Sun Room .111, Den .132; firmware 86.11/86.12).
- `castserve.py`: a second, audio-only HTTP server bound to the LAN address (the main server stays on 127.0.0.1: it has tag-write/
  import/delete endpoints and no auth). Routes `/m/<token>/<path>` (audio under the music root; Range + HEAD, because Sonos probes,
  hangs up and fetches again, and seeking needs Range) and `/a/<token>/<dir>` (album art). Token + port are kept in
  `~/.cache/rune-sync/cast-<speaker>.json` so URLs a speaker has queued still work after a restart.
- `sonos.py` `SonosPlayer`: same interface as `library.Player` (mpv), so the transport bar and queue panel are unchanged. Our `queue`
  stays in lockstep with the speaker's queue (index i here = item i+1 there). Shuffle is done here, the speaker stays on NORMAL.
  Volume slider is capped at `max_volume` (default 70). `adopt()` reads the speaker's queue back (after a restart, or when its size
  changes behind our back); a queue that holds anything not ours (Spotify...) is left alone and shown as idle. URLs from an older run
  are laid again, keeping track and position.
- `outputs.py` + `data/speakers.json` (gitignored; copy `speakers.example.json`): `{"speakers": [{"name", "ip"}], "max_volume": 70}`.
  Page: a picker next to the volume slider (hidden when no speakers are configured); `/api/outputs`, `POST /api/output {id}`.
  Switching pauses the old output, then adopts whatever the new speaker already has queued.
- soco is not a project dependency: it is imported lazily from `~/.cache/rune-sync/pylib`
  (`uv pip install --target ~/.cache/rune-sync/pylib soco`); without it rune-sync runs as before and only the speakers say what to install.
- Known gaps: reorders made from another controller are not noticed until the queue size changes or the output is re-picked; no
  grouping / "everywhere" yet; speaker IPs are static config (SSDP discovery missed a freshly booted speaker, so it is not used);
  24-bit/hi-res FLAC and gapless between files not yet checked on real library tracks (the library drive was not mounted).

## Card safety (`cardsafety.py`)
Born from a dying SD card that corrupted quietly: copies landed in the kernel cache, the app said "done", the card never took them.
- **Before a send:** refuse a read-only card, a card with exFAT/I-O errors in the kernel log, or one that fails a first-use write/read-back test (128 MiB, once per card UUID, USB/SD only).
- **During:** every file is `fsync`ed (and its folder) so a refusing card fails on that file; 3 refused writes in a row, or the card going read-only/vanishing, stops the send and writes nothing else (no covers, hearts, play log, library.json).
- **After:** `sync -f` (reports failure instead of hiding it), then a sample of written files (the newest 20 plus a spread, all of them with deep verify) is re-read from the card with the cache dropped and compared with the hash taken at write time. "Safe to remove" rests on that.
- **Eject:** flush, unmount, wait for the mount to disappear, power the reader off; the page says "safe to unplug" only then. Disabled while a send runs.
- **New card:** `rune cardtest PATH [--full]` writes known data to free space and reads it back (fake capacity, bad blocks). Always use eject; never pull the card or hand it to the phone before it says safe.
MTP (the phone's own storage) has no kernel filesystem to inspect, so only presence, per-file size and the fault limit apply there.
