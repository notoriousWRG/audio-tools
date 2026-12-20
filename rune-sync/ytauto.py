"""Auto mode for the YouTube import (#112, part of #107): pick a playlist, approve the batch once, let it run unattended.

  plan_items(report, playlist) -> {"playlist", "items": [...], "left_out": {...}}      read-only: what the playlist is missing, as a checklist
  Auto(web).start(playlist, items) / cancel() / retry_failed() / undo() / dismiss() / resume() / status()
  main(...)  -> `rune yt-auto PLAYLIST [--dry-run] [--yes]`

How the batch is built: wanted.report() already knows which songs of which playlist are not in the library (a YouTube-only copy does not count as
owned, but it is not re-imported either: those are left out). Missing songs of one playlist that sit on the same release (two or more, an album
named, not a compilation) become ONE album item (ytalbum: the whole release, the tracks you already own are skipped); every other song is a song
item. The user ticks / unticks and confirms once; start() re-derives the items from the report itself (the page only says which ids), so nothing
the page sends can add an import the checklist did not show.

How an item runs (one at a time, through the same ytweb.Web task the import panel uses, so the same downloads, auto-retry, tagging and journal):
  1. find a link with ytsearch.find_links; only a candidate labelled "high" is taken (duration within tolerance against MusicBrainz, matching title,
     no penalty word, artist / Topic / VEVO uploader for a song; for an album a playlist whose every track fits, importable). Anything else: needs you.
  2. download + import through Web.start_song / start_album. Web files a song only when ytimport's plan is "high" and an album only when ytalbum's
     plan has no review reasons (before AND after the download). When it stops for review instead, the staged files are discarded (Web.cancel) and
     the item is "needs you" with those reasons. Nothing low or medium is ever filed here: this module has no code path that calls confirm().
An item ends as: imported | needs_you (reason, reasons, links to finish by hand) | failed (error; retry_failed redoes only these).
Be gentle: a pause between items (PAUSE s, also between the search and the download); MusicBrainz is limited to 1 request/s inside mbz; the run
refuses to start without yt-dlp / deno / ffmpeg and stops with a message when yt-dlp looks broken or three items in a row fail.
The run is saved to data/ytauto.json after every step: a reload shows it again; after a restart a run that was going shows as "interrupted" and
resume() carries on with the items not done (the item that was in flight starts again).
"""
import argparse, copy, json, os, sys, threading, time, uuid
from pathlib import Path

import importer, mbz, scanutil as su, ytalbum, ytfetch, ytsearch
from ytimport import YtImportError

PATH = Path(__file__).resolve().parent / "data" / "ytauto.json"
PAUSE = 5.0                  # s between the steps of an item and between items: polite to YouTube
MAX_STREAK = 3               # failed items in a row before the run stops
LINKS = 3                    # candidate links kept on a needs-you item


class AutoError(Exception):
    pass


# ---------- the checklist ----------
def plan_items(rep, playlist):
    """rep: wanted.report(...). -> {playlist, items, left_out}. Items in playlist order; each has id, kind (song|album), artist, album, year, pos,
    title (song) or tracks (album: the playlist's missing songs on it), checked True."""
    items, left = [], {"youtube": 0, "compilation": 0}
    for g in rep["artists"]:
        for a in g["albums"]:
            mine = [s for s in a["songs"] if playlist in s["playlists"]]
            left["youtube"] += sum(s["status"] == "youtube" for s in mine)
            miss = [s for s in mine if s["status"] == "missing"]
            if not miss:
                continue
            if g.get("va") or su.is_va(a["artist"]):
                left["compilation"] += len(miss)
                continue
            pos = lambda ss: min((s["placement"].get(playlist) or 10**6) for s in ss)
            base = {"artist": a["artist"], "album": a["album"], "year": a["year"], "checked": True}
            if len(miss) >= 2 and a["album"]:
                items.append({**base, "id": a["id"], "kind": "album", "pos": pos(miss), "tracks": [s["title"] for s in miss], "owned_on_album": a["owned_album"]})
            else:
                items += [{**base, "id": "s:" + (s["uri"] or su.title_key(s["title"])), "kind": "song", "pos": pos([s]), "title": s["title"]} for s in miss]
    items.sort(key=lambda i: (i["pos"], i["artist"].lower()))
    return {"playlist": playlist, "items": items, "left_out": left}


def playlist_names(rep):
    return [p["name"] for p in rep.get("playlist_list", [])]


# ---------- the run ----------
class Auto:
    def __init__(self, web, path=None, *, pause=PAUSE, deps=None, finder=None, releaser=None, lengther=None, on_change=None):
        self.web, self.path = web, Path(path or PATH)
        self.pause, self.deps_fn = pause, deps or ytfetch.check_deps
        self.finder, self.releaser, self.lengther = finder or ytsearch.find_links, releaser or ytalbum.find_release, lengther or self._length
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self._hint = ""
        self.thread = None
        self.run = None
        self._load()

    # ----- storage
    def _load(self):
        try:
            r = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(r, dict) or not r.get("items"):
            return
        if r.get("state") == "running":                      # the app went away mid-run: the item in flight starts again on resume
            r["state"], r["message"] = "interrupted", "the app was restarted while this was running; resume carries on with what is left"
            for i in r["items"]:
                if i["state"] == "working":
                    i.update(state="pending", phase="")
        self.run = r

    def _save(self):
        if self.run is None:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.run, indent=1, ensure_ascii=False))
        os.replace(tmp, self.path)

    def _set(self, **kw):
        with self.lock:
            self.run.update(kw, updated=time.time())
            self._save()

    def _item(self, it, **kw):
        with self.lock:
            it.update(kw)
            self.run["updated"] = time.time()
            self._save()

    # ----- state
    def active(self):
        return bool(self.thread and self.thread.is_alive())

    @staticmethod
    def counts(run):
        c = {k: 0 for k in ("pending", "working", "imported", "needs_you", "failed", "undone")}
        for i in run["items"]:
            c[i["state"]] = c.get(i["state"], 0) + 1
        return c

    def status(self):
        with self.lock:
            if not self.run:
                return {"state": "idle"}
            r = copy.deepcopy(self.run)
        r["counts"] = self.counts(r)
        r["live"] = None
        if r["state"] == "running":
            w = self.web.status()
            if w.get("state") != "idle":
                f = w.get("fetch") or {}
                r["live"] = {"phase": w.get("phase", ""), "progress": w.get("progress") or {}, "fetch": {"current": f.get("current"), "progress": f.get("progress")}}
        return r

    # ----- starting
    def start(self, playlist, items, chosen=None):
        """items: plan_items(...)["items"] (re-derived by the caller from the report); chosen: ids that stay ticked (None: all)."""
        with self.lock:
            if self.active() or (self.run and self.run["state"] == "running"):
                raise RuntimeError("an auto import is already running")
            if self.web._busy() or (self.web.task and self.web.task["state"] in ("working", "review")):
                raise RuntimeError("an import is running or waiting for review: finish or cancel it first")
            keep = [i for i in items if chosen is None or i["id"] in set(chosen)]
            if not keep:
                raise AutoError("nothing ticked")
            d = self.deps_fn()
            if not d["ok"]:
                raise AutoError("; ".join(d["problems"]) + (" " + d["hint"] if d.get("hint") else ""))
            self.web.dismiss()
            self.run = {"id": uuid.uuid4().hex[:8], "playlist": playlist, "state": "running", "message": "", "created": time.time(), "updated": time.time(),
                        "items": [{**i, "state": "pending", "phase": "", "reason": "", "reasons": [], "links": [], "batches": [], "error": "", "imported": 0,
                                   "failed_tracks": []} for i in keep]}
            self._save()
        self._spawn()
        return self.status()

    def _spawn(self):
        self.stop.clear()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def resume(self):
        with self.lock:
            if self.active() or not self.run or self.run["state"] not in ("interrupted", "stopped", "cancelled"):
                raise RuntimeError("nothing to resume")
            if not any(i["state"] == "pending" for i in self.run["items"]):
                raise RuntimeError("nothing left to do")
            d = self.deps_fn()
            if not d["ok"]:
                raise AutoError("; ".join(d["problems"]) + (" " + d["hint"] if d.get("hint") else ""))
            self.run.update(state="running", message="")
            self._save()
        self._spawn()
        return self.status()

    def retry_failed(self):
        """Redo only the failed items (needs-you items stay for the user)."""
        with self.lock:
            if self.active() or not self.run or self.run["state"] == "running":
                raise RuntimeError("nothing to retry")
            bad = [i for i in self.run["items"] if i["state"] == "failed"]
            if not bad:
                raise RuntimeError("nothing failed")
            d = self.deps_fn()
            if not d["ok"]:
                raise AutoError("; ".join(d["problems"]) + (" " + d["hint"] if d.get("hint") else ""))
            for i in bad:
                i.update(state="pending", error="", phase="")
            self.run.update(state="running", message="")
            self._save()
        self._spawn()
        return self.status()

    def cancel(self):
        """Stop after the item in flight (it is not interrupted: a half-done download would be thrown away)."""
        with self.lock:
            if not self.run or self.run["state"] != "running":
                raise RuntimeError("nothing is running")
            self.stop.set()
            self.run["message"] = "stopping after the current item"
            self._save()
        return self.status()

    def dismiss(self):
        with self.lock:
            if self.active():
                raise RuntimeError("a run is going: stop it first")
            self.run = None
            self._save()
        return self.status()

    def undo(self):
        """Take everything this run filed out of the library again, with the importer's batch journal (one batch per filed item)."""
        with self.lock:
            if self.active() or not self.run or self.run["state"] == "running":
                raise RuntimeError("nothing to undo")
            todo = [(i, list(i["batches"])) for i in self.run["items"] if i["batches"]]
            if not todo:
                raise RuntimeError("this run filed nothing")
        n = 0
        for it, batches in todo:
            for b in reversed(batches):
                try:
                    n += len(importer.undo(self.web.root, b, journal=self.web.jk["journal"], apply_=True)[1])
                except ValueError:
                    pass
            self._item(it, batches=[], state="undone", imported=0)
        self._set(message=f"removed {n} file(s) from the library again")
        if self.web.on_change:
            self.web.on_change()
        return self.status()

    # ----- the loop
    @staticmethod
    def _nap(secs):
        if secs:
            time.sleep(secs)

    def _wait(self, secs):
        return not self.stop.wait(secs)             # False: asked to stop

    def _loop(self):
        streak = 0
        try:
            while True:
                with self.lock:
                    it = next((i for i in self.run["items"] if i["state"] == "pending"), None)
                if it is None:
                    return self._set(state="done", message="")
                if self.stop.is_set():
                    return self._set(state="cancelled", message="stopped by you; the items not started are still waiting (resume)")
                self._hint = ""
                self._item(it, state="working", phase="searching YouTube")
                try:
                    self._do(it)
                except Exception as e:                  # a bug in one item must not lose the others
                    self._item(it, state="failed", phase="", error=f"{type(e).__name__}: {e}")
                streak = streak + 1 if it["state"] == "failed" else 0
                hint = self._hint
                if hint or streak >= MAX_STREAK:
                    msg = ("yt-dlp looks broken: " + hint) if hint else f"{MAX_STREAK} items in a row failed: stopped so as not to hammer YouTube. Check the errors, then retry the failed ones."
                    return self._set(state="stopped", message=msg)
                if not self._wait(self.pause):
                    return self._set(state="cancelled", message="stopped by you; the items not started are still waiting (resume)")
        except Exception as e:
            self._set(state="stopped", message=f"{type(e).__name__}: {e}")

    @staticmethod
    def _length(artist, title):
        """MusicBrainz's length for the song, in seconds (the studio cut most recordings agree on), or None."""
        try:
            return ytsearch.consensus_length([r["length_ms"] / 1000 for r in mbz.search_recordings(artist, title, "", 15)
                                              if mbz.norm(r["title"]) == mbz.norm(title) and r["score"] >= 90 and r.get("length_ms")])
        except mbz.MbzError:
            return None

    def _links(self, res):
        return [{"url": c["url"], "title": c["title"], "uploader": c["uploader"], "confidence": c["confidence"], "kind": c["kind"],
                 "importable": c.get("importable", True), "reasons": c["reasons"][:4]} for c in res["candidates"][:LINKS]]

    def _needs(self, it, reason, res=None, reasons=(), release=""):
        self._item(it, state="needs_you", phase="", reason=reason, reasons=list(reasons), links=self._links(res) if res else it["links"], release=release)

    def _do(self, it):
        song = it["kind"] == "song"
        release = ""
        if song:
            target = ytsearch.recording(it["artist"], it["title"], self.lengther(it["artist"], it["title"]), it["album"])
        else:
            rel, _ = self.releaser(it["artist"], it["album"])
            if not rel:
                return self._needs(it, f"MusicBrainz has no release {it['album']!r} by {it['artist']!r}, so there is no track list to check a playlist against")
            release = rel["mbid"]
            target = ytsearch.release(rel["artist"], rel["title"], rel["tracks"])
        res = self.finder(target, 4)
        best = res["candidates"][0] if res["candidates"] else None
        if not best:
            fb = res.get("fallback") or {}
            return self._needs(it, fb.get("reason") or "no link found", res, release=release)
        if best["confidence"] != "high" or (not song and (best["kind"] != "playlist" or not best.get("importable", True))):
            why = ("the best link is only " + best["confidence"] + " confidence" if best["confidence"] != "high" else "the best match is not an importable playlist (one long video?)")
            return self._needs(it, why, res, best["reasons"], release)
        self._nap(self.pause)                           # polite: a pause between the search and the download (a stop request waits for the item to end)
        self._item(it, links=self._links(res), phase="downloading", release=release)
        with self.lock:
            if song:
                self.web.start_song(best["url"], it["artist"], it["title"], it["album"], "")
            else:
                self.web.start_album([best["url"]], it["artist"], it["album"], release)
        t = self._await()
        try:
            if t["state"] == "review":                  # not high after all: nothing is filed; the staged files go
                reasons = (t.get("plan") or {}).get("reasons") or []
                self.web.cancel()
                self._needs(it, "downloaded, but the import is not high confidence, so it was not filed", None, reasons, release)
            elif t["state"] == "done":
                bad = [x for x in ((t.get("plan") or {}).get("failed") or [])]
                batches = list(t.get("batches") or [])
                n = (t.get("result") or {}).get("done") or 0
                if bad:
                    self._item(it, state="failed", phase="", batches=batches, imported=n, failed_tracks=[x["title"] for x in bad],
                               error=f"{len(bad)} track(s) could not be downloaded: " + "; ".join(f"{x['title']} ({x['error']})" for x in bad[:3]))
                else:
                    self._item(it, state="imported", phase="", batches=batches, imported=n)
            else:                                       # failed / cancelled
                self._hint = t.get("hint") or ""
                self._item(it, state="failed", phase="", error=t.get("error") or "the import failed", batches=list(t.get("batches") or []))
        finally:
            try:
                self.web.dismiss()
            except RuntimeError:
                pass

    def _await(self):
        time.sleep(0.05)
        while True:
            t = self.web.status()
            if t.get("state") not in ("working", "idle"):
                self.web._settle()
                return self.web.status()
            time.sleep(0.2)


# ---------- command line ----------
def format_plan(p):
    its = p["items"]
    out = [f"{p['playlist']}: {len(its)} item(s) to import ({sum(i['kind'] == 'album' for i in its)} album(s), {sum(i['kind'] == 'song' for i in its)} song(s))"]
    for n, i in enumerate(its, 1):
        if i["kind"] == "album":
            out.append(f"  [x] {n:>3}. ALBUM  {i['artist']} — {i['album']}" + (f" ({i['year']})" if i["year"] else "") + f": {len(i['tracks'])} missing from this playlist ({', '.join(i['tracks'][:5])}{' …' if len(i['tracks']) > 5 else ''})"
                       + (f"; you own {i['owned_on_album']} more of it" if i.get("owned_on_album") else "") + "; every track of the release you do not own yet is imported")
        else:
            out.append(f"  [x] {n:>3}. song   {i['artist']} — {i['title']}" + (f"  [{i['album']}]" if i["album"] else ""))
    lo = p["left_out"]
    if lo["youtube"] or lo["compilation"]:
        out.append("left out: " + "; ".join(x for x in (f"{lo['youtube']} song(s) you already have as a YouTube copy" if lo["youtube"] else "",
                                                       f"{lo['compilation']} song(s) on compilations / soundtracks (pick those by hand)" if lo["compilation"] else "") if x))
    out.append("Only high-confidence matches are imported; everything else is reported as 'needs you' with its links.")
    return "\n".join(out)


def format_run(run):
    c = Auto.counts(run)
    out = [f"{run['playlist']}: {c['imported']} imported, {c['needs_you']} need you, {c['failed']} failed, {c['pending']} not done" + (f"  ({run['message']})" if run.get("message") else "")]
    name = lambda i: f"{i['artist']} — {i['title'] if i['kind'] == 'song' else i['album']}"
    for i in run["items"]:
        if i["state"] == "imported":
            out.append(f"  imported   {name(i)} ({i['imported']} file(s))")
        elif i["state"] == "needs_you":
            out.append(f"  NEEDS YOU  {name(i)}: {i['reason']}")
            out += [f"               - {r}" for r in i["reasons"][:4]]
            out += [f"               link [{l['confidence']}] {l['url']}  {l['title']}" for l in i["links"]]
        elif i["state"] == "failed":
            out.append(f"  FAILED     {name(i)}: {i['error']}")
    return "\n".join(out)


def cli(index, canon, root, args):
    """`rune yt-auto PLAYLIST [--dry-run] [--yes]`: the checklist, one confirmation, then the run with a text progress line per item."""
    import wanted, ytweb
    rep = wanted.report(index, canon)
    names = playlist_names(rep)
    pick = next((n for n in names if n.lower() == args.yt_auto.lower()), None) or next((n for n in names if args.yt_auto.lower() in n.lower()), None)
    if not pick:
        print(f"no playlist {args.yt_auto!r} with missing songs. Playlists: " + (", ".join(names) or "(none)"), file=sys.stderr)
        return 1
    p = plan_items(rep, pick)
    print(format_plan(p))
    if args.dry_run or not p["items"]:
        print("(dry run: nothing was downloaded or imported)" if args.dry_run else "")
        return 0
    if not args.yes and input(f"Import these {len(p['items'])} item(s) now, unattended? [y/N] ").strip().lower() not in ("y", "yes"):
        print("nothing was imported")
        return 0
    web = ytweb.Web(root, index, canon)
    auto = Auto(web)
    try:
        auto.start(pick, p["items"])
    except (AutoError, RuntimeError) as e:
        print(f"cannot start: {e}", file=sys.stderr)
        return 1
    last = ""
    try:
        while auto.active():
            s = auto.status()
            line = ", ".join(f"{k} {v}" for k, v in s["counts"].items() if v and k != "undone")
            cur = next((i for i in s["items"] if i["state"] == "working"), None)
            line += f" | now: {cur['artist']} — {cur.get('title') or cur['album']} ({cur['phase']})" if cur else ""
            if line != last:
                print(line, flush=True)
                last = line
            time.sleep(2)
    except KeyboardInterrupt:
        auto.cancel()
        print("stopping after the current item …")
        while auto.active():
            time.sleep(1)
    print(format_run(auto.status()))
    return 0
