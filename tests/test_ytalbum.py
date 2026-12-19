"""rune-sync album YouTube import (#104): yt-dlp and MusicBrainz are stubbed (fixtures only, no network)."""
import json, shutil, subprocess, sys, urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import importer, mbz, tagwrite, ytalbum, ytfetch, ytimport  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg to make test audio")
FX = Path(__file__).resolve().parent / "fixtures" / "mbz"
PL = "https://www.youtube.com/playlist?list=PLokc"
OKC = ["Airbag", "Paranoid Android", "Subterranean Homesick Alien", "Exit Music (For a Film)", "Let Down", "Karma Police",
       "Fitter Happier", "Electioneering", "Climbing Up the Walls", "No Surprises", "Lucky", "The Tourist"]
LEN = {i: 199 + i for i in range(1, 13)}        # fixture track i is 199+i seconds long
BASE = {}


@pytest.fixture
def net(tmp_path, monkeypatch):
    monkeypatch.setattr(mbz, "CACHE_DIR", tmp_path / "mbzcache")
    monkeypatch.setattr(mbz, "_sleep", lambda s: None)
    routes = {"release/rel-okc": "release-okc.json", "release": "search-release-okc.json", "recording": "search-recording-karma-police.json"}

    def http(url, accept="application/json", timeout=30):
        if url.startswith(mbz.CAA):
            return b"\xff\xd8JPEGDATA" if "/release/rel-okc/" in url else None
        path = urllib.parse.urlparse(url).path.split("/ws/2/")[1]
        return (FX / routes[path]).read_bytes() if path in routes else None
    monkeypatch.setattr(mbz, "_http", http)


def vid(n, dur=None, uploader="Radiohead", title=None):
    return {"id": f"v{n:02d}", "url": f"https://www.youtube.com/watch?v=v{n:02d}", "title": title or f"VIDEO {n} (Official Audio) HD",
            "index": n, "duration": LEN[n] if dur is None else dur, "uploader": uploader}


def lister(entries):
    return lambda url: {"title": "playlist", "entries": [dict(e) for e in entries]}


def fetcher(tmp_path, durs=None, fail=()):
    """Stub of the fetch layer: one tiny m4a per video id; ids in `fail` raise like a removed video."""
    got = []

    def fetch(url, root=None):
        vid_id = url.rsplit("=", 1)[1]
        got.append(vid_id)
        if vid_id in fail:
            raise ytfetch.FetchError("removed", "Video unavailable")
        d = tmp_path / "staging" / vid_id
        d.mkdir(parents=True, exist_ok=True)
        p = d / (vid_id + ".m4a")
        if "m4a" not in BASE:
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3", "-c:a", "aac", str(tmp_path / "base.m4a")], check=True)
            BASE["m4a"] = (tmp_path / "base.m4a").read_bytes()
        p.write_bytes(BASE["m4a"])
        return [ytfetch.Staged(str(p), {"id": vid_id, "title": "x", "uploader": "x", "duration": (durs or {}).get(vid_id, LEN.get(int(vid_id[1:]))), "webpage_url": url})]
    fetch.got = got
    return fetch


def run(tmp_path, entries, apply="auto", fetch=None, **kw):
    lib = tmp_path / "lib"
    fetch = fetch or fetcher(tmp_path)
    plan, res = ytalbum.import_album(PL, "Radiohead", "OK Computer", root=lib, apply=apply, lister=lister(entries), fetcher=fetch,
                                     journal=tmp_path / "ij.jsonl", tag_journal=tmp_path / "tj.jsonl", staging=tmp_path / "staging", **kw)
    return lib, plan, res, fetch


def x(lib, rel, name):
    return tagwrite.read_extra(lib / rel, name)


def full():
    return [vid(n) for n in range(1, 13)]


# ---------- the pure alignment ----------
def test_match_extra_intro_and_missing_track_do_not_shift_numbers():
    tracks = [{"length_ms": (199 + i) * 1000} for i in range(1, 13)]
    intro = [{"duration": 30}] + [{"duration": 199 + i} for i in range(1, 13)]
    pairs, _ = ytalbum.match(intro, tracks)
    assert pairs == {i: i + 1 for i in range(12)}
    gap = [{"duration": 199 + i} for i in range(1, 13) if i != 5]
    pairs, _ = ytalbum.match(gap, tracks)
    assert 4 not in pairs and pairs[5] == 4 and pairs[11] == 10 and len(pairs) == 11
    # no durations at all: order alone
    pairs, _ = ytalbum.match([{}] * 12, tracks)
    assert pairs == {i: i for i in range(12)}


def test_mapping_parsing_errors(net, tmp_path):
    v, t = full(), [{"disc": 1, "number": n, "title": str(n)} for n in range(1, 13)]
    vids = [{"pos": i + 1, "id": e["id"]} for i, e in enumerate(v)]
    assert ytalbum.parse_mapping({"1": "skip", "v03": "5", "2": "1-4"}, vids, t) == {0: None, 2: 4, 1: 3}
    for bad in ({"99": "1"}, {"1": "99"}, {"1": "x"}, {"1": "2", "2": "2"}):
        with pytest.raises(ytimport.YtImportError):
            ytalbum.parse_mapping(bad, vids, t)


# ---------- clean album ----------
def test_clean_playlist_imports_with_numbers_cover_and_tags(net, tmp_path):
    lib, plan, res, f = run(tmp_path, full())
    assert plan["confidence"] == "high" and plan["reasons"] == [] and plan["release"] == "rel-okc"
    assert res["done"] == 12 and not res["errors"] and not res["failed"] and res["cover"]
    for i, title in enumerate(OKC, 1):
        rel = f"Radiohead/OK Computer/{i:02d} {importer.safe(title)}.m4a"
        t = tagwrite.read_tags(lib / rel)
        assert t["title"] == [title] and t["track"][0].split("/")[0] == str(i) and t["album"] == ["OK Computer"] and t["albumartist"] == ["Radiohead"]
        assert x(lib, rel, "SOURCE") == ["youtube"] and x(lib, rel, "SOURCE_URL") == [f"https://www.youtube.com/watch?v=v{i:02d}"]
        assert x(lib, rel, "MUSICBRAINZ_ALBUMID") == ["rel-okc"] and x(lib, rel, "MUSICBRAINZ_TRACKID")
        assert "VIDEO" not in json.dumps(t)                               # never the video title
    assert [p.name for p in (lib / "Radiohead/OK Computer").glob("cover.*")] == ["cover.jpg"]
    assert (lib / "Radiohead/OK Computer/cover.jpg").read_bytes().endswith(b"JPEGDATA")
    assert not any((tmp_path / "staging").rglob("*.m4a")) and not Path(plan["staging"]).exists()      # staging cleaned


def test_journal_is_one_batch_and_undoes_as_one(net, tmp_path):
    lib, plan, res, _ = run(tmp_path, full())
    ij = [json.loads(l) for l in (tmp_path / "ij.jsonl").read_text().splitlines()]
    assert len(ij) == 12 and {r["batch"] for r in ij} == {res["batch"]} and {r["status"] for r in ij} == {"copied"}
    assert {r["batch"] for r in tagwrite.read_journal(tmp_path / "tj.jsonl")} == {res["batch"]}
    b, out = importer.undo(lib, "last", journal=tmp_path / "ij.jsonl", apply_=True)
    assert b == res["batch"] and len(out) == 12 and all(o[1] == "removed from library" for o in out)
    assert not list((lib / "Radiohead/OK Computer").glob("*.m4a"))


def test_multi_disc_gets_disc_numbers_and_cd_folders(net, tmp_path):
    def trk(d, n, title):
        return {"disc": d, "disc_title": "", "number": n, "label": str(n), "title": title, "artist": "Band", "length_ms": 100000 + n * 1000,
                "recording_mbid": f"rec{d}{n}", "track_mbid": f"trk{d}{n}"}
    rel = {"mbid": "rel-2cd", "title": "Double", "artist": "Band", "year": "2001", "rg_mbid": "rg-2cd", "artist_mbids": ["a1"], "disc_total": 2,
           "tracks": [trk(1, 1, "One"), trk(1, 2, "Two"), trk(2, 1, "Three"), trk(2, 2, "Four")], "track_total": 4, "has_front": False}
    ents = [{"id": f"v{n:02d}", "url": f"https://www.youtube.com/watch?v=v{n:02d}", "title": "t", "index": n, "uploader": "Band",
             "duration": 100 + [1, 2, 1, 2][n - 1]} for n in range(1, 5)]
    lib = tmp_path / "lib"
    plan, res = ytalbum.import_album(PL, "Band", "Double", root=lib, lister=lister(ents), releaser=lambda *a: (rel, [ytalbum._brief(rel)]),
                                     fetcher=fetcher(tmp_path, durs={f"v{n:02d}": 100 + [1, 2, 1, 2][n - 1] for n in range(1, 5)}),
                                     journal=tmp_path / "ij.jsonl", tag_journal=tmp_path / "tj.jsonl", staging=tmp_path / "staging")
    assert res["done"] == 4, (plan["reasons"], res)
    assert sorted(r["dest"] for r in plan["tracks"]) == ["Band/Double/CD 01/01 One.m4a", "Band/Double/CD 01/02 Two.m4a",
                                                          "Band/Double/CD 02/01 Three.m4a", "Band/Double/CD 02/02 Four.m4a"]
    t = tagwrite.read_tags(lib / "Band/Double/CD 02/01 Three.m4a")
    assert t["disc"][0].split("/")[0] == "2" and t["track"][0].split("/")[0] == "1"


# ---------- mismatches are flagged, never mis-numbered ----------
def test_extra_intro_video_is_flagged_and_numbers_stay_right(net, tmp_path):
    ents = [dict(vid(1), id="intro", url="https://www.youtube.com/watch?v=intro", duration=30, title="Album trailer")] + [
        dict(vid(n), index=n + 1) for n in range(1, 13)]
    fetch = fetcher(tmp_path, durs={"intro": 30})
    lib, plan, res, f = run(tmp_path, ents, fetch=fetch)
    assert plan["confidence"] == "review" and res is None and f.got == []                   # stopped before downloading anything
    assert "extra video 1" in plan["reasons"][0] and "intro" in plan["reasons"][0] and [e["id"] for e in plan["extras"]] == ["intro"]
    assert [r["video"]["id"] for r in plan["tracks"]] == [f"v{n:02d}" for n in range(1, 13)]
    lib, plan, res, f = run(tmp_path, ents, apply=True, fetch=fetch)                          # reviewed: file what matches
    assert res["done"] == 12 and "intro" not in f.got
    assert tagwrite.read_tags(lib / "Radiohead/OK Computer/01 Airbag.m4a")["title"] == ["Airbag"]
    assert not (lib / "Radiohead/OK Computer/13 Trailer.m4a").exists()


def test_leaving_the_intro_out_with_a_mapping_makes_it_clean(net, tmp_path):
    ents = [dict(vid(1), id="intro", url="https://www.youtube.com/watch?v=intro", duration=30)] + [dict(vid(n), index=n + 1) for n in range(1, 13)]
    lib, plan, res, _ = run(tmp_path, ents, mapping={"1": "skip"}, fetch=fetcher(tmp_path, durs={"intro": 30}))
    assert plan["confidence"] == "high" and res["done"] == 12 and plan["extras"][0]["left_out"]


def test_missing_video_is_flagged_not_shifted(net, tmp_path):
    ents = [vid(n) for n in range(1, 13) if n != 5]
    lib, plan, res, f = run(tmp_path, ents)
    assert plan["confidence"] == "review" and res is None
    assert any("track 5 'Let Down' has no video" in r for r in plan["reasons"])
    lib, plan, res, f = run(tmp_path, ents, apply=True)
    assert res["done"] == 11 and not (lib / "Radiohead/OK Computer/05 Let Down.m4a").exists()
    assert tagwrite.read_tags(lib / "Radiohead/OK Computer/06 Karma Police.m4a")["track"][0].split("/")[0] == "6"
    assert tagwrite.read_tags(lib / "Radiohead/OK Computer/12 The Tourist.m4a")["title"] == ["The Tourist"]


def test_explicit_mapping_overrides_order(net, tmp_path):
    ents = full()
    ents[2], ents[3] = ents[3], ents[2]                      # the playlist has tracks 3 and 4 swapped, with durations that point the right way
    ents[2]["duration"], ents[3]["duration"] = None, None    # ...but the listing has no duration for them
    plan = ytalbum.prepare_album(PL, "Radiohead", "OK Computer", lister=lister(ents))
    assert [r["video"]["id"] for r in plan["tracks"][2:4]] == ["v04", "v03"]          # order alone puts the swapped videos on the wrong tracks...
    plan = ytalbum.prepare_album(PL, "Radiohead", "OK Computer", lister=lister(ents), mapping={"3": "4", "v03": "3"})   # ...so the caller says which is which
    assert plan["tracks"][3]["video"]["id"] == "v04" and plan["tracks"][2]["video"]["id"] == "v03"


def test_duration_mismatch_after_download_stops_for_review(net, tmp_path):
    ents = [dict(e, duration=None) for e in full()]            # the listing carries no durations: matched by order only
    fetch = fetcher(tmp_path, durs={"v06": 540})                # the real download of track 6 is a 9-minute upload
    lib, plan, res, f = run(tmp_path, ents, fetch=fetch)
    assert plan["confidence"] == "review" and res is None and not lib.exists()
    assert any("duration off for track 6" in r for r in plan["reasons"])
    assert plan["tracks"][5]["state"] == "done" and Path(plan["tracks"][5]["staged"]).exists()      # kept for apply_album after review
    res = ytalbum.apply_album(plan, lib, journal=tmp_path / "ij.jsonl", tag_journal=tmp_path / "tj.jsonl")
    assert res["done"] == 12


# ---------- mixes ----------
def test_mix_is_detected_and_asks_which_way(net, tmp_path):
    ents = [dict(vid(n), uploader=("A Channel", "B Channel", "C Channel")[n % 3]) for n in range(1, 13)]
    plan = ytalbum.prepare_album(PL, "Radiohead", "OK Computer", lister=lister(ents))
    assert plan["mix"] and plan["confidence"] == "review" and any("looks like a mix" in r for r in plan["reasons"])
    assert plan["kind"] == "album"
    assert ytalbum.prepare_album(PL, "Radiohead", "OK Computer", kind="album", lister=lister(ents))["confidence"] == "high"      # the caller chose
    va = ytalbum.prepare_album(PL, "Radiohead", "OK Computer", kind="various", lister=lister(ents))
    assert va["tracks"][0]["dest"] == "Various Artists/OK Computer/01 Airbag.m4a" and va["tracks"][0]["tags"]["albumartist"] == "Various Artists"
    with pytest.raises(ytimport.YtImportError):
        ytalbum.prepare_album(PL, "Radiohead", "OK Computer", kind="nope", lister=lister(ents))


def test_one_uploader_and_topic_channel_is_not_a_mix(net, tmp_path):
    ents = [dict(vid(n), uploader="Radiohead - Topic" if n % 2 else "RadioheadVEVO") for n in range(1, 13)]
    assert ytalbum.prepare_album(PL, "Radiohead", "OK Computer", lister=lister(ents))["mix"] == []


def test_title_prefixes_naming_different_artists_look_like_a_mix(net, tmp_path):
    names = ["Pulp", "Blur", "Suede", "Oasis"]
    ents = [dict(vid(n), title=f"{names[n % 4]} - Song {n}") for n in range(1, 13)]
    assert any("different artists" in m for m in ytalbum.prepare_album(PL, "Radiohead", "OK Computer", lister=lister(ents))["mix"])


def test_songs_kind_imports_each_track_on_its_own(net, tmp_path):
    lib, plan, res, _ = run(tmp_path, [vid(6)], apply=True, kind="songs")             # one video: Karma Police by duration
    assert plan["tracks"][5]["video"]["id"] == "v06" and res["done"] == 1
    assert (lib / "Radiohead/OK Computer/06 Karma Police.m4a").is_file()


# ---------- the library already holds some of it ----------
def make_plain(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=0.3", "-c:a", "aac", str(path)], check=True)


def test_owned_tracks_are_skipped_and_youtube_copies_reported(net, tmp_path):
    lib = tmp_path / "lib"
    make_plain(lib / "Radiohead/OK Computer/01 Airbag.m4a")                           # bought: no marker
    lib2, plan, res, f = run(tmp_path, full(), apply=True)                            # everything else comes from YouTube...
    assert "v01" not in f.got and res["done"] == 11 and not (tmp_path / "ij.jsonl").read_text().count("01 Airbag")
    assert plan["tracks"][0]["status"] == "owned" and plan["counts"]["owned"] == 1
    # a second run: all 12 are present (11 as YouTube copies): nothing to download, nothing mis-reported
    plan2, res2 = ytalbum.import_album(PL, "Radiohead", "OK Computer", root=lib, lister=lister(full()), fetcher=fetcher(tmp_path),
                                       journal=tmp_path / "ij.jsonl", tag_journal=tmp_path / "tj.jsonl", staging=tmp_path / "staging")
    assert plan2["counts"]["owned"] == 1 and plan2["counts"]["owned_youtube"] == 11 and plan2["counts"]["new"] == 0
    assert res2["done"] == 0 and res2["batch"] == "" and sum(o["youtube"] for o in res2["owned"]) == 11
    assert "11 only as a YouTube copy" in ytalbum.format_plan(plan2)


def test_owned_by_the_index_alone_counts_too(net, tmp_path):
    index = {f"Radiohead/OK Computer/{i:02d} {t}.flac": {"tags": {"title": t}} for i, t in enumerate(OKC[:3], 1)}
    known = importer.Known(index)
    plan = ytalbum.prepare_album(PL, "Radiohead", "OK Computer", lister=lister(full()), known=known)
    assert [r["status"] for r in plan["tracks"][:4]] == ["owned"] * 3 + ["new"]


# ---------- failures ----------
def test_partial_failure_files_the_rest_reports_the_failure_and_retry_gets_it(net, tmp_path):
    lib, plan, res, f = run(tmp_path, full(), fetch=fetcher(tmp_path, fail={"v04"}))
    assert plan["confidence"] == "high" and res["done"] == 11 and len(res["failed"]) == 1
    fl = res["failed"][0]
    assert fl["ref"] == "4" and fl["title"] == "Exit Music (For a Film)" and fl["kind"] == "removed" and "unavailable" in fl["error"]
    assert not (lib / "Radiohead/OK Computer/04 Exit Music (For a Film).m4a").exists()
    f2 = fetcher(tmp_path)                                                   # retry: only the missing one is fetched
    lib, plan2, res2, f2 = run(tmp_path, full(), fetch=f2)
    assert f2.got == ["v04"] and res2["done"] == 1 and not res2["failed"]
    assert tagwrite.read_tags(lib / "Radiohead/OK Computer/04 Exit Music (For a Film).m4a")["track"][0].split("/")[0] == "4"
    assert len(list((lib / "Radiohead/OK Computer").glob("*.m4a"))) == 12


def test_download_album_retries_failed_rows_in_place(net, tmp_path):
    plan = ytalbum.prepare_album(PL, "Radiohead", "OK Computer", lister=lister(full()), staging=tmp_path / "staging")
    ytalbum.download_album(plan, fetcher=fetcher(tmp_path, fail={"v02"}), cover_fetcher=False)
    assert plan["counts"]["failed"] == 1 and plan["counts"]["downloaded"] == 11
    f = fetcher(tmp_path)
    ytalbum.download_album(plan, fetcher=f, cover_fetcher=False)
    assert f.got == ["v02"] and plan["counts"]["failed"] == 0 and plan["counts"]["downloaded"] == 12
    ytalbum.discard_album(plan)
    assert not any((tmp_path / "staging").rglob("*.m4a"))


def test_unknown_album_cannot_be_filed(net, tmp_path):
    plan, res = ytalbum.import_album(PL, "Nobody Band", "No Such Album", root=tmp_path / "lib", lister=lister(full()), releaser=lambda *a: (None, []))
    assert plan["confidence"] == "unmatched" and res is None and not plan["matched"]
    with pytest.raises(ytimport.YtImportError):
        ytalbum.apply_album(plan, tmp_path / "lib")


def test_identity_required():
    with pytest.raises(ytimport.YtImportError):
        ytalbum.prepare_album(PL, "", "OK Computer", lister=lister(full()))


def test_dry_run_downloads_nothing(net, tmp_path):
    lib, plan, res, f = run(tmp_path, full(), apply=False)
    assert res is None and f.got == [] and not lib.exists()


def test_release_candidates_are_listed_and_a_release_can_be_pinned(net, tmp_path):
    plan = ytalbum.prepare_album(PL, "Radiohead", "OK Computer", release="rel-okc", lister=lister(full()))
    assert plan["release"] == "rel-okc" and plan["candidates"][0]["tracks"] == 12
    with pytest.raises(ytimport.YtImportError):
        ytalbum.prepare_album(PL, "Radiohead", "OK Computer", release="rel-nope", lister=lister(full()))


# ---------- CLI ----------
def cli(tmp_path, monkeypatch, args, entries, **kw):
    monkeypatch.setattr(importer, "JOURNAL", tmp_path / "ij.jsonl")
    monkeypatch.setattr(tagwrite, "JOURNAL", tmp_path / "tj.jsonl")
    monkeypatch.setattr(ytfetch, "STAGING", tmp_path / "staging")
    monkeypatch.setattr(ytfetch, "list_entries", lister(entries))
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    base = [PL, "--artist", "Radiohead", "--album", "OK Computer", "--src", str(tmp_path / "lib")]
    return ytalbum.main(base + args, fetcher=kw.pop("fetcher", fetcher(tmp_path)), cover_fetcher=False, **kw)


def test_cli_clean_goes_in_dry_run_and_review_need_yes(net, tmp_path, monkeypatch, capsys):
    ents = [vid(n) for n in range(1, 13) if n != 5]
    assert cli(tmp_path, monkeypatch, ["--dry-run"], full()) == 0
    out = capsys.readouterr().out
    assert "dry run" in out and "confidence: high" in out and not (tmp_path / "lib").exists()
    assert cli(tmp_path, monkeypatch, [], ents) == 0
    out = capsys.readouterr().out
    assert "not filed (review)" in out and "NO VIDEO" in out and not (tmp_path / "lib").exists()
    assert cli(tmp_path, monkeypatch, ["--yes"], ents) == 0
    assert "11 imported" in capsys.readouterr().out and (tmp_path / "lib/Radiohead/OK Computer/06 Karma Police.m4a").is_file()


def test_cli_map_and_failure_exit_code(net, tmp_path, monkeypatch, capsys):
    ents = [dict(vid(1), id="intro", url="https://www.youtube.com/watch?v=intro", duration=30)] + [dict(vid(n), index=n + 1) for n in range(1, 13)]
    assert cli(tmp_path, monkeypatch, ["--map", "1=skip", "--dry-run"], ents) == 0
    assert "confidence: high" in capsys.readouterr().out
    assert cli(tmp_path, monkeypatch, ["--map", "99=1"], ents) == 2
    assert cli(tmp_path, monkeypatch, [], full(), fetcher=fetcher(tmp_path, fail={"v03"})) == 1
    out = capsys.readouterr().out
    assert "FAILED 3 Subterranean Homesick Alien" in out and "11 imported" in out and "retry" in out


def test_album_variants_drop_the_artist_prefix():
    assert ytalbum.album_variants("Family Force 5", "The Family Force 5 Christmas Pageant") == \
        ["The Family Force 5 Christmas Pageant", "Christmas Pageant"]
    assert ytalbum.album_variants("Radiohead", "OK Computer") == ["OK Computer"]
    assert ytalbum.album_variants("Weezer", "Weezer") == ["Weezer"]            # nothing left after the prefix: keep as is


def test_find_release_falls_back_to_name_without_artist():
    calls = []

    def search(artist, album, limit):
        calls.append(album)
        return [{"mbid": "r1", "title": "Christmas Pageant", "rg_mbid": "g1", "score": 100}] if album == "Christmas Pageant" else []
    rel = {"mbid": "r1", "title": "Christmas Pageant", "artist": "Family Force 5", "year": "2009", "primary_type": "Album",
           "status": "Official", "track_total": 10, "tracks": []}
    best, cands = ytalbum.find_release("Family Force 5", "The Family Force 5 Christmas Pageant", 10, search=search, lookup=lambda m: rel)
    assert best and best["mbid"] == "r1" and calls == ["The Family Force 5 Christmas Pageant", "Christmas Pageant"]


def test_song_dash_artist_titles_of_one_album_are_not_a_mix(net, tmp_path):
    ents = [dict(vid(n), title=f"Song {n} - Radiohead" + (" (Official Video)" if n % 3 == 0 else "")) for n in range(1, 13)]
    assert ytalbum.prepare_album(PL, "Radiohead", "OK Computer", lister=lister(ents))["mix"] == []
    assert ytalbum.detect_mix(ents) == []                                        # also without knowing the artist


def test_artist_dash_song_titles_of_one_album_are_not_a_mix(net, tmp_path):
    ents = [dict(vid(n), title=f"Radiohead - Song {n}") for n in range(1, 13)]
    assert ytalbum.prepare_album(PL, "Radiohead", "OK Computer", lister=lister(ents))["mix"] == []


def test_known_artist_on_one_side_is_not_a_mix_even_with_varied_other_side():
    ents = [{"title": f"Track {n} - Radiohead {'live' if n % 2 else ''}".strip(), "uploader": "u"} for n in range(1, 9)]
    assert ytalbum.detect_mix(ents, "Radiohead") == []
