"""Glue between the web page and the YouTube import modules (#105, part of the YouTube import #107). No logic of its own about tags,
matching or filing: that stays in ytimport (a song), ytalbum (an album), mbz, ownership. This module only

  * runs one import at a time on a background thread, so no request blocks on a download (downloads are ytfetch.Job runs, one video at a time),
  * keeps the plan between requests, so the page can review, correct (release, tags, track mapping, mix choice) and re-plan without downloading again,
  * turns plans into plain JSON for the page and answers its lookups (identity -> MusicBrainz releases, artist search, discography, tracks + ownership).

Flow of a task (Web.task, polled with Web.status()):
  working  -> downloading / listing / filing         (phase says which; `fetch` is the live ytfetch job: current video and progress)
  review   -> low-confidence match: the plan is shown; change it (replan) then confirm(), or cancel()
  done     -> filed (result has the importer batch, which undo() takes out again); an album may also list failed tracks: retry() redoes only those
  failed   -> nothing could be fetched / planned (error + hint); retry() runs it again
  cancelled
A clean high-confidence match goes straight from working to done. Nothing is ever filed without the page having asked for it: the user picks and
confirms the link; there is no auto-import of a suggestion. Local personal use; no personal details are sent anywhere (yt-dlp and mbz are generic).
"""
import json, threading, time, uuid
from pathlib import Path

import importer, mbz, ownership, tagwrite, ytalbum, ytfetch, ytimport
from ytimport import YtImportError

ERRORS = (YtImportError, ytfetch.FetchError, mbz.MbzError)


def _safe(plan):
    return json.loads(json.dumps(plan, default=str))


class Web:
    def __init__(self, root, index=None, canon=None, on_change=None, *, fetcher=None, lister=None, resolver=None, releaser=None, cover_fetcher=None,
                 journal=importer.JOURNAL, tag_journal=tagwrite.JOURNAL, staging=None):
        self.root = Path(root)
        self.index, self.canon = index if index is not None else {}, canon if canon is not None else {}
        self.on_change = on_change              # callable(): the library changed (file or undo): the server rescans and refreshes the to-buy report
        self.fetch_fn, self.lister, self.resolver, self.releaser, self.cover_fetcher = fetcher, lister, resolver, releaser, cover_fetcher
        self.jk = {"journal": journal, "tag_journal": tag_journal}
        self.staging = staging
        self.lock = threading.RLock()
        self.task = None                        # the public dict; private state lives in self._p
        self._p = {}
        self.thread = None
        self.cancelled = threading.Event()
        self.job = None                         # the ytfetch.Job being run right now (its status is part of ours)

    # ---------- lookups for the panels (quick, read-only) ----------
    def resolve_song(self, artist, title, album=""):
        """The song's identity -> MusicBrainz release candidates (default first), for the release picker."""
        if not artist.strip() or not title.strip():
            raise YtImportError("need the artist and the title")
        cands = (self.resolver or mbz.resolve)(artist, title, album or None)
        return {"candidates": [ytimport._summary(c) for c in cands], "release": cands[0]["mbid"] if cands else ""}

    def resolve_album(self, artist, album, release=None):
        rel, cands = (self.releaser or ytalbum.find_release)(artist, album, 0, release or None)
        return {"candidates": cands, "release": (rel or {}).get("mbid", ""),
                "tracks": [{"disc": t["disc"], "number": t["number"], "title": t["title"], "length_ms": t.get("length_ms")} for t in (rel or {}).get("tracks", [])]}

    def library(self):
        return ownership.Library(self.index, self.canon)

    def artists(self, name):
        return {"artists": mbz.search_artists(name)}

    def discography(self, artist_mbid, name, types=None):
        entries = mbz.discography(artist_mbid, types)
        return {"albums": ownership.mark_discography(entries, name, self.library())}

    def release_tracks(self, rg_mbid, release=None):
        """A release group's pressings (picker) and the tracks of the chosen one (default: earliest official), each with ownership."""
        pressings = mbz.group_releases(rg_mbid)
        pick = release or (pressings[0]["mbid"] if pressings else "")
        rel = mbz.lookup_release(pick) if pick else None
        if not rel:
            raise YtImportError("MusicBrainz has no release for this album")
        rel = ownership.mark_release(rel, self.library())
        return {"pressings": pressings, "release": {k: rel[k] for k in ("mbid", "title", "artist", "year", "tracks", "disc_total", "track_total", "ownership", "rg_mbid") if k in rel}}

    # ---------- fetching (a ytfetch.Job per video, on our thread) ----------
    def _fetch(self, url, root=None):
        if self.fetch_fn:
            return self.fetch_fn(url, root)
        if self.cancelled.is_set():
            raise ytfetch.FetchError("cancelled", "cancelled")
        job = ytfetch.Job.create(Path(root or self.staging or ytfetch.STAGING), url)
        self.job = job
        if self.cancelled.is_set():
            job.cancel.set()
        got = list(job.run())
        if not got:
            failed = job.status()["failed"]
            kind = "cancelled" if job.cancel.is_set() else (failed[0].get("kind", "unknown") if failed else "unknown")
            msg = "cancelled" if kind == "cancelled" else ((failed[0].get("error") if failed else "") or job.data.get("error") or "nothing was downloaded")
            raise ytfetch.FetchError(kind, msg)
        return got

    # ---------- task bookkeeping ----------
    def _known(self):
        return importer.Known(self.index, self.canon, self.root)

    def _set(self, **kw):
        with self.lock:
            self.task.update(kw, updated=time.time())

    def _settle(self):
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(1)             # the worker sets the final state a moment before it exits

    def _busy(self):
        return bool(self.thread and self.thread.is_alive())

    def _begin(self, kind, args):
        with self.lock:
            if self._busy() or (self.task and self.task["state"] == "working"):
                raise RuntimeError("an import is already running")
            self.discard_quietly()
            self.cancelled.clear()
            self.job = None
            self.task = {"id": uuid.uuid4().hex[:8], "kind": kind, "state": "working", "phase": "starting", "args": args, "plan": None, "result": None,
                         "batches": [], "error": "", "hint": "", "created": time.time(), "updated": time.time(), "progress": {}}
            self._p = {"staged": None}

    def _spawn(self, fn):
        def run():
            try:
                fn()
            except ERRORS as e:
                self._set(state="failed", phase="", error=str(e), hint=self._hint(e))
            except Exception as e:            # a bug must show on the page, not hang it in "working"
                self._set(state="failed", phase="", error=f"{type(e).__name__}: {e}")
            finally:
                self.job = None
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    @staticmethod
    def _hint(e):
        if isinstance(e, ytfetch.FetchError) and e.kind in ytfetch.SUSPECT_BROKEN:
            import shutil
            return ytfetch.UPDATE_HINT if shutil.which(ytfetch.JSRUNTIME) else ytfetch.JS_HINT
        return ""

    def discard_quietly(self):
        """Drop what an unfinished task left in staging (a review the page walked away from)."""
        p, t = self._p, self.task
        if not t or t["state"] not in ("review", "failed", "cancelled"):
            return
        try:
            if t["kind"] == "song" and p.get("plan"):
                ytimport.discard(p["plan"])
            elif t["kind"] == "album" and p.get("plan"):
                ytalbum.discard_album(p["plan"])
        except OSError:
            pass

    # ---------- starting ----------
    def start_song(self, url, artist, title, album="", release="", edits=None):
        self._begin("song", {"url": url, "artist": artist, "title": title, "album": album, "release": release, "edits": edits or {}})
        self._spawn(lambda: self._song(download=True))
        return self.status()

    def start_album(self, urls, artist, album, release="", mapping=None, kind=None):
        self._begin("album", {"urls": urls, "artist": artist, "album": album, "release": release, "mapping": mapping or {}, "kind": kind})
        self._spawn(lambda: self._album(list_first=True))
        return self.status()

    # ---------- song ----------
    def _prep_song(self):
        a, p = self.task["args"], self._p
        fetch = (lambda u, r=None: p["staged"]) if p["staged"] else self._fetch
        plan = ytimport.prepare(a["url"], a["artist"], a["title"], a["album"] or None, a["release"] or None, a["edits"] or None, root=self.root,
                                known=self._known(), fetcher=fetch, resolver=self.resolver, cover_fetcher=self.cover_fetcher, staging=self.staging)
        p["staged"] = [ytfetch.Staged(plan["staged"], plan["info"])]
        p["plan"] = plan
        return plan

    def _song(self, download):
        self._set(phase="downloading" if download and not self._p["staged"] else "matching")
        plan = self._prep_song()
        if self.cancelled.is_set():
            ytimport.discard(plan)
            return self._set(state="cancelled", phase="")
        if plan["confidence"] == "high":
            return self._file_song()
        self._set(state="review", phase="", plan=self._view_song(plan))

    def _file_song(self):
        plan = self._p["plan"]
        self._set(state="working", phase="filing")
        res = ytimport.apply_plan(plan, self.root, **self.jk)
        self._finish(res, plan=self._view_song(plan))

    def _finish(self, res, plan=None, failed=None):
        batches = self.task["batches"] + ([res["batch"]] if res.get("batch") else [])
        ok = bool(res.get("done"))
        err = "; ".join(e["error"] for e in res.get("errors", []))
        if ok and self.on_change:
            self.on_change()
        self._set(state="done" if ok or failed else "failed", phase="", result=_safe(res), batches=batches, plan=plan or self.task["plan"],
                  error="" if ok or failed else (err or "nothing was filed"))

    @staticmethod
    def _view_song(plan):
        keep = ("url", "identity", "confidence", "reasons", "candidates", "release", "matched", "tags", "extras", "dest", "exists", "duration")
        return {**{k: plan[k] for k in keep}, "video": {k: plan["info"].get(k) for k in ("title", "uploader", "duration", "webpage_url")},
                "cover": bool(plan.get("cover")), "editable": list(ytimport.EDITABLE)}

    # ---------- album ----------
    def _prep_album(self, list_first):
        a, p = self.task["args"], self._p
        old = p.get("plan")
        videos = old["videos"] if old else None
        rel_kw = {}
        if self.releaser:
            rel_kw["releaser"] = self.releaser
        plan = ytalbum.prepare_album(a["urls"], a["artist"], a["album"], a["release"] or None, a["mapping"] or None, a["kind"], root=self.root,
                                     known=self._known(), videos=videos, lister=self.lister, staging=self.staging, **rel_kw)
        if old:                                               # downloads already made stay attached to their video (re-plan after a mapping change)
            for r in plan["tracks"]:
                prev = next((o for o in old["tracks"] if o["state"] == "done" and o["video"] and r["video"] and o["video"]["id"] == r["video"]["id"]
                             and o["index"] == r["index"]), None)
                if prev and r["state"] == "pending":
                    r.update(state="done", staged=prev["staged"], dest=prev["dest"], diff=prev["diff"])
            plan["staging"] = old["staging"]
            plan["cover"] = old.get("cover", "")
            ytalbum._assess(plan)
        p["plan"] = plan
        return plan

    def _album(self, list_first=False):
        self._set(phase="listing")
        plan = self._prep_album(list_first)
        if self.cancelled.is_set():
            return self._set(state="cancelled", phase="")
        self._set(plan=self._view_album(plan))
        if not plan["matched"] or plan["confidence"] != "high":
            return self._set(state="review", phase="")
        self._go_album(auto=True)

    def _go_album(self, auto):
        """Download what the plan will file, then file it. auto: a download that disagrees with MusicBrainz stops for review."""
        plan = self._p["plan"]
        self._set(state="working", phase="downloading")
        if plan["kind"] == "songs":
            return self._songs_kind(plan)
        total = sum(r["state"] in ("pending", "failed") for r in plan["tracks"])

        def prog(n, of, row):
            self._set(progress={"n": n, "of": of, "title": row["title"]}, plan=self._view_album(plan))
        ytalbum.download_album(plan, fetcher=self._fetch, cover_fetcher=self.cover_fetcher, progress=prog if total else None)
        if self.cancelled.is_set():
            ytalbum.discard_album(plan)
            return self._set(state="cancelled", phase="", plan=self._view_album(plan))
        if auto and plan["confidence"] != "high":
            return self._set(state="review", phase="", plan=self._view_album(plan))
        self._set(phase="filing")
        res = ytalbum.apply_album(plan, self.root, **self.jk)
        self._finish(res, plan=self._view_album(plan), failed=bool(plan["failed"]))

    def _songs_kind(self, plan):
        res = ytalbum._import_songs(plan, self.root, True, self._fetch, self.jk["journal"], self.jk["tag_journal"], self._known())
        batches = [o["result"]["batch"] for o in res["songs"] if o["result"] and o["result"].get("batch")]
        errs = [e for o in res["songs"] if o["result"] for e in o["result"]["errors"]]
        self._set(batches=batches)
        self._finish({"done": res["done"], "errors": errs, "songs": _safe(res["songs"]), "batch": "", "dest": ""}, plan=self._view_album(plan))

    @staticmethod
    def _view_album(plan):
        vid = lambda v: v and {k: v.get(k) for k in ("pos", "id", "url", "title", "uploader", "duration")}
        return {"identity": plan["identity"], "kind": plan["kind"], "kind_chosen": plan["kind_chosen"], "mix": plan["mix"], "release": plan["release"],
                "candidates": plan["candidates"], "matched": plan["matched"], "confidence": plan["confidence"], "reasons": plan.get("reasons", []),
                "notes": plan.get("notes", []), "counts": plan.get("counts", {}), "album": plan.get("album", {}), "mapping": plan["mapping"],
                "videos": [vid(v) for v in plan["videos"]], "failed": plan.get("failed", []),
                "extras": [{"pos": e["pos"], "title": e["title"], "duration": e.get("duration"), "why": e["why"], "left_out": e["left_out"]} for e in plan["extras"]],
                "tracks": [{"index": r["index"], "ref": r["ref"], "title": r["title"], "length_ms": r["length_ms"], "status": r["status"], "state": r["state"],
                            "diff": r["diff"], "error": r["error"], "kind": r["kind"], "video": vid(r["video"]), "dest": r["dest"],
                            "owned": bool(r["owned"]) and {"youtube": r["owned"]["youtube"]}} for r in plan["tracks"]]}

    # ---------- the page's actions on the running / reviewed task ----------
    def replan(self, release=None, edits=None, mapping=None, kind=None):
        """Review step: change the release, a song's tags, an album's track mapping or its mix choice. Re-plans from what is staged / listed:
        nothing is downloaded again (a song) or listed again (an album)."""
        with self.lock:
            t = self.task
            if not t or t["state"] != "review":
                raise RuntimeError("nothing is waiting for review")
            a = t["args"]
            if release is not None:
                a["release"] = release
            if t["kind"] == "song":
                if edits is not None:
                    a["edits"] = {k: v for k, v in edits.items() if str(v).strip()}
            else:
                if mapping is not None:
                    a["mapping"] = mapping
                if kind is not None:
                    a["kind"] = kind or None
            t["state"], t["phase"] = "working", "matching"
        if t["kind"] == "song":
            self._spawn(lambda: self._replan_song())
        else:
            self._spawn(lambda: self._replan_album())
        return self.status()

    def _replan_song(self):
        plan = self._prep_song()
        self._set(state="review", phase="", plan=self._view_song(plan))      # a re-planned review is never filed behind the user's back

    def _replan_album(self):
        plan = self._prep_album(False)
        self._set(state="review", phase="", plan=self._view_album(plan))

    def confirm(self):
        """Review step: file it as shown (the user has seen the reasons)."""
        with self.lock:
            t = self.task
            if not t or t["state"] != "review":
                raise RuntimeError("nothing is waiting for review")
            if t["kind"] == "album" and not self._p["plan"]["matched"]:
                raise YtImportError("MusicBrainz has no such release: pick another release or fix the album name first")
            t["state"], t["phase"] = "working", "filing"
        self._spawn(self._file_song if t["kind"] == "song" else lambda: self._go_album(auto=False))
        return self.status()

    def retry(self):
        """Redo only what failed: an album's failed tracks (then file them as a second batch), or a failed song/listing from the start."""
        self._settle()
        with self.lock:
            t = self.task
            if not t or self._busy() or t["state"] not in ("done", "failed", "cancelled"):
                raise RuntimeError("nothing to retry")
            plan = self._p.get("plan")
            self.cancelled.clear()
            t.update(state="working", phase="downloading", error="", hint="")
        if t["kind"] == "album" and plan and plan.get("matched") and plan["kind"] != "songs":
            for r in plan["tracks"]:
                if r["state"] == "failed":
                    r["state"] = "pending"
            self._spawn(lambda: self._go_album(auto=False))
        elif t["kind"] == "album":
            self._spawn(lambda: self._album(list_first=True))
        else:
            self._spawn(lambda: self._song(download=True))
        return self.status()

    def cancel(self):
        self.cancelled.set()
        if self.job:
            self.job.cancel.set()
        with self.lock:
            t = self.task
            if t and t["state"] == "review":
                self.discard_quietly()
                t["state"], t["phase"] = "cancelled", ""
        return self.status()

    def dismiss(self):
        """Clear a finished / failed / cancelled / reviewed task (discarding its staged files)."""
        self._settle()
        with self.lock:
            if self._busy():
                raise RuntimeError("an import is running: cancel it first")
            self.discard_quietly()
            self.task, self._p = None, {}
        return self.status()

    def undo(self):
        """Take the batch(es) of this task out of the library again (importer.undo: copies deleted, tags with them)."""
        with self.lock:
            t = self.task
            if not t or not t["batches"] or t["state"] not in ("done", "failed"):
                raise RuntimeError("nothing to undo")
            batches = list(t["batches"])
        undone = 0
        for b in reversed(batches):
            try:
                undone += len(importer.undo(self.root, b, journal=self.jk["journal"], apply_=True)[1])
            except ValueError:
                pass
        self._set(batches=[], undone=True, state="undone", result={**(t["result"] or {}), "undone": undone})
        if self.on_change:
            self.on_change()
        return self.status()

    # ---------- status for the poll ----------
    def status(self):
        with self.lock:
            if not self.task:
                return {"state": "idle"}
            t = json.loads(json.dumps({k: v for k, v in self.task.items() if k != "args"}, default=str))
            t["args"] = {k: v for k, v in self.task["args"].items()}
        job = self.job
        t["fetch"] = job.status() if job else None
        return t
