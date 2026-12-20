"""Library ownership marking for MusicBrainz discographies and releases (#108). Fixtures only; no network, no real library."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import mbz, ownership  # noqa: E402

FX = Path(__file__).resolve().parent / "fixtures" / "mbz"


def info(title, artist, album, source="", albumartist=None):
    return {"dur": 200, "codec": "aac" if source else "flac",
            "tags": {"title": title, "artist": artist, "albumartist": albumartist or artist, "album": album, "source": source}}


def release(name="release-nevermind.json"):
    return mbz.parse_release(json.loads((FX / name).read_text()))


NM = ["Smells Like Teen Spirit", "In Bloom", "Come as You Are", "Breed"]


def lib_of(*files, canon=None):
    return ownership.Library({rel: i for rel, i in files}, canon)


def test_release_owned_partial_youtube_none():
    full = lib_of(*((f"Nirvana/Nevermind/{i:02d} {t}.flac", info(t, "Nirvana", "Nevermind")) for i, t in enumerate(NM, 1)))
    r = ownership.mark_release(release(), full)
    assert r["ownership"] == {"status": "owned", "owned": 4, "youtube": 0, "total": 4}
    assert [t["status"] for t in r["tracks"]] == ["owned"] * 4 and r["tracks"][1]["rel"] == "Nirvana/Nevermind/02 In Bloom.flac"
    assert r["tracks"][0]["title"] == "Smells Like Teen Spirit" and r["title"] == "Nevermind"             # original fields kept

    part = lib_of(("a/1.flac", info("In Bloom", "Nirvana", "Nevermind")), ("a/2.flac", info("Breed", "Nirvana", "Nevermind")))
    assert ownership.mark_release(release(), part)["ownership"] == {"status": "partial", "owned": 2, "youtube": 0, "total": 4}

    yt = lib_of(*((f"Nirvana/Nevermind/{t}.m4a", info(t, "Nirvana", "Nevermind", "youtube")) for t in NM[:3]))
    r = ownership.mark_release(release(), yt)
    assert r["ownership"] == {"status": "youtube", "owned": 0, "youtube": 3, "total": 4}
    assert [t["status"] for t in r["tracks"]] == ["youtube"] * 3 + ["none"]

    assert ownership.mark_release(release(), lib_of())["ownership"]["status"] == "none"


def test_youtube_copy_never_makes_it_owned():
    files = [(f"N/{t}.flac", info(t, "Nirvana", "Nevermind")) for t in NM[:2]] + [(f"N/{t}.m4a", info(t, "Nirvana", "Nevermind", "youtube")) for t in NM[2:]]
    o = ownership.mark_release(release(), lib_of(*files))["ownership"]
    assert (o["status"], o["owned"], o["youtube"]) == ("partial", 2, 2)          # all four are there, but only two are owned


def test_real_copy_beats_youtube_copy_of_same_song():
    files = [("N/a.m4a", info("Breed", "Nirvana", "Nevermind", "youtube")), ("N/b.flac", info("Breed", "Nirvana", "Nevermind"))]
    t = ownership.mark_release(release(), lib_of(*files))["tracks"][3]
    assert (t["status"], t["rel"], t["elsewhere"]) == ("owned", "N/b.flac", False)


def test_song_owned_on_another_album_counts_but_is_flagged():
    lib = lib_of(("Best/01.flac", info("Come as You Are", "Nirvana", "Greatest Hits (Deluxe Edition)")))
    r = ownership.mark_release(release(), lib)
    t = r["tracks"][2]
    assert (t["status"], t["elsewhere"], t["rel"]) == ("owned", True, "Best/01.flac") and r["ownership"]["status"] == "partial"


def test_real_copy_elsewhere_beats_youtube_copy_here():
    lib = lib_of(("N/Breed.m4a", info("Breed", "Nirvana", "Nevermind", "youtube")), ("Best/05.flac", info("Breed", "Nirvana", "Best Of")))
    t = ownership.mark_release(release(), lib)["tracks"][3]
    assert (t["status"], t["elsewhere"]) == ("owned", True)


def test_matching_ignores_editions_case_accents_and_feat():
    lib = lib_of(("N/1.flac", info("IN BLOOM (Remastered)", "NIRVANA", "Nevermind (Deluxe Edition)")),
                 ("N/2.flac", info("Come As You Are - 2011 Remaster", "Nirvana feat. Someone", "Nevermind [Explicit]", albumartist="Nirvana")))
    assert ownership.mark_release(release(), lib)["ownership"]["owned"] == 2
    the = ownership.Library({"B/1.flac": info("Breed", "The Nirvana", "Nevermind")})
    assert ownership.mark_release(release(), the)["ownership"]["owned"] == 1                           # leading "The" ignored


def test_other_artists_albums_and_titles_do_not_match():
    lib = lib_of(("X/1.flac", info("Breed", "Someone Else", "Nevermind")), ("X/2.flac", info("Breed", "Nirvana", "Other Album Of Nirvana")))
    t = ownership.mark_release(release(), lib)["tracks"]
    assert t[3]["status"] == "owned" and t[3]["elsewhere"] is True and [x["status"] for x in t[:3]] == ["none"] * 3     # only Nirvana's own Breed counts


def test_twins_collapse_through_canon():
    files = [("N/Breed.flac", info("Breed", "Nirvana", "Nevermind")), ("N/Breed.m4a", info("Breed", "Nirvana", "Nevermind"))]
    lib = ownership.Library(dict(files), {"N/Breed.m4a": "N/Breed.flac"})
    assert ownership.mark_release(release(), lib)["tracks"][3]["rel"] == "N/Breed.flac"


ENTRIES = [{"mbid": "rg-nevermind", "title": "Nevermind", "type": "album"}, {"mbid": "rg-bleach", "title": "Bleach", "type": "album"},
           {"mbid": "rg-incesticide", "title": "Incesticide", "type": "compilation"}, {"mbid": "rg-teen", "title": "Smells Like Teen Spirit", "type": "single"}]


def test_discography_marking_with_and_without_totals():
    lib = lib_of(*((f"N/{t}.flac", info(t, "Nirvana", "Nevermind (Deluxe Edition)")) for t in NM[:2]),
                 ("B/1.m4a", info("Blew", "Nirvana", "Bleach", "youtube")), ("B/2.m4a", info("Floyd", "Nirvana", "Bleach", "youtube")))
    m = {e["mbid"]: e for e in ownership.mark_discography(ENTRIES, "Nirvana", lib)}
    assert m["rg-nevermind"]["ownership"] == {"status": "owned", "owned": 2, "youtube": 0, "total": None, "approx": True}
    assert m["rg-bleach"]["ownership"]["status"] == "youtube" and m["rg-bleach"]["ownership"]["youtube"] == 2
    assert m["rg-incesticide"]["ownership"]["status"] == "none" and m["rg-nevermind"]["title"] == "Nevermind"
    exact = {e["mbid"]: e for e in ownership.mark_discography(ENTRIES, "Nirvana", lib, totals={"rg-nevermind": 4, "rg-bleach": 15})}
    assert exact["rg-nevermind"]["ownership"] == {"status": "partial", "owned": 2, "youtube": 0, "total": 4, "approx": False}
    assert exact["rg-bleach"]["ownership"]["status"] == "youtube"
    full = lib_of(*((f"N/{t}.flac", info(t, "Nirvana", "Nevermind")) for t in NM))
    assert ownership.mark_discography(ENTRIES, "Nirvana", full, totals={"rg-nevermind": 4})[0]["ownership"]["status"] == "owned"


def test_discography_only_youtube_album_marked_with_other_artist_ignored():
    lib = lib_of(("X/1.flac", info("Song", "Another Band", "Nevermind")))
    assert ownership.mark_discography(ENTRIES, "Nirvana", lib)[0]["ownership"]["status"] == "none"
