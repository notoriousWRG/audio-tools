"""rune-sync single-song YouTube import (#103): yt-dlp and MusicBrainz are stubbed (fixtures only, no network)."""
import json, shutil, subprocess, sys, urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import importer, mbz, tagwrite, ytfetch, ytimport  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg to make test audio")
FX = Path(__file__).resolve().parent / "fixtures" / "mbz"
URL = "https://www.youtube.com/watch?v=abc123"
CODEC = {".m4a": ["-c:a", "aac"], ".opus": ["-c:a", "libopus"]}


@pytest.fixture
def net(tmp_path, monkeypatch):
    monkeypatch.setattr(mbz, "CACHE_DIR", tmp_path / "mbzcache")
    monkeypatch.setattr(mbz, "_sleep", lambda s: None)
    routes = {"recording": "search-recording-karma-police.json", "release/rel-okc": "release-okc.json",
              "release/rel-single": "release-single.json", "release/rel-best": "release-best.json", "release": "search-release-okc.json"}

    def http(url, accept="application/json", timeout=30):
        if url.startswith(mbz.CAA):
            return b"\xff\xd8JPEGDATA" if "/release/rel-okc/" in url or "/release-group/rg-single/" in url else None
        path = urllib.parse.urlparse(url).path.split("/ws/2/")[1]
        return (FX / routes[path]).read_bytes() if path in routes else None
    monkeypatch.setattr(mbz, "_http", http)


def fetcher(tmp_path, duration=206, ext=".m4a", title="SOME VIDEO TITLE (Official Video) 4K"):
    def fetch(url, root=None):
        d = tmp_path / "staging" / "job1"
        d.mkdir(parents=True, exist_ok=True)
        p = d / ("abc123" + ext)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3", *CODEC[ext], str(p)], check=True)
        return [ytfetch.Staged(str(p), {"id": "abc123", "title": title, "uploader": "Some Channel", "duration": duration,
                                        "webpage_url": url, "ext": ext.lstrip(".")})]
    return fetch


def run(tmp_path, apply="auto", artist="Radiohead", title="Karma Police", album="OK Computer", **kw):
    lib = tmp_path / "lib"
    fk = dict(fetcher=fetcher(tmp_path, **kw.pop("fetch", {})))
    plan, res = ytimport.import_song(URL, artist, title, album, root=lib, apply=apply, journal=tmp_path / "ij.jsonl", tag_journal=tmp_path / "tj.jsonl", **fk, **kw)
    return lib, plan, res


def x(lib, rel, name):
    return tagwrite.read_extra(lib / rel, name)


@pytest.mark.parametrize("ext", [".m4a", ".opus"])
def test_high_confidence_imports_with_mbz_tags_and_markers(net, tmp_path, ext):
    lib, plan, res = run(tmp_path, fetch={"ext": ext})
    assert plan["confidence"] == "high" and res["done"] == 1 and not res["errors"]
    rel = f"Radiohead/OK Computer/06 Karma Police{ext}"
    assert plan["dest"] == rel and (lib / rel).is_file()
    t = tagwrite.read_tags(lib / rel)
    assert t["title"] == ["Karma Police"] and t["artist"] == ["Radiohead"] and t["album"] == ["OK Computer"]
    assert t["albumartist"] == ["Radiohead"] and t["year"][0].startswith("1997") and t["track"][0].split("/")[0] == "6"
    assert x(lib, rel, "SOURCE") == ["youtube"] and x(lib, rel, "SOURCE_URL") == [URL]
    assert x(lib, rel, "MUSICBRAINZ_ALBUMID") == ["rel-okc"] and x(lib, rel, "MUSICBRAINZ_TRACKID")[0].startswith("rec")
    assert x(lib, rel, "UNMATCHED") == []
    assert (lib / "Radiohead/OK Computer/cover.jpg").read_bytes().endswith(b"JPEGDATA")
    assert "VIDEO TITLE" not in json.dumps(t) and "Official" not in json.dumps(t)           # never the video title
    assert not Path(plan["staged"]).exists()                                                  # staging cleaned up
    assert not (lib / rel).with_name(Path(rel).name + ".part").exists()


def test_duration_mismatch_stops_for_review(net, tmp_path):
    lib, plan, res = run(tmp_path, fetch={"duration": 540})
    assert plan["confidence"] == "review" and res is None and not lib.exists()
    assert "duration mismatch" in plan["reasons"][0] and plan["duration"]["diff"] > 300
    assert Path(plan["staged"]).exists()                      # kept so the caller can still apply_plan after review
    res = ytimport.apply_plan(plan, lib, journal=tmp_path / "ij.jsonl", tag_journal=tmp_path / "tj.jsonl")
    assert res["done"] == 1 and (lib / plan["dest"]).is_file()


def test_few_seconds_off_is_still_high(net, tmp_path):
    _, plan, res = run(tmp_path, fetch={"duration": 205 + 4})
    assert plan["confidence"] == "high" and res["done"] == 1


def test_unmatched_falls_back_to_csv_and_is_tagged(net, tmp_path):
    lib, plan, res = run(tmp_path, apply="auto", artist="Nobody Band", title="Unreleased Demo", album="Basement Tape")
    assert plan["confidence"] == "unmatched" and res is None
    lib, plan, res = run(tmp_path, apply=True, artist="Nobody Band", title="Unreleased Demo", album="Basement Tape", edits={"track": "3", "year": "2020"})
    rel = "Nobody Band/Basement Tape/03 Unreleased Demo.m4a"
    assert res["done"] == 1 and plan["dest"] == rel
    t = tagwrite.read_tags(lib / rel)
    assert t["title"] == ["Unreleased Demo"] and t["album"] == ["Basement Tape"] and t["year"] == ["2020"]
    assert x(lib, rel, "UNMATCHED") == ["1"] and x(lib, rel, "SOURCE") == ["youtube"]
    assert x(lib, rel, "MUSICBRAINZ_ALBUMID") == [] and not (lib / "Nobody Band/Basement Tape/cover.jpg").exists()


def test_unmatched_without_album_goes_to_singles(net, tmp_path):
    lib, plan, res = run(tmp_path, apply=True, artist="Nobody Band", title="Unreleased Demo", album=None)
    assert plan["dest"] == "Nobody Band/Singles/00 Unreleased Demo.m4a" and res["done"] == 1


def test_chosen_release_overrides_default_and_empty_cover(net, tmp_path):
    lib, plan, res = run(tmp_path, release="rel-best", fetch={"duration": 261})
    assert plan["release"] == "rel-best" and plan["confidence"] == "high"
    assert {c["mbid"] for c in plan["candidates"]} >= {"rel-okc", "rel-best"}
    assert plan["dest"] == "Radiohead/The Best of Radiohead/02 Karma Police.m4a"
    assert tagwrite.read_tags(lib / plan["dest"])["album"] == ["The Best of Radiohead"]
    assert x(lib, plan["dest"], "MUSICBRAINZ_ALBUMID") == ["rel-best"]
    assert not any((lib / "Radiohead" / "The Best of Radiohead").glob("cover.*"))         # no cover found: left empty


def test_default_release_is_the_csv_named_album(net, tmp_path):
    _, plan, _ = run(tmp_path, apply=False, album="The Best of Radiohead", fetch={"duration": 261})
    assert plan["release"] == "rel-best"


def test_manual_edits_override_and_move_the_file(net, tmp_path):
    lib, plan, res = run(tmp_path, edits={"title": "Karma Police (Remastered)"})
    assert plan["dest"].endswith("06 Karma Police (Remastered).m4a")
    assert tagwrite.read_tags(lib / plan["dest"])["title"] == ["Karma Police (Remastered)"]
    with pytest.raises(ytimport.YtImportError):
        run(tmp_path, apply=False, edits={"genre": "x"})


def test_journal_and_undo(net, tmp_path):
    lib, plan, res = run(tmp_path)
    ij = [json.loads(l) for l in (tmp_path / "ij.jsonl").read_text().splitlines()]
    assert [r["status"] for r in ij] == ["copied"] and ij[0]["dest"] == plan["dest"] and ij[0]["batch"] == res["batch"]
    tj = tagwrite.read_journal(tmp_path / "tj.jsonl")
    assert {r["batch"] for r in tj} == {res["batch"]}
    assert {"x:SOURCE", "x:SOURCE_URL", "title"} <= {r["field"] for r in tj if "field" in r}
    b, out = importer.undo(lib, "last", journal=tmp_path / "ij.jsonl", apply_=True)
    assert b == res["batch"] and out == [(plan["dest"], "removed from library")] and not (lib / plan["dest"]).exists()


def test_tag_undo_restores_marker_tags(net, tmp_path):
    lib, plan, res = run(tmp_path)
    tagwrite.undo(lib, res["batch"], apply=True, journal=tmp_path / "tj.jsonl")
    assert x(lib, plan["dest"], "SOURCE") == [] and tagwrite.read_tags(lib / plan["dest"])["title"] == []


def test_existing_file_is_not_overwritten(net, tmp_path):
    lib, plan, res = run(tmp_path)
    lib, plan2, res2 = run(tmp_path)
    assert plan2["confidence"] == "review" and "already in the library" in " ".join(plan2["reasons"]) and res2 is None
    out = ytimport.apply_plan(plan2, lib, journal=tmp_path / "ij.jsonl", tag_journal=tmp_path / "tj.jsonl")
    assert out["done"] == 0 and out["errors"]


def test_playlist_url_is_refused(net, tmp_path):
    f = fetcher(tmp_path)
    two = lambda u, r=None: f(u) * 2
    with pytest.raises(ytimport.YtImportError, match="single song"):
        ytimport.prepare(URL, "Radiohead", "Karma Police", fetcher=two)


def test_identity_required(net, tmp_path):
    with pytest.raises(ytimport.YtImportError):
        ytimport.prepare(URL, "", "Karma Police", fetcher=fetcher(tmp_path))


def test_cli_high_confidence_applies_and_review_needs_yes(net, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(importer, "JOURNAL", tmp_path / "ij.jsonl")
    monkeypatch.setattr(ytimport.importer, "JOURNAL", tmp_path / "ij.jsonl")
    base = [URL, "--artist", "Radiohead", "--title", "Karma Police", "--album", "OK Computer", "--src", str(tmp_path / "lib")]
    monkeypatch.setattr(tagwrite, "JOURNAL", tmp_path / "tj.jsonl")
    kw = {"fetcher": fetcher(tmp_path, duration=540), "cover_fetcher": False}
    assert ytimport.main(base, **kw) == 0
    assert "not filed (review)" in capsys.readouterr().out and not (tmp_path / "lib").exists()
    assert ytimport.main(base + ["--yes"], **kw) == 0
    assert (tmp_path / "lib/Radiohead/OK Computer/06 Karma Police.m4a").is_file()
