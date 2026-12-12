from pathlib import Path

import pytest

from discrip import config, disc, paths, review
from discrip.metadata import cache, cdtext, merge, musicbrainz

FIX = Path(__file__).parent / "fixtures"
CFG = dict(config.DEFAULTS, root="/lib")


@pytest.fixture
def toc():
    return cdtext.parse_toc((FIX / "action-bible-disc1.toc").read_text())


@pytest.fixture(autouse=True)
def tmp_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")


def build(toc, **kw):
    return merge.build(toc, disc.disc_ids(toc), offline=True, **kw)


def test_disc1_proposal(toc):
    info = build(toc)
    assert info.values["type"] == "audiobook"
    assert info.values["title"] == "Action Bible"
    assert info.values["disc"] == 1
    assert [t.title for t in info.tracks][:2] == ["Intro", "In the Beginning"]
    assert info.tracks[-1].title == "Bringing Benjamin"
    assert len(info.tracks) == 28
    assert {"artist", "narrator", "year", "disc_total"} <= set(info.missing())
    assert info.sources["title"] == "CD-Text"


def test_path_updates_with_fields(toc):
    info = build(toc)
    assert str(review.output_dir(info, CFG)) == "/lib/Audio Books/Action Bible/Disc 01"
    review.edit_field(info, "artist", "Jane Author")
    assert str(review.output_dir(info, CFG)) == "/lib/Audio Books/Jane Author/Action Bible/Disc 01"
    review.edit_field(info, "series", "Bible Stories")
    assert str(review.output_dir(info, CFG)) == "/lib/Audio Books/Jane Author/Bible Stories/Action Bible/Disc 01"
    info.path_override = "/elsewhere/x"
    assert str(review.output_dir(info, CFG)) == "/elsewhere/x"
    assert info.sources["artist"] == "user"


def test_edit_field_validation(toc):
    info = build(toc)
    with pytest.raises(ValueError):
        review.edit_field(info, "type", "podcast")
    review.edit_field(info, "disc", "3")
    assert info.values["disc"] == 3


def test_cache_beats_cdtext_and_session_memory(toc):
    ids = disc.disc_ids(toc)
    cache.save(ids.musicbrainz, {"values": {"artist": "Cached Author", "title": "Action Bible Stories"}})
    info = merge.build(toc, ids, offline=True)
    assert info.values["artist"] == "Cached Author"
    assert info.values["title"] == "Action Bible Stories"
    assert info.sources["title"] == "user cache"

    # session memory: previous disc with the same title pre-fills the next one
    cache.save_last({"title": "Other", "disc": 4, "artist": "Z"})
    info = merge.build(toc, ids, offline=True, use_cache=False)
    assert info.values["artist"] is None  # different title: no carry-over
    cache.save_last({"title": "Action Bible", "disc": 1, "artist": "Jane", "narrator": "Bob"})
    info = merge.build(toc, ids, offline=True, use_cache=False)
    assert (info.values["artist"], info.values["narrator"]) == ("Jane", "Bob")
    assert info.sources["artist"] == "previous disc"


def test_session_memory_fills_missing_title_and_next_disc(toc):
    toc.text["TITLE"] = ""
    cache.save_last({"title": "Action Bible", "disc": 1})
    info = build(toc)
    assert (info.values["title"], info.values["disc"]) == ("Action Bible", 2)


def test_music_guess():
    toc = cdtext.parse_toc('CD_DA\nCD_TEXT {\n  LANGUAGE 0 {\n    TITLE "Abbey Road"\n  }\n}\n'
                           'TRACK AUDIO\nCD_TEXT {\n  LANGUAGE 0 {\n    TITLE "Come Together"\n  }\n}\n'
                           'FILE "data.wav" 0 03:00:00\n')
    info = merge.build(toc, disc.disc_ids(toc), offline=True)
    assert info.values["type"] == "music"
    assert info.tracks[0].title == "Come Together"


def test_musicbrainz_audiobook_signal():
    assert merge.guess_type("X", [], {"secondary_types": ["Audiobook"]}, False, None)[0] == "audiobook"


def test_parse_release():
    rel = {"id": "abc", "title": "T", "artist-credit-phrase": "A", "date": "2010-05-01",
           "release-group": {"secondary-type-list": ["Spoken word"]}, "cover-art-archive": {"front": "true"},
           "medium-list": [{"position": "1", "disc-list": [{"id": "x"}], "track-list": []},
                           {"position": "2", "disc-list": [{"id": "DID"}],
                            "track-list": [{"recording": {"title": "One"}}]}]}
    r = musicbrainz.parse_release(rel, "DID")
    assert (r["year"], r["disc"], r["disc_total"], r["tracks"]) == ("2010", 2, 2, ["One"])
    assert r["cover"].endswith("/release/abc/front")


def test_sanitize_and_templates():
    assert paths.sanitize('AC/DC: "Hits"?.') == 'AC-DC- -Hits--'
    assert paths.sanitize("“Leavin’ Labin”") == "-Leavin' Labin-"
    assert paths.sanitize("a" * 300).encode().__len__() <= 120
    v = paths.template_vars({"title": "Album", "artist": "Band", "year": 1999, "disc": 2, "disc_total": 2}, Path("/m"))
    assert str(paths.render_dir(CFG["music_path"], v)) == "/m/Music/Band/1999 - Album/Disc 02"
    v = paths.template_vars({"title": "Album", "artist": "Band", "year": None, "disc": 1, "disc_total": 1}, Path("/m"))
    assert str(paths.render_dir(CFG["music_path"], v)) == "/m/Music/Band/Album"
    assert paths.track_filename(CFG, {"title": "x"}, 3, "Leavin' Labin") == "03 - Leavin' Labin.flac"
