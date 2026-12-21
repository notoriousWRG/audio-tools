# M6 MP3 player (third-party, no Rune app) — `rune player`

One-way sync from the library to the daughter's M6 (Actions Semiconductor chip, USB mass storage, FAT32, label `M6`).
Code: `rune-sync/player.py`, tests `tests/test_m6player.py`, probe script `rune-sync/m6testpack.py` (`--round 2` = playlists).

## What the player needs (measured on the real device 2026-12-20)
- Menus (Artists / Albums / Genres) are built from tags; no folder view. It re-indexes by itself (no refresh step).
  The firmware's `*.LIB` files are its index cache: never touched. (The 7th menu item, "update playlist", is not needed so far.)
- Audio: every format made sound; we write **MP3** (MP3 sources are copied as-is, others encoded at 192 kbps) with **ID3v2.3**
  (UTF-16 text) and a <=320 px cover. Accents and covers display.
- Lyrics: `.lrc` beside the MP3 (UTF-8 or GBK). Lyrics embedded in ID3 do not scroll. We copy `<song>.lrc` from the library when one exists.
- Playlists: `.m3u` that opens only with **backslash separators and CRLF** (either alone fails). Root or `Playlists/`, relative
  or absolute, `#EXTM3U` or not, BOM or not all work. We write `Playlists/<Name>.m3u` with absolute-from-root paths.

## Commands (`bin/rune player`; dry run unless `--apply`)
- `send ITEM... [--playlist NAME]...` ITEM = library path (Artist, Artist/Album, a file). Layout `Artist/Album/NN Title.mp3`
  (FAT-safe names, `D-NN` for disc 2+, ` (2)` on a clash). FLAC/ALAC twins are sent once. Refuses if it would not fit
  (keeps 256 MB free). Files are encoded locally, copied as `.part`, size-checked, renamed. Never deletes.
- `ls` what rune put there (from `rune-player.json` on the player) and what else is on it.
- `clean` removes the test-pack files (T1..T6) and the three factory demo songs + lyrics; leaves `*.LIB`, `System Volume
  Information`, `Playlists/` itself, and anything unrecognised (listed as KEEP).
- `rune-player.json` on the player records source, device path and fingerprint of each file: a re-send skips unchanged files and
  rewrites changed ones; a foreign file at the target path is never overwritten.

## First real send (2026-12-20, "Brave And Strong", 9 tracks)
- Playlist listed and plays, but **not in playlist order** (firmware reorders; not blocking, cause unknown: maybe sorted by path/title).
- Artist/album menu rows are **truncated at about 12 characters** ("The Avett Br", "The New Resp", "Joff Bush &"); the song screen shows full names.
  Tags are right; this is the firmware's display. Possible later option: drop a leading "The " / shorten artist tags for this device.
- Accents, apostrophes and covers display correctly.

## In the Devices tab (2026-12-20)
The M6 is a second device next to the phone card and the discs (id `player`, kind "MP3 player"; listed only while mounted).
- Same flows as the card: select artists/albums/songs -> tray "send to M6" (plan: new / updated / already there / MB, refuses
  when it won't fit); library icons show what is on it; "on this device" list with find, select and "remove from device"
  (only files rune wrote, plus their `.lrc`); progress and retry use the shared send job (`device: "player"`).
- Playlists: the playlist phone-icon button acts on the active device. The player's own state (none / current / stale / gap)
  comes from comparing the `.m3u` on the player with what would be written now; removing a playlist deletes only its `.m3u`.
- Pane: capacity, songs and albums, last send, open folder, eject; no hearts / rescan / library.json (phone-only). A banner
  offers "remove them" when the factory demo songs or test-pack files are still on the player (`clean` action).
- Code: `runesync.py` (player_* functions, `/api/device/*` and `/api/playlist/device` take `id: "player"`), `player.py`
  (execute, remove_tracks, playlist_state, device_view), `library.html`. Tests: `tests/test_m6devices.py`.

## Not done / open
- Non-ASCII characters inside playlist paths: the apostrophe tracks play from the playlist; accents in paths still unverified.
- Which tag the Artists menu groups by (we write TPE1 = track artist, TPE2 = album artist): still unknown, the sent albums were single-artist; check with a compilation.
- Multi-genre tracks write only the first genre.
- No library cleanup rules (`cleanup.json` aliases) applied to names/tags yet; no auto sync (#113) for the player.
- Only one player at a time (the first mounted disk with `MUSIC.LIB`); the card code is still the single-card original.
