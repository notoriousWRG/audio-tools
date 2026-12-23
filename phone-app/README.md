# Rune: Zune-style player for the Rune desktop SD card

(Formerly "Tunes". The internal package stays `local.tunes` so updates install over the old app and keep its settings.)

Local-only Android player (Kotlin, Compose, Media3). No sync, no network: `rune-sync/runesync.py`
fills the SD card, this app plays it. Target device: Unihertz Jelly Star (~3" screen), so
the UI is text-first with big touch rows and no app bar.

## Status: MVP (tested on an emulator, not yet on the phone)
- **Library**: reads `library.json` from the card root (written by rune-sync on every sync, or
  `python3 rune-sync/runesync.py --write-library`). If missing, falls back to scanning folders.
- **Pivot UI** (swipe sideways or tap the headings): playlists, genres, artists, albums (art grid), songs, settings.
  Tap an artist/album/playlist to drill in; Back goes up.
- **Playback**: Media3 ExoPlayer in a MediaSessionService (background, lock screen, Bluetooth/headset
  buttons, gapless). Mini player at the bottom; tap it for now playing (art, seek, prev/play/next,
  shuffle, repeat off/all/one, heart, queue).
- **Playlists**: every `Playlists/*.m3u` on the card (what rune-sync "Add to device" writes); entries not
  found on the card are counted, not hidden.
- **Long-press menu**: long-press a song for heart / play next / add to queue; long-press an album,
  artist, genre or playlist row for play next / add to queue (all its songs, in order). "Play next" goes
  right after the current song and after earlier "play next" songs; with shuffle on it is the next song in
  the real shuffle order (the service slots the songs into ExoPlayer's shuffle order itself).
- **Editable queue** (now playing > queue, #129): swipe a row left or right to remove it (undo bar for 8 s;
  the playing row is fixed and not swipeable); press and hold a row, or drag its grip (three lines), to move
  it: the row lifts, a bar shows where it will land, the list scrolls at its edges. Tap the grip for
  up / down / remove buttons; TalkBack gets "Remove from queue" / "Move up" / "Move down" actions on each row.
  With system animations off the swipe and lift animations are skipped. Edits are persisted like the rest of
  the queue (kill/restore keeps them). Not done: save queue as playlist. Index math is in `QueueEdit.kt` (unit tested).
- **Navigation** (#127): pivot words playlists, genres, artists, albums, songs; settings is the gear at the top right. Detail and settings pages show a crumb (`← artists › Abba`). A stale or old-format card shows one quiet line under the header. The header jumps, it does not glide.
- **Themes** (Settings): `rune` and `aurora` are generated from `rune-sync/themes/*/theme.json` by `design/tokens.py` (shared with the web page, #127); ember, dusk, moss and high contrast are phone-only.
- **Loading / error / empty**: the shared rune sign (`RuneSign.kt`), see `rune-sync/DESIGN.md`.
- **Android Auto**: the now-playing screen has a **Shuffle** action (#119). It shuffles what is left of the queue (the current song keeps playing), a second tap restores the original order, and its icon and name (`Shuffle: on` / `Shuffle: off`) follow shuffle changed on the phone. Not yet tried on the Desktop Head Unit or a real car.
- **Now playing gestures**: swipe the art/title left = next song, right = previous song (slides out and
  back in), down = leave now playing. Only the art block listens, so the seek bar and the pivot's
  sideways swipe are unaffected.
- **Hearts**: long-press a song (menu), or the heart on now playing. Stored on the phone and mirrored to
  `Playlists/Phone Hearts.m3u` on the card (the desktop never writes that name, so it can't clobber it).
  First launch on a new phone imports that file.

## Logo and icons
The mark is the rune ᚱ (Raidho): a stem, a bowl that is also a play triangle, and a leg, drawn with
straight mitred strokes (aurora gradient on midnight). Control icons share the style: 24-unit grid,
straight strokes, chamfers instead of curves. **Everything is generated from `design/icons.py`** (one
path string per icon); edit there and run `python3 phone-app/design/icons.py` to regenerate the SVGs
(`design/svg/`), the Android vector drawables (`res/drawable/ic_*.xml`), the adaptive launcher icon
(`mipmap/ic_launcher.xml`: background, gradient foreground, monochrome themed-icon layer), the
notification small icon (`ic_notification`, set in `PlaybackService`) and the desktop favicon
(`rune-sync/static/favicon.*`, served by `runesync.py`). Open `design/icons-preview.html` to review it all.
Now playing uses icons for prev / play / pause / next (octagon ring on play), shuffle, repeat (off / all
/ one has a "1"), heart (outline / filled pink) and queue; an active option is aurora-coloured with a
small diamond under it. Queue edit rows are icon + word. Text stays for everything else (menus, tabs).

## Storage access (important)
Android 11+ refuses to let an app pick the *root* of an SD card with the folder picker, and the card
here has artists at its root. So the app uses **All files access**: first launch shows a screen that
opens the right Settings page, then lists `/storage/<card-id>` to tap. "Pick a folder instead" (the
picker) still works for music kept in a sub-folder. Both paths share one `Fs` interface (`Library.kt`).

## Install
APK is on the card as `Rune.apk` (open it in a file manager; allow "install unknown apps" once), or:

    export JAVA_HOME=~/jdk ANDROID_HOME=~/android-sdk PATH=~/jdk/bin:~/android-sdk/platform-tools:$PATH
    cd phone-app && ./gradlew assembleDebug
    adb install -r app/build/outputs/apk/debug/app-debug.apk

Toolchain lives in `~/jdk`, `~/gradle`, `~/android-sdk` (+ an emulator AVD named `jelly`, 480x854).

## Known gaps / ideas
- Not run on real hardware yet; sizes/spacing tuned only on a 480x854@320dpi emulator.
- No search, no letter-jump list for 2.8k songs, no sleep timer, no equaliser.
- Themes (accent colour/background) not wired up; accent is fixed pink.
- Stale library.json (#61): rune-sync writes `version` (2), `count` and `features` into library.json. After each load the app lists the card's folders (no file is opened, about one list call per album) and counts music files; if that differs from the songs library.json lists, Settings shows a warning and the "settings" page name gets a `!`. A library.json with `version` below 2 (older rune-sync, so no genres) gets "run a sync" instead. Fix it by running rune-sync; "rescan library" only re-reads the same file. Old files without these fields keep working.
- Hearts are merged into the desktop Favorites master by rune-sync on each sync (phone-added and phone-removed; PC-only favorites stay).

## v0.4 (2026-12-12)
- Nav: playlists | genres | artists | albums | songs | settings. Starts on artists; genres is one swipe left. The genres page only exists when `library.json` carries `genres` (rune-sync, #77); older libraries get the old five pages.
- Genres page: each genre with its artist count. Tap one for play all / shuffle (every track tagged with that genre, via `Playback.shuffleAll`) and its artists; an artist with several genres is listed under each, and tapping one opens that artist's page with only the songs of that genre. Untagged songs are not listed (#78).
- Songs page has a search box (title, artist, album; all words must match). Artists and songs have an A-Z
  strip on the right edge (tap or drag). Album counts were dropped from the artists list.
- Aurora palette (green, teal, violet on midnight). Headings use a gradient.
- Header font: drop a TTF at `app/src/main/res/font/head.ttf` (lowercase name) and rebuild; headings pick it up,
  otherwise the system font is used.
- Themes (#59): Settings > theme picks one of aurora (default), ember, dusk, moss or high contrast (black, yellow/cyan). Every colour comes from `Palette` in `Ui.kt` via `Theme.cur`, so headings, accents, tints (the runic icons are tinted at runtime, never regenerated) and bars all follow it; the choice is saved in the app's preferences. The launcher and notification icons are fixed.
- Settings shows "card last synced" (the `generated` time in library.json).
- Hearts are two-way with the desktop: if `Playlists/Phone Hearts.m3u` was rewritten by rune-sync, the app adopts it.

### Header font
`fonts/` holds the two candidates (SIL Open Font License, texts alongside), from the google/fonts repo:
Uncial Antiqua (heavier, more rune-like; currently in use) and Almendra (lighter, more readable).
The app uses `app/src/main/res/font/head.ttf`; to switch, copy the other file over it and rebuild.

## Unreleased
- Queue screen follows the player's real (shuffle) order (#53).
- Queue, current song, position, shuffle (with its order) and repeat are saved and restored after the app/service is killed; it comes back paused (#57).
- Multi-disc albums keep one album page, sorted disc then track, with "disc N" separators (disc from the tag, else a `Disc 2`/`CD2` sub-folder) (#60). Artist case variants (`Nobigdyl.`/`nobigdyl.`) were already merged by rune-sync cleanup and again in the app.
- Listening log (#63, capture only): the service appends one JSON line per listen to `Rune/plays.jsonl` on the card (only the phone writes it).
  A listen counts as a **play** once the heard time passes 50% of the song or 4 minutes, whichever is first; a shorter one that ends because
  you moved on is a **skip** (listens under 1 s are not logged). Heard time is real playing time, so pausing or seeking doesn't inflate it.
  Fields: `v` (1; readers ignore unknown fields), `ts` (epoch ms, listen start), `path` (as in library.json), `key` (normalised `artist|album|title`
  to re-link after moves/retags), `heard`, `dur`, `outcome` (`played`/`skipped`), `skip_at` (skips), `dev` (per-install id). No tags or playlist
  context are stored: album/genre are looked up from the library later.
  Crash safety: each event is fsynced to a spool file in app storage first, then appended to the card and the spool emptied; if the card is away it
  retries on the next event or service start. A listen in progress is checkpointed every 5 s and logged on the next start if the app was killed.
