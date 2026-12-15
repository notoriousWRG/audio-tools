"""In-page apply / skip / undo for the library checks (#92): cleanapply.py on real (ffmpeg-made) files in a temp library."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import cleanapply, cleanup, library, scans, tagwrite  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg to make test audio")


def mk(root, rel, **tags):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=0.3", str(p)], check=True)
    if tags:
        tagwrite.write_tags(root, tagwrite.plan_edits(root, [{"file": rel, **tags}]), apply=True, journal=root / "seed.jsonl")


def build(root):
    """index like runesync.build_index, from the tags actually in the files"""
    index = {}
    for p in sorted(root.rglob("*.mp3")):
        t = tagwrite.read_tags(p)
        one = lambda k: (t[k] or [""])[0]
        index[str(p.relative_to(root))] = {"dur": 0.3, "codec": "mp3", "br": 128000, "tags": {
            "title": one("title"), "artist": one("artist"), "albumartist": one("albumartist") or one("artist"), "album": one("album"),
            "track": int((one("track") or "0").split("/")[0]), "disc": 0, "year": 0, "genre": []}}
    return index, library.canon_map(index)


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    for i, title in enumerate(["Song", "Rat (Official Video)", "Pink feat. Z"], 1):
        mk(root, f"A/Alb/0{i}.mp3", title=title, artist="A", album="Alb", track=str(i))
    monkeypatch.setattr(cleanapply, "DISMISSED", tmp_path / "dismissed.json")
    return root, tmp_path / "journal.jsonl"


def keys(index, canon, kind="titles"):
    return {i["new"] if kind == "titles" else i["where"]: scans.item_key(i) for i in scans.report(kind, index, canon)["items"]}


def titles(root):
    return {p.name: tagwrite.read_tags(p)["title"][0] for p in sorted(root.rglob("*.mp3"))}


def test_apply_accepted_titles_edit_value_and_undo(env):
    root, j = env
    index, canon = build(root)
    k = keys(index, canon)
    assert set(k) == {"Rat", "Pink (feat. Z)"}
    r = cleanapply.apply_titles([{"key": k["Rat"], "value": "  Rat   Tail "}, {"key": k["Pink (feat. Z)"], "value": "Pink (feat. Z)"}], index, canon, root, journal=j)
    assert r["written"] == 2 and r["batch"].startswith("check-") and not r["problems"]
    assert titles(root) == {"01.mp3": "Song", "02.mp3": "Rat Tail", "03.mp3": "Pink (feat. Z)"}      # the edited text, whitespace tidied
    index, canon = build(root)                                                                          # a rescan: nothing left to suggest
    assert scans.report("titles", index, canon)["items"] == []
    assert [b["batch"] for b in cleanapply.tag_batches(j)] == [r["batch"]]
    u = cleanapply.undo(r["batch"], root, journal=j)
    assert u["written"] == 2 and titles(root)["02.mp3"] == "Rat (Official Video)"
    assert cleanapply.tag_batches(j)[0]["undone"] is True
    with pytest.raises(cleanapply.ApplyError):
        cleanapply.undo(r["batch"], root, journal=j)                                                    # twice
    with pytest.raises(cleanapply.ApplyError):
        cleanapply.undo("20200101-000000-abcdef", root, journal=j)                                      # not a page batch


def test_apply_revalidates_on_the_server(env):
    root, j = env
    index, canon = build(root)
    k = keys(index, canon)
    with pytest.raises(cleanapply.ApplyError):                                                         # a made-up suggestion writes nothing
        cleanapply.apply_titles([{"key": "x | y | z", "value": "Hacked"}], index, canon, root, journal=j)
    assert titles(root)["01.mp3"] == "Song" and not j.exists()
    with pytest.raises(cleanapply.ApplyError):
        cleanapply.apply_titles([{"key": k["Rat"], "value": "  "}], index, canon, root, journal=j)      # empty text
    # the tag was changed by another tool after the scan: the file is refused, not overwritten
    tagwrite.write_tags(root, tagwrite.plan_edits(root, [{"file": "A/Alb/02.mp3", "title": "Changed elsewhere"}]), apply=True, journal=root / "seed.jsonl")
    r = cleanapply.apply_titles([{"key": k["Rat"], "value": "Rat"}, {"key": k["Pink (feat. Z)"], "value": "Pink (feat. Z)"}], index, canon, root, journal=j)
    assert r["written"] == 1 and r["problems"][0]["status"] == "refused"
    assert titles(root)["02.mp3"] == "Changed elsewhere"


def test_dismiss_hides_and_restore_brings_back(env):
    root, j = env
    index, canon = build(root)
    k = keys(index, canon)
    assert cleanapply.dismiss("titles", [k["Rat"], "not a suggestion"], index, canon)["dismissed"] == 1
    rep = scans.report("titles", index, canon)
    assert [i["new"] for i in rep["items"]] == ["Pink (feat. Z)"] and rep["dismissed"] == 1 and rep["counts"]["items"] == 1
    assert json.loads(cleanapply.DISMISSED.read_text())["titles"].keys() == {k["Rat"]}
    with pytest.raises(cleanapply.ApplyError):
        cleanapply.dismiss("duplicates", ["x"], index, canon)
    assert len(scans.report("titles", index, canon, include_dismissed=True)["items"]) == 2
    assert cleanapply.restore("titles")["restored"] == 1
    assert len(scans.report("titles", index, canon)["items"]) == 2


def test_album_title_applies_to_every_track(env):
    root, j = env
    for p in root.rglob("*.mp3"):
        tagwrite.write_tags(root, tagwrite.plan_edits(root, [{"file": str(p.relative_to(root)), "album": "Alb [Explicit]"}]), apply=True, journal=root / "seed.jsonl")
    index, canon = build(root)
    k = next(v for v in keys(index, canon).values() if "album" in v)
    r = cleanapply.apply_titles([{"key": k, "value": "Alb"}], index, canon, root, journal=j)
    assert r["written"] == 3 and {tagwrite.read_tags(p)["album"][0] for p in root.rglob("*.mp3")} == {"Alb"}


def test_tracknumbers_apply_and_order_needs_confirm(tmp_path, monkeypatch):
    root, j = tmp_path / "lib", tmp_path / "j.jsonl"
    monkeypatch.setattr(cleanapply, "DISMISSED", tmp_path / "d.json")
    for rel in ("A/Named/01 - First.mp3", "A/Named/02 - Second.mp3", "A/Guess/Bee.mp3", "A/Guess/Ay.mp3"):
        mk(root, rel, title=Path(rel).stem, artist="A", album=rel.split("/")[1])
    index, canon = build(root)
    with pytest.raises(cleanapply.ApplyError):                                                        # guessed order: explicit confirm
        cleanapply.apply_tracknumbers("A/Guess", False, index, canon, root, journal=j)
    with pytest.raises(cleanapply.ApplyError):
        cleanapply.apply_tracknumbers("A/Nowhere", True, index, canon, root, journal=j)
    r = cleanapply.apply_tracknumbers("A/Named", False, index, canon, root, journal=j)
    assert r["written"] == 2
    cleanapply.apply_tracknumbers("A/Guess", True, index, canon, root, journal=j)
    assert tagwrite.read_tags(root / "A/Guess/Ay.mp3")["track"] == ["1"] and tagwrite.read_tags(root / "A/Guess/Bee.mp3")["track"] == ["2"]
    index, canon = build(root)
    assert scans.report("tracknumbers", index, canon)["items"] == []                                  # numbered: the album is in order now
    assert cleanapply.undo(cleanapply.tag_batches(j)[0]["batch"], root, journal=j)["written"] == 2
    assert tagwrite.read_tags(root / "A/Guess/Ay.mp3")["track"] == []
    assert cleanapply.dismiss("tracknumbers", [scans.item_key(i) for i in scans.report("tracknumbers", *build(root))["items"]], *build(root))["dismissed"] == 1          # only the undone Guess album is suggested again
    assert scans.report("tracknumbers", *build(root))["items"] == []


def test_remove_stale_rule_keeps_json_layout(tmp_path):
    rules = {"artist_aliases": {"Gone Band": "Gone", "A": "A"}, "album_order": {"A/Old": ["x"]}, "album_art": {}}
    p = tmp_path / "cleanup.json"
    p.write_text(json.dumps(rules, indent=2, ensure_ascii=False) + "\n")
    index = {"A/Alb/01.mp3": {"tags": {"title": "t", "artist": "A", "albumartist": "A", "album": "Alb", "track": 1}}}
    items = {i["where"]: i for i in __import__("rulecheck").report(index, rules=rules, art_dir=tmp_path)["items"]}
    key = scans.item_key(items["artist_aliases: 'Gone Band' -> 'Gone'"])
    kw = {"rules": rules, "art_dir": tmp_path}
    with pytest.raises(cleanapply.ApplyError):
        cleanapply.remove_rule("made | up | key", index, {}, rules_path=p, **kw)
    assert cleanapply.remove_rule(key, index, {}, rules_path=p, **kw)["removed"] == "artist_aliases: Gone Band"
    assert p.read_text() == json.dumps({**rules, "artist_aliases": {"A": "A"}}, indent=2, ensure_ascii=False) + "\n"
    ok = scans.item_key(items["album_order: A/Old"])
    cleanapply.remove_rule(ok, index, {}, rules_path=p, rules={"album_order": {"A/Old": ["x"]}}, art_dir=tmp_path)
    assert "A/Old" not in json.loads(p.read_text())["album_order"]


def test_the_committed_cleanup_json_layout_is_what_we_write():
    p = cleanup.RULES.read_text()
    assert p == json.dumps(json.loads(p), indent=2, ensure_ascii=False) + "\n"


def test_numprefix_title_apply_keeps_number_in_track_tag(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    mk(root, "A/Alb/x.mp3", title="03 - Foo", artist="A", album="Alb")                  # no track tag, no number in the name
    mk(root, "A/Alb/y.mp3", title="04 - Bar", artist="A", album="Alb", track="9")       # has a track tag: left alone
    monkeypatch.setattr(cleanapply, "DISMISSED", tmp_path / "dismissed.json")
    index, canon = build(root)
    assert [i.get("track") for i in scans.report("titles", index, canon)["items"]] == [3, None]
    nums = scans.report("tracknumbers", index, canon)["items"]                          # the number is read from the title prefix too
    assert nums and nums[0]["kind"] == "partial" and nums[0]["changes"] == [{"file": "A/Alb/x.mp3", "track": 3}]
    ks = [{"key": scans.item_key(i)} for i in scans.report("titles", index, canon)["items"]]
    r = cleanapply.apply_titles(ks, index, canon, root, journal=tmp_path / "j.jsonl")
    assert not r["problems"]
    x, y = tagwrite.read_tags(root / "A/Alb/x.mp3"), tagwrite.read_tags(root / "A/Alb/y.mp3")
    assert (x["title"][0], x["track"][0]) == ("Foo", "3") and (y["title"][0], y["track"][0]) == ("Bar", "9")
    cleanapply.undo(r["batch"], root, journal=tmp_path / "j.jsonl")
    assert tagwrite.read_tags(root / "A/Alb/x.mp3")["title"][0] == "03 - Foo"
