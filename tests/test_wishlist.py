"""Wishlist (#110): the to-buy report plus a stored part (hand-added items, playlist placement). No network, no real library, no real data folder."""
import csv
import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import spotify, wanted, wishlist  # noqa: E402
from test_wanted_youtube import HDR, info, row  # noqa: E402


def setup(tmp_path, monkeypatch, playlists):
    monkeypatch.setattr(spotify, "CACHE", tmp_path / "status.json")
    data = tmp_path / "data" / "spotify"
    data.mkdir(parents=True, exist_ok=True)
    for f in data.glob("*.csv"):
        f.unlink()
    for name, rows in playlists.items():
        with open(data / f"{name}.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=HDR, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
    return data


def songs(rep):
    return {s["title"]: s for g in rep["artists"] for a in g["albums"] for s in a["songs"]}


def test_report_carries_playlist_positions_and_both_playlists_of_a_shared_song(tmp_path, monkeypatch):
    data = setup(tmp_path, monkeypatch, {"road": [row("u1", "One", "Band", "Rec"), row("u2", "Two", "Band", "Rec")], "mix": [row("u9", "Z", "Zed", "Zz"), row("u2", "Two", "Band", "Rec")]})
    rep = wanted.report({}, {}, data_dir=data)
    s = songs(rep)
    assert s["One"]["placement"] == {"Road": 1} and s["Two"]["placement"] == {"Road": 2, "Mix": 2} and s["Two"]["playlists"] == ["Mix", "Road"]
    assert {p["name"]: p["songs"] for p in rep["playlist_list"]} == {"Mix": 2, "Road": 2} and rep["manual_songs"] == 0
    assert not (tmp_path / "data" / "wishlist.json").exists()                       # reading never writes (the command line view)


def test_a_playlist_with_nothing_missing_is_still_listed_with_zero(tmp_path, monkeypatch):
    data = setup(tmp_path, monkeypatch, {"road": [row("u1", "One", "Band", "Rec")], "done": [row("u2", "Two", "Band", "Rec")]})
    idx = {"Band/Rec/02 Two.flac": info("Two", "Band", "Rec")}
    rep = wanted.report(idx, {}, data_dir=data)
    assert {p["name"]: p["songs"] for p in rep["playlist_list"]} == {"Road": 1, "Done": 0}


def test_manual_entries_join_the_report_and_drop_off_when_owned(tmp_path, monkeypatch):
    data = setup(tmp_path, monkeypatch, {"road": [row("u1", "One", "Band", "Rec")]})
    store = tmp_path / "data" / "wishlist.json"
    wishlist.add("New Artist", "Debut", ["Opener", "Closer"], "2020", "rg1", store)
    wishlist.add("Band", "Rec", ["One", "Bonus"], path=store)                         # One is also on the playlist: one row carrying both
    rep = wanted.report({}, {}, data_dir=data)
    s = songs(rep)
    assert set(s) == {"One", "Bonus", "Opener", "Closer"} and rep["manual_songs"] == 4 and rep["missing_songs"] == 4
    assert s["One"]["playlists"] == ["Road"] and s["One"]["manual"] and s["One"]["placement"] == {"Road": 1} and s["Opener"]["playlists"] == [] and s["Opener"]["uri"] == ""
    assert s["Opener"]["id"].startswith("t:x:") and s["Opener"]["status"] == "missing"
    assert "added by hand" in wanted.format_text(rep)
    # buy the debut (a real copy) and a YouTube copy of the bonus track
    idx = {"New Artist/Debut/01 Opener.flac": info("Opener", "New Artist", "Debut"), "New Artist/Debut/02 Closer.flac": info("Closer", "New Artist", "Debut"),
           "Band/Rec/09 Bonus.m4a": info("Bonus", "Band", "Rec", "youtube")}
    rep = wanted.report(idx, {}, data_dir=data)
    s = songs(rep)
    assert set(s) == {"One", "Bonus"} and s["Bonus"]["status"] == "youtube" and s["Bonus"]["rel"] == "Band/Rec/09 Bonus.m4a" and rep["youtube_songs"] == 1


def test_placements_are_remembered_and_survive_a_removed_csv(tmp_path, monkeypatch):
    data = setup(tmp_path, monkeypatch, {"road": [row("u1", "One", "Band", "Rec"), row("u2", "Two", "Band", "Rec")], "mix": [row("u3", "Three", "Other", "O")]})
    store = tmp_path / "data" / "wishlist.json"
    wanted.report({}, {}, data_dir=data, remember=True)
    saved = json.loads(store.read_text())["playlists"]
    assert [(r["pos"], r["title"]) for r in saved["Road"]] == [(1, "One"), (2, "Two")] and saved["Mix"][0]["uri"] == "u3"
    (data / "road.csv").unlink()                                                      # that playlist export goes away: its songs stay, with where they were
    rep = wanted.report({}, {}, data_dir=data, remember=True)
    s = songs(rep)
    assert s["Two"]["placement"] == {"Road": 2} and s["Two"]["status"] == "missing" and set(s) == {"One", "Two", "Three"}
    assert set(json.loads(store.read_text())["playlists"]) == {"Road", "Mix"}         # remembering again did not forget Road
    rep = wanted.report({"Band/Rec/01 One.flac": info("One", "Band", "Rec")}, {}, data_dir=data)
    assert set(songs(rep)) == {"Two", "Three"}                                         # owned items drop off even when only the stored copy knows them


def test_a_later_playlist_import_adds_its_songs_with_its_relationships(tmp_path, monkeypatch):
    data = setup(tmp_path, monkeypatch, {"road": [row("u1", "One", "Band", "Rec")]})
    wanted.report({}, {}, data_dir=data, remember=True)
    setup(tmp_path, monkeypatch, {"road": [row("u1", "One", "Band", "Rec")], "new": [row("u7", "Seven", "Band", "Rec"), row("u1", "One", "Band", "Rec")]})
    rep = wanted.report({}, {}, data_dir=data, remember=True)
    s = songs(rep)
    assert s["Seven"]["placement"] == {"New": 1} and s["One"]["placement"] == {"Road": 1, "New": 2}
    assert rep["artists"][0]["albums"][0]["playlists"] == ["New", "Road"]


def test_store_add_merges_albums_remove_one_song_or_all(tmp_path):
    p = tmp_path / "w.json"
    a = wishlist.add("Band", "Record (Deluxe)", ["A"], "2001", path=p)
    b = wishlist.add("The Band", "Record", ["A", "B"], path=p)                       # same album, another edition spelling: merged, no duplicate track
    assert a["id"] == b["id"] and wishlist.load(p)["manual"][0]["tracks"] == ["A", "B"]
    assert wishlist.remove(a["id"], "A", p) and wishlist.load(p)["manual"][0]["tracks"] == ["B"]
    assert wishlist.remove(a["id"], None, p) and wishlist.load(p)["manual"] == [] and not wishlist.remove("nope", None, p)
    for bad in [("", "x", ["t"]), ("A", "", [])]:
        try:
            wishlist.add(*bad, path=p)
            assert False
        except ValueError:
            pass
    assert "@" not in p.read_text()                                                  # nothing personal is stored


def test_http_wishlist_endpoints(tmp_path, monkeypatch):
    import runesync as rs
    data = setup(tmp_path, monkeypatch, {"road": [row("u1", "One", "Band", "Rec")]})
    tr = spotify.Tracker(data, {})
    tr.refresh()
    monkeypatch.setattr(rs, "tracker", tr)
    monkeypatch.setattr(rs, "index", {})
    monkeypatch.setattr(rs, "canon", {})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), rs.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(path, body=None):
        req = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None)
        try:
            r = urllib.request.urlopen(req)
            return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)
    try:
        code, rep = call("/api/wishlist")
        assert code == 200 and rep["missing_songs"] == 1 and (tmp_path / "data" / "wishlist.json").exists()         # the page's read remembers placements
        code, r = call("/api/wishlist/add", {"artist": "New Artist", "album": "Debut", "year": "2020", "rg": "rg1", "tracks": ["Opener", "Closer"]})
        assert code == 200 and r["id"]
        code, rep = call("/api/wishlist")
        assert rep["missing_songs"] == 3 and rep["manual_songs"] == 2
        assert call("/api/wishlist/add", {"artist": "", "tracks": []})[0] == 400
        assert call("/api/wishlist/remove", {"id": r["id"], "title": "Opener"}) == (200, {"ok": True})
        assert call("/api/wishlist")[1]["manual_songs"] == 1
        assert call("/api/wishlist/remove", {"id": r["id"]})[1]["ok"] and call("/api/wishlist")[1]["missing_songs"] == 1
    finally:
        srv.shutdown()
