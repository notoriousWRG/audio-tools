"""to-buy report (#106): a SOURCE=youtube copy is not owning the song, but is shown as its own status. No network, no real library."""
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import library, scanutil, spotify, wanted  # noqa: E402

HDR = ["Track URI", "Track Name", "Artist URI(s)", "Artist Name(s)", "Album URI", "Album Name", "Album Artist URI(s)", "Album Artist Name(s)",
       "Album Release Date", "Album Image URL", "Disc Number", "Track Number", "Track Duration (ms)"]


def row(uri, title, artist, album, year="2008"):
    return {"Track URI": uri, "Track Name": title, "Artist Name(s)": artist, "Album Name": album, "Album Artist Name(s)": artist,
            "Album Release Date": year, "Track Duration (ms)": "200000"}


def info(title, artist, album, source=""):
    return {"dur": 200, "codec": "aac" if source else "flac", "tags": {"title": title, "artist": artist, "albumartist": artist, "album": album, "source": source}}


def make(tmp_path, monkeypatch, playlists, index):
    monkeypatch.setattr(spotify, "CACHE", tmp_path / "status.json")          # never touch the real cache
    data = tmp_path / "spotify"
    data.mkdir()
    for name, rows in playlists.items():
        with open(data / f"{name}.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=HDR, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
    return wanted.report(index, {}, data_dir=data)


def songs(rep):
    return {s["title"]: (g["artist"], a["album"], s["status"]) for g in rep["artists"] for a in g["albums"] for s in a["songs"]}


def test_parse_tags_reads_source():
    assert library.parse_tags({"SOURCE": "YouTube"})["source"] == "youtube"
    assert library.parse_tags({})["source"] == ""
    assert scanutil.is_youtube({"tags": library.parse_tags({"SOURCE": "youtube"})}) and not scanutil.is_youtube({"tags": {"source": ""}}) and not scanutil.is_youtube({})


def test_youtube_only_copy_stays_wanted_with_its_own_status_case_insensitive(tmp_path, monkeypatch):
    rep = make(tmp_path, monkeypatch, {"mix": [row("u1", "Here (In Your Arms)", "Hellogoodbye", "Zombies!"), row("u2", "Own It", "Band", "Record")]},
               {"hellogoodbye/Zombies!/02 Here (In Your Arms).m4a": info("Here (In Your Arms)", "hellogoodbye", "Zombies!", "youtube"),   # lowercase tag vs CSV "Hellogoodbye"
                "Band/Record/01 Own It.flac": info("Own It", "Band", "Record")})
    assert songs(rep) == {"Here (In Your Arms)": ("Hellogoodbye", "Zombies!", "youtube")}      # the real copy is owned, the YouTube one is not
    assert rep["missing_songs"] == 1 and rep["youtube_songs"] == 1
    s = rep["artists"][0]["albums"][0]["songs"][0]
    assert s["rel"] == "hellogoodbye/Zombies!/02 Here (In Your Arms).m4a" and s["id"] == "t:u1" and rep["artists"][0]["id"].startswith("ar:") and rep["artists"][0]["albums"][0]["id"].startswith("al:")
    assert "[YouTube]" in wanted.format_text(rep) and "YouTube copy" in wanted.format_text(rep)


def test_real_copy_next_to_a_youtube_copy_is_owned(tmp_path, monkeypatch):
    rep = make(tmp_path, monkeypatch, {"mix": [row("u1", "Song", "Band", "Record")]},
               {"Band/Record/01 Song.m4a": info("Song", "Band", "Record", "youtube"), "Band/Record/01 Song.flac": info("Song", "Band", "Record")})
    assert rep["missing_songs"] == 0


def test_youtube_copy_counts_for_ranking_not_for_what_you_own(tmp_path, monkeypatch):
    pl = {"mix": [row("a1", "A1", "Alpha", "First"), row("a2", "A2", "Alpha", "First"),            # Alpha/First: one missing + one YouTube = 2 songs
                  row("b1", "B1", "Beta", "Second"),                                              # Beta/Second: one missing
                  row("c1", "C1", "Gamma", "Third"), row("c2", "C2", "Gamma", "Third")], "mix2": [row("b1", "B1", "Beta", "Second")]}
    idx = {"Alpha/First/01 A2.m4a": info("A2", "Alpha", "First", "youtube"), "Gamma/Third/01 C1.flac": info("C1", "Gamma", "Third"),
           "Gamma/Third/02 C2.flac": info("C2", "Gamma", "Third")}
    rep = make(tmp_path, monkeypatch, pl, idx)
    assert [g["artist"] for g in rep["artists"]] == ["Alpha", "Beta"]                              # Gamma is fully owned; 2 songs beat 1
    alpha = rep["artists"][0]
    assert alpha["missing"] == 2 and alpha["youtube"] == 1 and alpha["albums"][0]["owned_album"] == 0 and alpha["owned_artist"] == 0     # the YouTube file is not "owned"
    assert alpha["albums"][0]["tracks"] == ["A1", "A2"] and [s["status"] for s in alpha["albums"][0]["songs"]] == ["missing", "youtube"]
    assert rep["missing_songs"] == 3 and rep["youtube_songs"] == 1
