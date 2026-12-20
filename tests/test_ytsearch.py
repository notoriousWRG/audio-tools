"""rune-sync YouTube link suggestions (#109): ranking against MusicBrainz data. yt-dlp is replaced by a stub script (no network)."""
import json, stat, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import ytfetch, ytsearch  # noqa: E402

STUB = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
state = os.environ["STUB_DIR"]
open(os.path.join(state, "calls.log"), "a").write(" ".join(a) + "\n")
fx = json.load(open(os.path.join(state, "fixture.json")))
if os.path.exists(os.path.join(state, "fail")):
    sys.stderr.write("ERROR: " + open(os.path.join(state, "fail")).read() + "\n"); sys.exit(1)
url = a[-1]
if url.startswith("ytsearch"):
    print(json.dumps({"_type": "playlist", "entries": fx["videos"]}))
elif "results?search_query" in url:
    print(json.dumps({"_type": "playlist", "entries": fx["playlists"]}))
else:
    print(json.dumps({"_type": "playlist", "title": "x", "entries": fx["lists"][url.split("list=")[-1]]}))
'''


def vid(i, title, dur, who, verified=False):
    return {"id": i, "title": title, "duration": dur, "channel": who, "uploader": who, "_type": "url", "ie_key": "Youtube",
            "url": "https://www.youtube.com/watch?v=" + i, "channel_is_verified": verified}


@pytest.fixture
def stub(tmp_path, monkeypatch):
    p = tmp_path / "bin" / "yt-dlp"
    p.parent.mkdir()
    p.write_text(STUB)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(ytfetch, "YTDLP", str(p))
    monkeypatch.setenv("STUB_DIR", str(tmp_path))

    def put(videos=(), playlists=(), lists=None):
        (tmp_path / "fixture.json").write_text(json.dumps({"videos": list(videos), "playlists": list(playlists), "lists": lists or {}}))
    put()
    return tmp_path, put


SONG = ytsearch.recording("Hellogoodbye", "Here (In Your Arms)", 241.0, "Zombies! Aliens! Vampires! Dinosaurs!")
SAME_SONG = [   # the same song, uploaded in several ways; the 'Topic' upload is the right one
    vid("live1", "Hellogoodbye - Here (In Your Arms) (Live at the Fillmore)", 241, "Concert Vault"),
    vid("cover1", "Here (In Your Arms) - Hellogoodbye (cover by Sam)", 241, "Sam Plays"),
    vid("slow1", "Hellogoodbye - Here (In Your Arms) (slowed + reverb)", 301, "slowed vibes"),
    vid("lyric1", "Hellogoodbye - Here (In Your Arms) (Lyrics)", 241, "AWhatsIt"),
    vid("topic1", "Here (In Your Arms)", 241, "Hellogoodbye - Topic"),
]


def test_topic_upload_ranks_first_and_penalties_are_explained(stub):
    _, put = stub
    put(videos=SAME_SONG)
    res = ytsearch.find_links(SONG, n=5)
    ids = [c["id"] for c in res["candidates"]]
    assert ids[0] == "topic1" and res["candidates"][0]["confidence"] == "high"
    assert res["fallback"] is None
    by = {c["id"]: c for c in res["candidates"]}
    assert by["topic1"]["channel_kind"] == "topic" and by["topic1"]["delta_s"] == 0
    assert by["live1"]["penalties"] == ["live"] and by["cover1"]["penalties"] == ["cover"]
    assert "slowed" in by["slow1"]["penalties"] and by["slow1"]["delta_s"] == 60
    assert by["lyric1"]["score"] < by["topic1"]["score"]
    for w in ("live1", "cover1", "slow1"):
        assert by[w]["confidence"] != "high" and ids.index(w) > ids.index("topic1")
    assert any("Topic" in r for r in by["topic1"]["reasons"]) and any("live" in r for r in by["live1"]["reasons"])
    assert all(set(c) >= {"kind", "url", "id", "title", "uploader", "duration", "score", "confidence", "reasons", "delta_s", "channel_kind", "penalties"}
               for c in res["candidates"])


def test_search_is_flat_no_download_no_cookies_no_personal_data(stub):
    tmp, put = stub
    put(videos=SAME_SONG)
    ytsearch.find_links(SONG)
    calls = (tmp / "calls.log").read_text().splitlines()
    assert calls and all("--flat-playlist" in c and "--ignore-config" in c and "--no-cookies" in c for c in calls)
    assert all("-f " not in c and "--cookies" not in c and "-o " not in c for c in calls)
    assert any("ytsearch8:Hellogoodbye Here (In Your Arms)" in c for c in calls)


def test_penalty_word_is_not_applied_when_musicbrainz_says_so(stub):
    _, put = stub
    live = ytsearch.recording("Band", "Song (Live)", 200.0)
    put(videos=[vid("a", "Band - Song (Live)", 200, "Band"), vid("b", "Band - Song", 200, "Band")])
    res = ytsearch.find_links(live)
    assert {c["id"]: c["penalties"] for c in res["candidates"]}["a"] == []


def test_unknown_length_caps_confidence_at_medium(stub):
    _, put = stub
    put(videos=[vid("t", "Here (In Your Arms)", 241, "Hellogoodbye - Topic")])
    c = ytsearch.find_links(ytsearch.recording("Hellogoodbye", "Here (In Your Arms)", None))["candidates"][0]
    assert c["confidence"] == "medium" and c["delta_s"] is None


def test_only_wrong_versions_gives_low_and_a_paste_a_link_fallback(stub):
    _, put = stub
    put(videos=[SAME_SONG[0], SAME_SONG[1], SAME_SONG[2]])
    res = ytsearch.find_links(SONG)
    assert res["candidates"][0]["confidence"] in ("low", "medium")
    assert res["candidates"][0]["confidence"] != "high"
    assert res["fallback"]["known_failures"] and "Paste a link" in res["fallback"]["hint"]


def test_empty_results_and_errors_give_a_fallback_not_an_exception(stub):
    tmp, put = stub
    res = ytsearch.find_links(SONG)
    assert res["candidates"] == [] and res["fallback"]["reason"].startswith("the search found nothing")
    (tmp / "fail").write_text("[youtube] HTTP Error 429: Too Many Requests")
    res = ytsearch.find_links(SONG)
    assert res["candidates"] == [] and "rate-limit" in res["errors"][0] and "search failed" in res["fallback"]["reason"]


# ---------- albums ----------
def tracks(lengths):
    return [{"disc": 1, "number": i + 1, "title": f"Track {i + 1}", "length_ms": int(s * 1000)} for i, s in enumerate(lengths)]


LENGTHS = [200, 215, 180, 240, 199]


def playlist_videos(durs, who="Band - Topic"):
    return [vid(f"v{i}", f"Track {i + 1}", d, who) for i, d in enumerate(durs)]


def pl(i, title, who):
    return {"id": i, "title": title, "channel": who, "uploader": who, "_type": "url", "ie_key": "YoutubeTab"}


def test_album_matching_playlist_beats_mismatched_one(stub):
    _, put = stub
    good = playlist_videos(LENGTHS)
    bad = playlist_videos([200, 90, 180, 410, 199, 77])          # a different edition / fan list: two tracks off, one extra video
    put(playlists=[pl("PLbad", "Band - Great Album (fan mix)", "Some Fan"), pl("PLgood", "Great Album", "Band - Topic")],
        lists={"PLgood": good, "PLbad": bad})
    res = ytsearch.find_links(ytsearch.release("Band", "Great Album", tracks(LENGTHS)))
    first, second = res["candidates"][0], res["candidates"][1]
    assert first["id"] == "PLgood" and first["kind"] == "playlist" and first["confidence"] == "high" and first["importable"]
    assert first["counts"]["ok"] == 5 and first["extras"] == [] and all(t["quality"] == "ok" for t in first["tracks"])
    assert second["id"] == "PLbad" and second["confidence"] != "high"
    assert second["counts"]["off"] >= 2 and second["counts"]["extra"] == 1
    assert any(t["quality"] == "off" for t in second["tracks"]) and any("extra video" in r for r in second["reasons"])
    assert res["fallback"] is None


def test_album_playlist_missing_track_is_flagged(stub):
    _, put = stub
    put(playlists=[pl("PL1", "Great Album", "Band - Topic")], lists={"PL1": playlist_videos(LENGTHS[:3] + LENGTHS[4:])})
    c = ytsearch.find_links(ytsearch.release("Band", "Great Album", tracks(LENGTHS)))["candidates"][0]
    assert c["counts"]["missing"] == 1 and c["confidence"] != "high"
    assert [t["quality"] for t in c["tracks"]].count("no-video") == 1


def test_single_video_full_album_is_offered_but_not_importable(stub):
    _, put = stub
    total = sum(LENGTHS)
    put(videos=[vid("full", "Band - Great Album (Full Album)", total + 3, "Band - Topic"), vid("short", "Band - Track 1", 200, "Band")])
    res = ytsearch.find_links(ytsearch.release("Band", "Great Album", tracks(LENGTHS)))
    (c,) = res["candidates"]
    assert c["kind"] == "album-video" and c["importable"] is False and c["delta_s"] == 3 and c["confidence"] == "medium"
    assert any("would not be split" in r for r in c["reasons"])


def test_album_search_failure_is_reported(stub):
    tmp, _ = stub
    (tmp / "fail").write_text("[youtube] Video unavailable")
    res = ytsearch.find_links(ytsearch.release("Band", "Great Album", tracks(LENGTHS)))
    assert res["candidates"] == [] and res["errors"] and res["fallback"]


def test_consensus_length_picks_the_studio_cut():
    assert ytsearch.consensus_length([286, 255, 240.5, 241, 231, 244.6]) == 240.5
    assert ytsearch.consensus_length([]) is None


def test_clean_title_strips_noise_and_artist():
    assert ytsearch.clean_title("Hellogoodbye - Here (In Your Arms) (Official Video) [HD]", "Hellogoodbye") == "Here (In Your Arms)"
    assert ytsearch.title_similarity("Artist - Song Name (Lyrics)", "Artist", "Song Name") == 1.0


def test_cli_prints_reasons(stub, capsys):
    _, put = stub
    put(videos=SAME_SONG)
    assert ytsearch.main(["--artist", "Hellogoodbye", "--title", "Here (In Your Arms)", "--length", "241"]) == 0
    out = capsys.readouterr().out
    assert "[high]" in out and "watch?v=topic1" in out and "Suggestions only" in out


def test_find_endpoint_is_read_only_suggestions(stub, monkeypatch):
    import runesync as rs
    _, put = stub
    put(videos=SAME_SONG)
    monkeypatch.setattr(rs, "yt", ytfetch.Fetcher(stub[0] / "st"))
    monkeypatch.setattr(ytfetch, "check_deps", lambda: {"ok": True, "problems": [], "hint": ""})
    assert rs.yt_api("POST", "/api/yt/find", {"artist": "Hellogoodbye"})[0] == 400
    code, body = rs.yt_api("POST", "/api/yt/find", {"artist": "Hellogoodbye", "title": "Here (In Your Arms)", "length": 241})
    assert code == 200 and body["candidates"][0]["id"] == "topic1" and body["fallback"] is None
    assert not list((stub[0] / "st").glob("*/job.json"))            # nothing was started or downloaded


def test_channel_kind_tolerates_music_suffix_and_spacing():
    assert ytsearch.channel_kind("JJHellermusic", "JJ Heller") == "artist"
    assert ytsearch.channel_kind("Taylor Swift Official", "Taylor Swift") == "artist"
    assert ytsearch.channel_kind("Radiohead", "Radiohead Tribute Band") == "other"
    assert ytsearch.channel_kind("Some Random Music", "JJ Heller") == "other"
