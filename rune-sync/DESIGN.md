# Rune design reference

One page. The web page (`rune-sync/library.html`) and the phone app follow it, so a change lands in both. Part of #127 (epic #123).

## Tokens

The single source is `rune-sync/themes/<name>/theme.json` (`default`, `aurora`). The page loads it at start and sets every string value as a CSS custom property `--<key>`; `library.html` only keeps first-paint fallbacks. Add a token in `theme.json` for both themes first, then use it. Do not write a colour literal in a component.

| Token | Use |
|---|---|
| `accent`, `accent2` | brand pair. Selection and progress are `accent` → `accent2` left to right; `accent2` alone is the "current / hover / link" colour |
| `fg`, `muted` | text, secondary text (`muted` is for hints and metadata, never for the only copy of something important) |
| `bg`, `panel` | page, and the translucent column behind lists |
| `surface`, `surface-2` | dialogs; menus and popups |
| `scrim` | the dim behind a dialog |
| `line`, `tint`, `tint-2` | borders; hover wash; stronger wash (bars, pressed) |
| `ok`, `warn`, `bad`, `info` | status colours (see status rules: never alone) |
| `font`, `font-display` | body (Selawik stack); headings and the wordmark (Uncial) |
| `space` → `--s1..--s5` | 4, 8, 14, 18, 28 px. Use these, not new numbers |
| `radius` | 6 px for buttons and chips; pills use 99px; list rows are square |
| `motion-slow` | 2.4 s: the base period for any looping motion |

Type: body 15 px weight 300; list metadata 13 px; column headings 24–26 px in `font-display`, lowercase; dialog titles 24 px `font-display`. The logo gradient (`#3ef2a6 → #22d3ee → #9b8cff`) is brand art, not a token.

Background art: `background.svg` in the theme folder, fixed and covering; `panel` keeps text readable on top of it.

Phone: `phone-app/design/tokens.py` generates `Tokens.kt` from the same `theme.json` files (the phone's `rune` and `aurora` palettes, the spacing steps `Tok.S1..S5`, `Tok.RADIUS`, `Tok.MOTION_SLOW_MS`). Edit the JSON, run the script, never retype a hex. The web themes have two brand colours, so the phone gradient is `accent → accent2`; translucent tokens (`line`, `tint-2`) are flattened over `bg`. The phone keeps ember, dusk, moss and high contrast as extra palettes of its own. Touch targets are the phone's own concern (48 dp minimum).

### Phone status (#127)

- Done: tokens (above); the loading / error sign (`RuneBusy`, `RuneErr` in `RuneSign.kt`: rune that traces itself, still under system "remove animations"; error is a struck rune, a sentence, the reason, **try again**) used for reading the library and for a library that cannot be read; one empty-state style (`EmptyNote`, muted, says what to do next).
- Navigation: the phone keeps its own section words (playlists, genres, artists, albums, songs) but follows the web's flow. The lit word uses the gradient and the rest are muted, and the header jumps to the lit word instead of gliding (no auto-scrolling). Settings is a **gear** at the top right that opens a page over the pivot, not a pivot word. Detail and settings pages open with a **crumb**: a labelled back (`← artists`); settings adds its name (`› settings`) since it has no heading of its own. A card that needs a sync shows as **one quiet line** under the header (`△ card is out of date: run a sync in rune-sync`, tap for settings), words and a shape, never the old `settings!` or a pink banner.
- Web only, by design: device-state icons (#121) and send-queue state (#122). The phone has no device list and no send queue, and everything it shows is already on the card, so there is nothing for those indicators to say. If the phone ever compares the card with the library per item, that is a new issue.
- Deferred: a TalkBack pass and the phone's accessibility checklist. The app is for the owner and family, so this is low priority for now.

## Status indicators: shape, not colour alone

Every status has a word or a shape as well as a colour. Colour only reinforces.

- Chips carry a text label (`you own this`, `YouTube copy`, `high confidence`), an outline, and the status colour. Never a bare coloured dot.
- Errors: struck-through rune glyph + a sentence + (where it can be retried) a **try again** button. Loading: the rune + a sentence. Success: a check mark `✓` or the word "done".
- State changes that matter are written ("queued", "sending", "done"), not only tinted. Selection is the gradient *and* a different row weight/marker, never colour alone.
- Check any new status against a greyscale screenshot: if two states look the same, add a word or a shape.

### Send-queue state on items (#122)

Rows of artists, albums, songs and playlists show where they are in the send queue, in the status column (`.stc`, 32 px, never resized), in their own `.qs` element next to the loaded icon.

| State | Shape | Words (tooltip + `aria-label`) |
|---|---|---|
| queued | ring with list lines | "queued for <device> — waits its turn" |
| sending | ring with a disc that fills with the send's progress (a quarter when unknown) | "sending to <device> — 42% of this send done" |
| done | no indicator of ours: the loaded icon is back | |

- A dashed ring means only some of the row's songs are queued or sending; the tooltip gives the count. Roll-up: sending if any song is sending, else queued if any is queued (rules are written above `qsCompute` in `library.html`).
- While queued or sending, the indicator takes the slot of the loaded icon (`.stc.hasqs .ph` is hidden); the loaded icon returns when the send ends.
- Doubles are prevented: the selection tray, the right-click "send to ..." and every other send path leave out songs already queued or sending, and say how many were skipped ("2 new, skip 6", a toast). When nothing new is left the action is disabled with a tooltip saying why. The server also drops files already running or waiting for the same device.
- The fill steps with no animation; under `prefers-reduced-motion` its transition is removed too. Nothing pulses.

## Find music (#125)

Same frame as Collection and Playlists: the pinned list (fixed 280 px, folds into a strip under 720 px) is the **playlist filter** (All, each playlist with its missing-song count, Added by hand; a playlist with nothing missing stays, with 0). The main area is either the **wishlist** or, after a search, an **artist page** (crumb `wishlist › search › artist`, `← wishlist` button, Esc in the search box).

- Wishlist filters are chips, not dropdowns: Browse, Show, Ownership (radio groups: one Tab stop, arrows inside), Sort (a select), compilations (toggle), expand all. The chosen chip is the gradient *and* a check mark; the check's room is always reserved, so choosing never moves a neighbour.
- Wishlist rows are artist > album > song. Buttons: *find more* (artist, album), *import* (album, song), a small ✕ for what was added by hand. One row is in the tab order at a time; arrows move, Enter / Space / → / ← open and close an album.
- A wishlist row has no device state (it is not in the library), so its status column carries the **import state** in the #122 shapes: filling disc = importing now, ring with lines = waiting in an auto import, dashed ring = only some of the row's songs. A row whose YouTube copy is on the active device shows the loaded icon. The pinned list's playlist row shows the disc while its auto import runs.
- The **bottom bar** (`#ibar`, always 44 px, says "nothing importing" when idle) holds one segment per job in flight: the YouTube import and the auto import, each with the shared loading sign, `n of m`, a queue count (`2 waiting`) and an *open* button for its panel. On Find music it replaces the floating pills (`#ytpill`, `#yapill`), which still show on the other tabs.
- Empty states: empty wishlist, a playlist with nothing missing, nothing added by hand, nothing matches the filters, no artist found. Errors use `RL.err` with *try again* (wishlist, playlist list, search, albums, tracks).

## Devices drawer (#128)

The drawer (`#dev`, opened by the `devices` tab on the right edge, Esc closes and returns focus to it) is a fixed `min(520px, 94vw)` wide; on a narrow window it overlays the page. Its scrollbar gutter is reserved, so nothing changes width.

- **Two tabs** (`role=tablist`, arrow keys / Home / End; the same weight in every state so selecting never changes a tab's width): *devices* (plugged in, this device, needs attention, sending, on this device; burn / disc info for a drive) and *card sync* (when the card connects, sync now / what would change / not now / undo, space to keep free, re-send changed songs, deeper check, recent syncs, sync progress). A card-sync question (`state: ask`) opens the drawer on *card sync* and puts a "question" chip on the tab.
- **Sections** (`sec()`): a muted lowercase 13 px head with a reserved slot at its right (a busy sign, a button), then the body. A section with nothing to say is `hidden`.
- **Plain words first.** Device name, free space, `n songs · m albums loaded`, last send. Paths, format, raw status and ids sit behind a *details* toggle (same type, not monospace). Device state is a word chip (`✓ connected`, `reading…`, `not connected`, `no disc`), never a bare dot.
- **Device cards** are buttons (`aria-pressed`); the selected one has a check mark, a bar and the accent border. Icons: the loaded phone and the needs-update phone from #121 beside the song count and the "needs update" line; the send queue uses the #122 queued / sending shapes with the state in words (`queued`, `sending`) and a remove button per queued send.
- **Loading and errors** use `RL`: `looking for devices…` (inline, in the *plugged in* head), `reading what is on …`; failures are `RL.err` with *try again* (detect, device detail, card sync settings). A failed action is an inline message at the top of *this device* (`devErr`, dismissible, with retry where it can be retried); a failed card-sync action shows beside the sync buttons. No `alert()` for these.
- **Empty states**: nothing plugged in (how to connect each kind), device not connected, nothing loaded yet (what to do next), nothing matches the search, no disc / data disc, no syncs yet.
- A poll that re-renders the drawer keeps the scroll position and the focused field.

## Motion and reduce-motion

- Every animation has a static fallback under `@media (prefers-reduced-motion: reduce)`: the animation is removed, not shortened.
- Slow and small: loops run at `motion-slow` or slower, travel a few pixels at most, and use ease or linear. Nothing flashes, blinks, bounces or pulses; nothing slides in from off-screen; no auto-scrolling.
- Never move layout when something finishes loading: reserve the space (the loading sign sits where the content will go) and replace in place.
- Information is never carried by motion alone: the message is always text.

## The loading and error sign (#111)

One component, `RL` in `library.html`, used by every pane that waits.

- `RL.busy(message, {n, of, inline})`: small rune that traces itself slowly (CSS only), the message, and, when known, "12 of 40" with a thin progress bar. Static rune under reduce-motion. `role="status"`, `aria-live="polite"`.
- `RL.err(message, {hint, retry, inline})`: replaces the busy sign in the same place: struck-through rune, a plain sentence about what could not be done, a smaller hint with the server's reason, and **try again** when it can be retried. `role="alert"`.
- `RL.show(el, html, retryFn)` puts either into a pane and wires the retry button.
- Message style: lower case, present tense, what is happening ("loading Abba's albums…"), not how ("please wait"). Errors say what failed, then the reason; no blame, no codes in the headline.
- Put the sign where the user is looking (the pane that will fill), not in a distant status bar.
- Panes that refresh in the background (polled lists, refresh after adding) stay as they are; only a first look shows the sign.

## Empty states

A pane with nothing in it says why and what to do next, in `muted`, with no decoration: "nothing on the wishlist: add songs and albums from the search", "pick an artist", "no album releases". Empty is not an error and has no icon or retry. A filter that hides everything says "nothing matches" and keeps the filter controls visible.

## Error states

Failed load: the error sign in the pane that failed, with retry. Failed action: the message next to the control that was pressed (the control returns to enabled). Partial failure (some items imported, some not): list the failures with their reasons below the successes; do not collapse to one generic message. Never `alert()` for something the user can retry; never lose what the user typed.

## Accessibility checklist

- [ ] Text contrast at least 4.5:1 on `bg`/`panel`/`surface` (`muted` only for secondary text; large text 3:1).
- [ ] Status never by colour alone (word or shape too).
- [ ] Every animation has a reduce-motion fallback; nothing flashes or pulses.
- [ ] Everything reachable and operable by keyboard; visible focus ring (`outline: 2px solid var(--accent2)`); see Keyboard (#130).
- [ ] Loading and error signs announce themselves (`role="status"` / `role="alert"`).
- [ ] Icon-only buttons have a `title` / accessible name.
- [ ] Works at half a screen width without horizontal scrolling or hidden controls.
- [ ] Targets are comfortable to hit (web: at least 24 px; phone: at least 48 dp).
- [ ] Layout does not jump when data arrives.

## Settings (#126)

A **gear** in the header (top right, `aria-pressed`, underline when open) opens Settings as a page like the other tabs: no tab word is lit, the pinned section list (fixed 280 px, a strip under 720 px, same rules as #124) is on the left, the section page on the right. The crumb is `settings › section › page`; the **← collection / playlists / find music** button (and Esc) goes back to where you came from. Esc goes back one step: out of a check group to the Checks overview, then out of Settings; it leaves a text field first, and it stays out of the way of dialogs, the devices drawer and menus. The last section is remembered (`localStorage rune.settings.sec`). Settings covers the web page only; devices and card sync stay in the Devices drawer.

- **Sections:** Library (rescan with last-scanned time and result, library location with *Copy path*, import new music as three inline steps: folder, proposed fixes, file it, with keep-originals and held-back options, progress and the batch / undo command), Checks, Genres, Appearance. The old Manage menu and its modals are gone.
- **Keyboard** (#130): the last section lists every shortcut as keycap chips with a plain description, in four groups (Moving around, Playback, Panels, Acting on rows) and a note on when single keys do not fire. It is generated from `KBKEYS` in the keyboard section of `library.html`, the same list the `?` overlay shows, so the two cannot drift. Static page; the list is one focusable region.
- **Checks** are four topic groups (tags and covers, duplicates, files, playlists and rules), not read-only versus apply. The overview has **run all checks**, the last-run time (server side, `web-settings.json`) and a count per group (`not run yet` until it has run; counts are remembered in `localStorage`). A group page has a radio-chip row of its checks (chosen = gradient + ✓, counts in a fixed 3.2ch slot so chips never move) and the selected check below. Missing tags and cover art are one check, `missing tags and covers`: the cover chip also lists cover quality. Checks that act (titles, track numbers, stale rules) keep accept / edit / skip / apply, *show N skipped*, and a **journal** panel with the last batches and *undo*. Confirmations are inline (`.ask`: question + *yes* + *cancel*), never a dialog. Checks that have a CLI command show it as `code` + **Copy command**.
- **Copy command** (`cmdBtn`): the command in `code`, a button whose label becomes `copied ✓` for two seconds; its width is fixed so nothing moves.
- **Appearance:** radio cards, one per folder in `themes/` (swatch of bg, accent, accent2, fg, muted; chosen = gradient + ✓ + the words "in use"). Choosing applies live (`applyTheme` sets and clears the `--token` properties) and is saved with `POST /api/settings {theme}` (server, `~/.cache/rune-sync/web-settings.json`) and in `localStorage rune.theme` for the first paint. A failed save says so and offers *try again*.
- States: every page has an empty state in words ("nothing found ✓"), loading and errors use `RL` in the pane that waits (a reserved `min-height`, so content replaces it in place), and a failed apply says what failed next to the control.

## Keyboard (#130)

One section of `library.html` ("keyboard (#130)", just above `firstLoad`) owns keys, focus and the screen-reader basics. New widgets join it by adding a line to `KBC`; they do not add their own `keydown` handler (a small local one is fine for a native-like widget such as the genre dropdown, the drawer tabs and text fields).

**Tab order** follows the page: header (pivot tabs, genre filter, gear, search) > pinned list > detail pane > devices tab (right edge) > drawer when open > queue panel > now-playing bar. **One Tab stop per composite**: the pivot tabs, each list and each group of cards is a roving tabindex (the open or last-used row has `tabindex=0`, the rest `-1`). The active row's own buttons (device icon, heart, ×, *find more*, *import*) are Tab stops only while their row is the active one.

**Inside a composite:** ↑ ↓ move, Home / End, PgUp / PgDn jump ten, cards in a grid also use ← →. Pivot tabs and the settings sections switch as you arrow (the same rule as the drawer tabs). **← →** hop between the pinned list and the detail pane (→ opens the list row first; in the wishlist ← → close and open an album before they hop). Under 720 px → hides and ← reopens the list overlay. **Enter** is the row's main action: open an artist, album or playlist; play a song; import (wishlist, tracks); Shift+Enter plays whatever opens. **Menu** or **Shift+F10** on a row opens its right-click menu (↑ ↓ Home End, Enter runs, Esc or Tab closes and gives focus back).

**Esc goes back one step**, in this order: help overlay > menu > genre dropdown > inline question (cancels it) > dialog (match, genres, YouTube, auto import) > text field (clears the header search first; leaves Find results for the wishlist; otherwise leaves the field) > devices drawer > queue panel (when focus is in it) > list overlay (narrow) > multi-selection > Settings (out of a check group, then out of Settings) > detail pane to its list > up one crumb (album > artist > all, artist page > results > wishlist).

**Single keys** work only when focus is not in an input, textarea, select or contenteditable, never with Ctrl / Meta / Alt (Ctrl+A keeps selecting all songs), and not while a dialog is open. They are listed by **?** and under Settings > Keyboard (`KBKEYS` in the code is the one list; both are generated from it).

| Key | Does |
|---|---|
| `/` | focus search (Find music: the MusicBrainz box; none in Settings) |
| `?` | the help overlay |
| Space | play / pause, unless a button, tab, radio, checkbox or field has focus (they keep Space) |
| `n` / `p` | next / previous track |
| `q` / `d` | show or hide the queue / the devices drawer |
| `s` | send the focused row (or the selection it is part of) to the active device |
| `w` | add the focused Find track, or the open release, to the wishlist |
| `f` | favorite the focused song |
| `x`, Shift+↑ ↓ | pick / extend the selection (same as Ctrl- and Shift-click) |
| Delete | remove the row from the playlist, queue or wishlist |

Letters were chosen so they do not clash with the browser (no Ctrl / Alt) or with layout-dependent punctuation (AltGr counts as Ctrl+Alt on Windows). Screen readers that use single letters for their own browse mode pass them through once focus is in a list or field (focus mode).

**Layers manage focus.** Dialogs (`#mm`, `#ge`, `#yt`, `#ya`) and the help overlay take focus when they open (the dialog box, `tabindex=-1`, `aria-modal`), trap Tab, and give focus back to what had it. The drawer is not modal: Esc closes it and returns focus; opened from a row's device icon it takes focus on its tab.

**Focus survives redraws.** The section watches the lists and panels that redraw (`KBC`, `KBP`); when the focused node is removed and nothing else has focus, the same item (by its `data-*` and text, else the same position) gets focus back, and the roving stop is re-applied. A blur on purpose (a click on empty space) is not undone.

**Screen reader:** pivot tabs are a `tablist` with `aria-selected`; lists are `role=list` with `listitem` rows named by their text (the focused row also carries `aria-current` when it is the selected one); the Find playlist filter and settings sections keep `listbox` / `tab`; the menu is `role=menu` with `menuitem`s; dialogs are `aria-modal`. A polite live region (`#kbsr`) says the new track, play / pause from the keyboard, favorites and when a send starts or ends; toasts, `RL` signs and the selection and wishlist summaries were already live. Not verified with a real screen reader (see the issue).
