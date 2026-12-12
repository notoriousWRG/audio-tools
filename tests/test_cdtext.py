import json
from pathlib import Path

from discrip import deps, disc
from discrip.metadata import cdtext

FIX = Path(__file__).parent / "fixtures"


def toc():
    return cdtext.parse_toc((FIX / "action-bible-disc1.toc").read_text())


def test_parse_disc1_toc():
    t = toc()
    assert len(t.audio_tracks) == 28
    assert t.text["TITLE"] == "Action Bible - Disc 1"
    assert t.text["PERFORMER"] == ""
    assert t.tracks[0].text["TITLE"] == "000 Intro"
    assert t.tracks[-1].text["TITLE"] == "027 Bringing Benjamin"
    assert cdtext.fmt_msf(t.leadout) == "79:24.64"


def test_track_lengths_match_reference_fixture():
    ref = json.loads((FIX / "action-bible-disc1.json").read_text())
    t = toc()
    for r, tr in zip(ref["tracks"], t.tracks):
        assert tr.length * 588 == r["samples"], r["track"]
        assert tr.text["TITLE"] == r["cdtext_title"]


def test_disc_ids_match_cd_discid():
    ids = disc.disc_ids(toc())
    assert ids.freedb == "93129c1c"  # from `cd-discid /dev/sr0`
    assert ids.musicbrainz == "dTDo3A039r9rHJjtikNB5iYzk3I-"


def test_pregap_and_escapes():
    text = '''CD_DA
CD_TEXT {
  LANGUAGE 0 {
    TITLE "Caf\\351 \\"Live\\""
  }
}
TRACK AUDIO
START 00:02:00
FILE "data.wav" 0 00:10:00
TRACK AUDIO
FILE "data.wav" 00:10:00 00:05:00
'''
    t = cdtext.parse_toc(text)
    assert t.text["TITLE"] == 'Café "Live"'
    assert (t.tracks[0].start, t.tracks[0].length, t.tracks[0].pregap) == (150, 600, 150)
    assert t.tracks[1].start == 750


def test_clean_titles():
    assert cdtext.clean_titles(["000 Intro", "001 A Lot is Too Much"]) == ["Intro", "A Lot is Too Much"]
    assert cdtext.clean_titles(["01. Foo", "2 - Bar", "3) Baz"]) == ["Foo", "Bar", "Baz"]
    # a lone "1 Corinthians" on a disc without numbered titles stays intact
    assert cdtext.clean_titles(["1 Corinthians", "Genesis", "Exodus"]) == ["1 Corinthians", "Genesis", "Exodus"]


def test_split_disc_number():
    s = cdtext.split_disc_number
    assert s("Action Bible - Disc 1") == ("Action Bible", 1)
    assert s("Story (Disc 3)") == ("Story", 3)
    assert s("Story CD 2") == ("Story", 2)
    assert s("Discovery") == ("Discovery", None)


def test_apt_line():
    assert deps.apt_line(["cdparanoia", "notify-send"]) == "sudo apt install cdparanoia libdiscid0 libnotify-bin"
