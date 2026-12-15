"""dvd: packing arithmetic, geometry, authoring XML, drive parsing, and plan/encode on synthetic clips."""
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from discrip import cli
from discrip.dvd import author, burn, encode, pack, probe

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
MIN = 60


def items(*minutes, aspect="4:3"):
    return [pack.Item(f"f{i}", f"File {i}", m * MIN, aspect) for i, m in enumerate(minutes)]


def test_video_kbps_fills_disc():
    k = pack.video_kbps(2 * 3600, pack.SL_BYTES)
    bits = (k + pack.AUDIO_KBPS) * 1000 * 2 * 3600
    assert bits / 8 <= pack.SL_BYTES * (1 - pack.OVERHEAD)
    assert bits / 8 > pack.SL_BYTES * (1 - pack.OVERHEAD) * 0.99


def test_pack_never_splits_and_keeps_order():
    discs = pack.pack(items(*[30] * 12))
    assert [i.key for d in discs for i in d.items] == [f"f{n}" for n in range(12)]
    assert all(d.vbr >= pack.MIN_VBR for d in discs)
    assert len(discs) > 1


def test_pack_closes_disc_at_the_floor():
    # 3 x 30 min fits above 4000 kbps; adding a 4th would not (about 4.5 vs 3.6 Mbps for 7 episodes)
    d = pack.pack(items(*[30] * 20), min_vbr=5000)
    for disc in d[:-1]:
        trial = pack.video_kbps(disc.seconds + 30 * MIN, pack.SL_BYTES)
        assert trial < 5000


def test_short_disc_is_capped_at_max_vbr():
    d = pack.pack(items(10))
    assert d[0].vbr == pack.MAX_VBR


def test_single_file_too_long_is_refused():
    with pytest.raises(pack.PackError, match="floor"):
        pack.pack(items(400))


def test_dual_layer_holds_more():
    one = pack.pack(items(*[30] * 10))
    two = pack.pack(items(*[30] * 10), capacity=pack.DL_BYTES)
    assert len(two) < len(one)


def test_disc_aspect_by_runtime():
    d = pack.Disc([pack.Item("a", "a", 100, "4:3"), pack.Item("b", "b", 600, "16:9")])
    assert pack.disc_aspect(d) == "16:9"


def test_geometry_letterbox_and_pillarbox():
    assert encode.geometry(16 / 9, "4:3", "ntsc") == (720, 360)  # wide into 4:3: bars top and bottom
    assert encode.geometry(4 / 3, "16:9", "ntsc") == (540, 480)  # narrow into 16:9: bars at the sides
    assert encode.geometry(4 / 3, "4:3", "pal") == (720, 576)


def test_standard_follows_frame_rate():
    def m(fps, dur):
        return probe.Media(Path("x"), "x", dur, 640, 480, 4 / 3, fps, False, 1, 1)
    assert encode.pick_standard([m(29.97, 100), m(25, 10)]) == "ntsc"
    assert encode.pick_standard([m(25, 100), m(29.97, 10)]) == "pal"


def test_probe_parse_and_aspect():
    data = {"streams": [{"codec_type": "video", "width": 568, "height": 360, "sample_aspect_ratio": "1350:1349",
                         "avg_frame_rate": "2997/100"}, {"codec_type": "audio"}],
            "format": {"duration": "1718.5", "size": "179000000"}}
    m = probe.parse(Path("/x/My_Show - S01E02.mp4"), data)
    assert m.title == "My Show - S01E02" and m.audio_tracks == 1
    assert m.aspect == "16:9" and abs(m.fps - 29.97) < 0.01 and not m.interlaced


def test_natural_sort():
    files = [Path("e10.mp4"), Path("e2.mp4"), Path("e1.mp4")]
    assert [f.name for f in probe.sort_files(files, "natural")] == ["e1.mp4", "e2.mp4", "e10.mp4"]


def test_chapters():
    assert author.chapters(1720, 5) == "0,5:00,10:00,15:00,20:00,25:00"
    assert author.chapters(1720, 0) == "0"
    assert author.chapters(310, 5) == "0"  # nothing within 30 s of the end


def test_authoring_xml_chains_titles():
    root = ET.fromstring(author.authoring_xml([(Path("a.mpg"), 600), (Path("b.mpg"), 600)],
                                              Path("out"), "ntsc", "16:9"))
    posts = [p.text for p in root.iter("post")]
    assert posts == ["jump title 2;"]  # the last title just stops
    assert root.find(".//video").attrib["aspect"] == "16:9"
    assert len(root.findall(".//vob")) == 2


def test_authoring_xml_loop():
    one = ET.fromstring(author.authoring_xml([(Path("a.mpg"), 600)], Path("out"), "ntsc", "16:9", loop=True))
    assert [p.text for p in one.iter("post")] == ["jump title 1;"]
    two = ET.fromstring(author.authoring_xml([(Path("a.mpg"), 600), (Path("b.mpg"), 600)],
                                             Path("out"), "ntsc", "16:9", loop=True))
    assert [p.text for p in two.iter("post")] == ["jump title 2;", "jump title 1;"]


def test_chapter_marks():
    assert author.parse_marks("6,36.3,1:52") == [0.0, 6.0, 36.3, 112.0]
    assert author.marks_str([0.0, 6.0, 112.0]) == "0,0:00:06.0,0:01:52.0"
    root = ET.fromstring(author.authoring_xml([(Path("a.mpg"), 640)], Path("out"), "ntsc", "16:9",
                                              marks=[0.0, 6.0, 112.0]))
    assert root.find(".//vob").attrib["chapters"] == "0,0:00:06.0,0:01:52.0"


def test_shrink_plan():
    assert encode.shrink_plan({1: 100, 2: 200}, 400, 5000) is None
    n, new = encode.shrink_plan({1: 100, 2: 400}, 400, 5000)
    assert n == 2 and new < 5000


def test_volume_id():
    assert author.volume_id("My Show: disc 1") == "MY_SHOW__DISC_1"


UDEV_BLANK = "E: ID_CDROM_MEDIA=1\nE: ID_CDROM_MEDIA_DVD_R=1\nE: ID_CDROM_MEDIA_STATE=blank\n"
UDEV_RW_FULL = "E: ID_CDROM_MEDIA=1\nE: ID_CDROM_MEDIA_DVD_RW=1\nE: ID_CDROM_MEDIA_STATE=complete\n"


def test_media_parsing():
    m = burn.parse_udev(UDEV_BLANK)
    assert (m.state, m.kind, m.rewritable) == ("blank", "DVD_R", False)
    r = burn.parse_udev(UDEV_RW_FULL)
    assert r.rewritable and r.state == "complete"
    assert burn.parse_udev("").state == "none"


def test_write_cmd():
    assert burn.write_cmd(Path("d.iso"), "/dev/sr0", 4) == [
        "growisofs", "-dvd-compat", "-speed=4", "-Z", "/dev/sr0=d.iso"]


def clip(path: Path, size: str, secs: int, fps: int = 30):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={size}:rate={fps}",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(secs), "-c:v", "libx264",
                    "-c:a", "aac", "-shortest", str(path)], check=True)


@needs_ffmpeg
def test_plan_command_on_synthetic_clips(tmp_path):
    for n, size in enumerate(["640x480", "640x480", "1280x720"], 1):
        clip(tmp_path / f"clip {n}.mp4", size, 2)
    out = tmp_path / "m.json"
    assert cli.main(["dvd", "plan", str(tmp_path), "-o", str(out)]) == 0
    mf = json.loads(out.read_text())
    assert mf["standard"] == "ntsc" and len(mf["discs"]) == 1
    d = mf["discs"][0]
    assert [i["title"] for i in d["items"]] == ["clip 1", "clip 2", "clip 3"]
    assert d["aspect"] == "4:3"  # 4 s of 4:3 beats 2 s of 16:9


@needs_ffmpeg
@pytest.mark.parametrize("size,aspect", [("640x480", "4:3"), ("1280x720", "16:9"), ("1280x720", "4:3")])
def test_encode_makes_dvd_compliant_stream(tmp_path, size, aspect):
    src = tmp_path / "in.mp4"
    clip(src, size, 2)
    m = probe.probe(src)
    out = tmp_path / "out.mpg"
    encode.encode(m, out, 3000, aspect, "ntsc")
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(out)],
                       capture_output=True, text=True, check=True)
    streams = {s["codec_type"]: s for s in json.loads(r.stdout)["streams"]}
    v, a = streams["video"], streams["audio"]
    assert (v["codec_name"], v["width"], v["height"]) == ("mpeg2video", 720, 480)
    assert v["display_aspect_ratio"] == aspect and v["r_frame_rate"] == "30000/1001"
    assert (a["codec_name"], a["sample_rate"]) == ("ac3", "48000")


@needs_ffmpeg
def test_pal_encode_from_25fps(tmp_path):
    src = tmp_path / "in.mp4"
    clip(src, "640x480", 2, fps=25)
    out = tmp_path / "out.mpg"
    encode.encode(probe.probe(src), out, 3000, "4:3", "pal")
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,r_frame_rate", "-of", "csv=p=0", str(out)],
                       capture_output=True, text=True, check=True)
    assert r.stdout.strip().rstrip(",") == "720,576,25/1"


@needs_ffmpeg
def test_detect_crop_finds_baked_in_pillarbox(tmp_path):
    src = tmp_path / "boxed.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=480x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "14", "-vf", "pad=640:360:80:0:black",
                    "-c:v", "libx264", "-c:a", "aac", "-shortest", str(src)], check=True)
    m = probe.probe(src)
    assert m.aspect == "16:9"
    c = probe.detect_crop(m)
    assert c and abs(c[0] - 480) <= 4 and c[1] == 360
    m2 = probe.apply_crop(m, c)
    assert m2.aspect == "4:3"
    assert encode.video_filter(m2, "4:3", "ntsc").startswith("crop=")


@needs_ffmpeg
def test_no_crop_on_full_frame(tmp_path):
    src = tmp_path / "full.mp4"
    clip(src, "640x480", 14)
    assert probe.detect_crop(probe.probe(src)) is None


def test_parse_crop():
    assert probe.parse_crop("x crop=480:360:80:0\ncrop=476:360:82:0") == [(480, 360, 80, 0), (476, 360, 82, 0)]
