# phone-sync → local phone-media manager (Zune-style)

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
1. **Browse + play.** Three-column Artists | Albums | Songs, lowercase light headings
   (bundle Selawik), album art (folder.jpg/cover), transport bar, queue, mpv playback.
   Read real tags via ffprobe (cache alongside the existing index); fall back to folder names.
2. **Card view.** Per-track phone icon = on the card; click to add/remove. Show free space,
   what changed since last sync, remove-from-card. Keeps the existing convert/copy engine.
3. **Hearts + playlists.** Heart column → Favorites; named playlists; export `.m3u` to the card.
4. **Cleanup.** Flag missing tags/art, merge FLAC+ALAC duplicates, odd folder names (`_NSync`).
5. **Later:** more themes, pictures tab, audiobooks.

## Current state
- `phonesync.py` + `picker.html`: tree picker, parallel Opus convert, dedupe of same-track
  FLAC/ALAC, cover copy, progress. Tested end to end. First full-library run in progress.
