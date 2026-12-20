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

## Not done / open
- Non-ASCII characters inside playlist paths (the test lists were ASCII): encoding unverified. Check with an accented title.
- Which tag the Artists menu groups by (we write TPE1 = track artist, TPE2 = album artist): check with a compilation.
- Multi-genre tracks write only the first genre.
- No library cleanup rules (`cleanup.json` aliases) applied to names/tags yet; no Devices-pane / web UI entry; no per-device selection memory.
- Phase 2 (see the analysis in the session): generalise the single "card" into device profiles so the M6 appears in the Devices pane.
