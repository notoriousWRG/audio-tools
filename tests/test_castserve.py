"""rune-sync castserve: the audio-only LAN listener a speaker pulls from (Range, HEAD, token, path escape)."""
import http.client, os, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import castserve  # noqa: E402

DATA = bytes(range(256)) * 40            # 10240 bytes


@pytest.fixture
def cast(tmp_path):
    root = tmp_path / "music"
    (root / "Artist" / "Album").mkdir(parents=True)
    (root / "Artist" / "Album" / "01 Song.flac").write_bytes(DATA)
    (root / "Artist" / "Album" / "notes.txt").write_text("secret")
    (root / "Artist" / "Album" / "folder.jpg").write_bytes(b"jpgdata")
    (tmp_path / "outside.flac").write_bytes(b"outside")
    (root / "Artist" / "link.flac").symlink_to(tmp_path / "outside.flac")
    c = castserve.CastServer(root, "127.0.0.1", art=lambda d: root / d / "folder.jpg" if (root / d / "folder.jpg").exists() else None).start()
    yield c
    c.stop()


def get(c, path, method="GET", headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", c.port, timeout=5)
    conn.request(method, path, headers=headers or {})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r, body


def test_whole_file_and_headers(cast):
    r, body = get(cast, urlpath(cast, "Artist/Album/01 Song.flac"))
    assert r.status == 200 and body == DATA
    assert r.getheader("Content-Type") == "audio/flac" and r.getheader("Accept-Ranges") == "bytes"
    assert int(r.getheader("Content-Length")) == len(DATA)


def urlpath(c, rel):
    return "/" + c.url(rel).split("/", 3)[3]


def test_head_has_length_no_body(cast):
    r, body = get(cast, urlpath(cast, "Artist/Album/01 Song.flac"), "HEAD")
    assert r.status == 200 and body == b"" and int(r.getheader("Content-Length")) == len(DATA)


@pytest.mark.parametrize("hdr,first,last", [("bytes=0-99", 0, 99), ("bytes=100-", 100, len(DATA) - 1),
                                            ("bytes=-50", len(DATA) - 50, len(DATA) - 1), ("bytes=10000-99999", 10000, len(DATA) - 1)])
def test_range(cast, hdr, first, last):
    r, body = get(cast, urlpath(cast, "Artist/Album/01 Song.flac"), headers={"Range": hdr})
    assert r.status == 206 and body == DATA[first:last + 1]
    assert r.getheader("Content-Range") == f"bytes {first}-{last}/{len(DATA)}"


def test_unsatisfiable_range(cast):
    r, _ = get(cast, urlpath(cast, "Artist/Album/01 Song.flac"), headers={"Range": f"bytes={len(DATA)}-"})
    assert r.status == 416 and r.getheader("Content-Range") == f"bytes */{len(DATA)}"


def test_garbage_or_multi_range_gets_whole_file(cast):
    for h in ("bytes=0-1,5-6", "nonsense", "bytes=-"):
        r, body = get(cast, urlpath(cast, "Artist/Album/01 Song.flac"), headers={"Range": h})
        assert r.status == 200 and body == DATA


def test_wrong_token_is_404(cast):
    r, _ = get(cast, "/m/wrongtoken/Artist/Album/01%20Song.flac")
    assert r.status == 404


def test_only_audio_and_art_are_served(cast):
    assert get(cast, urlpath(cast, "Artist/Album/notes.txt"))[0].status == 404
    assert get(cast, urlpath(cast, "Artist/Album/folder.jpg"))[0].status == 404      # art only via /a/


def test_path_escape_and_symlink_escape(cast):
    tok = cast.token
    for p in (f"/m/{tok}/../outside.flac", f"/m/{tok}/Artist/../../outside.flac", f"/m/{tok}/%2e%2e/outside.flac",
              f"/m/{tok}/Artist/link.flac", f"/m/{tok}/%00.flac", f"/m/{tok}/"):
        assert get(cast, p)[0].status == 404, p


def test_art_route(cast):
    r, body = get(cast, "/" + cast.art_url("Artist/Album").split("/", 3)[3])
    assert r.status == 200 and body == b"jpgdata" and r.getheader("Content-Type") == "image/jpeg"
    r, _ = get(cast, "/" + cast.art_url("Artist/Nope").split("/", 3)[3])
    assert r.status == 404


def test_other_routes_and_methods(cast):
    assert get(cast, "/")[0].status == 404
    assert get(cast, "/api/library")[0].status == 404
    conn = http.client.HTTPConnection("127.0.0.1", cast.port, timeout=5)
    conn.request("POST", urlpath(cast, "Artist/Album/01 Song.flac"), body=b"x")
    assert conn.getresponse().status == 501


def test_client_hanging_up_mid_body_does_not_break_the_server(cast):
    big = Path(cast.src) / "Artist" / "Album" / "big.flac"
    big.write_bytes(b"x" * 5_000_000)
    conn = http.client.HTTPConnection("127.0.0.1", cast.port, timeout=5)
    conn.request("GET", urlpath(cast, "Artist/Album/big.flac"))
    conn.getresponse().read(1000)
    conn.close()
    assert get(cast, urlpath(cast, "Artist/Album/01 Song.flac"))[1] == DATA


def test_url_quotes_awkward_names(cast):
    rel = "Beyoncé/Lemonade #1/01 Song? [x].flac"
    d = Path(cast.src) / Path(rel).parent
    d.mkdir(parents=True)
    (Path(cast.src) / rel).write_bytes(b"ok")
    r, body = get(cast, urlpath(cast, rel))
    assert r.status == 200 and body == b"ok"


def test_parse_range_unit():
    assert castserve.parse_range(None, 10) is None
    assert castserve.parse_range("bytes=2-4", 10) == (2, 4)
    assert castserve.parse_range("bytes=5-2", 10) is False
    assert castserve.parse_range("bytes=-0", 10) is False
    assert castserve.parse_range("bytes=0-", 0) is False


def test_lan_ip_for_loopback():
    assert castserve.lan_ip_for("127.0.0.1") == "127.0.0.1"


def test_identity_is_stable_and_survives_garbage(tmp_path):
    f = tmp_path / "sub" / "cast.json"
    a = castserve.identity(f)
    assert a == castserve.identity(f) and 49200 <= a[1] <= 49900
    f.write_text("not json")
    b = castserve.identity(f)
    assert b != a and b == castserve.identity(f)


def test_fixed_token_and_taken_port_falls_back(tmp_path):
    import socket
    (tmp_path / "x.flac").write_bytes(b"1")
    blocker = socket.socket(); blocker.bind(("127.0.0.1", 0)); blocker.listen()
    taken = blocker.getsockname()[1]
    c = castserve.CastServer(tmp_path, "127.0.0.1", port=taken, token="fixed").start()
    try:
        assert c.port != taken and "/m/fixed/" in c.url("x.flac")
        assert get(c, "/" + c.url("x.flac").split("/", 3)[3])[0].status == 200
    finally:
        c.stop(); blocker.close()
