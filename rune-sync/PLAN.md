# Rune desktop (rune-sync, formerly phone-sync) → local phone-media manager (Zune-style)

Single local tool, run on demand (no always-on server). Python stdlib server + one web page,
mpv as the playback engine. Replaces Strawberry for day-to-day use once it feels good.

## Decisions so far
- Output: Opus 128 kbps on the phone SD card (`/media/wr/MUSIC`, exFAT); small MP3/AAC copied as-is.
- Source library: `/media/wr/Green Media/server/data/media/music` (read-only; never written).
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
  `selection.json` (tracked) is the wanted set; "on card" is read from the card itself.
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
