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

Phone: read the same `theme.json` values (mirror or generate; do not retype hex). Keep the type scale and spacing steps; touch targets are the phone's own concern (48 dp minimum).

## Status indicators: shape, not colour alone

Every status has a word or a shape as well as a colour. Colour only reinforces.

- Chips carry a text label (`you own this`, `YouTube copy`, `high confidence`), an outline, and the status colour. Never a bare coloured dot.
- Errors: struck-through rune glyph + a sentence + (where it can be retried) a **try again** button. Loading: the rune + a sentence. Success: a check mark `✓` or the word "done".
- State changes that matter are written ("queued", "sending", "done"), not only tinted. Selection is the gradient *and* a different row weight/marker, never colour alone.
- Check any new status against a greyscale screenshot: if two states look the same, add a word or a shape.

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
- [ ] Everything reachable and operable by keyboard; visible focus ring (`outline: 2px solid var(--accent2)`).
- [ ] Loading and error signs announce themselves (`role="status"` / `role="alert"`).
- [ ] Icon-only buttons have a `title` / accessible name.
- [ ] Works at half a screen width without horizontal scrolling or hidden controls.
- [ ] Targets are comfortable to hit (web: at least 24 px; phone: at least 48 dp).
- [ ] Layout does not jump when data arrives.
