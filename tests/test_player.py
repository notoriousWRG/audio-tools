"""rune-sync web player queue + shuffle (#86), against a real mpv with generated silent tracks."""
import shutil, subprocess, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import library  # noqa: E402

pytestmark = pytest.mark.skipif(not (shutil.which("mpv") and shutil.which("ffmpeg")), reason="needs mpv and ffmpeg")
N = 6


@pytest.fixture
def pl(tmp_path):
    for i in range(N):
        subprocess.run(["ffmpeg", "-v", "quiet", "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono", "-t", "60",
                        str(tmp_path / f"t{i}.wav")], check=True)
    p = library.Player(tmp_path)
    p.rels = [f"t{i}.wav" for i in range(N)]
    yield p
    p.stop()


def mpv_names(p):
    return [Path(e["filename"]).name for e in p.cmd("get_property", "playlist")]


def test_mpv_and_queue_agree_through_every_operation(pl):
    r = pl.rels
    pl.play(r[:3])
    pl.enqueue([r[3]])                       # end
    pl.enqueue([r[4]], nxt=True)             # right after the playing track
    assert pl.queue == [r[0], r[4], r[1], r[2], r[3]] == mpv_names(pl)
    pl.move(0, 3); assert pl.queue == [r[4], r[1], r[2], r[0], r[3]] == mpv_names(pl)
    pl.move(3, 1); assert pl.queue == [r[4], r[0], r[1], r[2], r[3]] == mpv_names(pl)
    pl.remove(2);  assert pl.queue == [r[4], r[0], r[2], r[3]] == mpv_names(pl)
    with pytest.raises(ValueError):
        pl.remove(9)


def test_shuffle_mixes_what_is_to_come_and_off_restores_it(pl):
    pl.play(pl.rels)
    first = pl.queue[0]
    for _ in range(5):                       # a shuffle can land on the original order: try a few times
        pl.set_shuffle(True)
        if pl.queue[1:] != pl.rels[1:]:
            break
    assert pl.queue[0] == first and sorted(pl.queue) == sorted(pl.rels) and pl.queue == mpv_names(pl)
    assert pl.queue[1:] != pl.rels[1:]
    assert pl.status()["shuffle"] is True
    pl.set_shuffle(False)
    assert pl.queue == pl.rels == mpv_names(pl) and pl.status()["shuffle"] is False


def test_play_while_shuffled_starts_on_the_picked_track(pl):
    pl.set_shuffle(True)
    pl.play(pl.rels, start=3)
    assert pl.queue[0] == pl.rels[3] and sorted(pl.queue) == sorted(pl.rels) == sorted(mpv_names(pl))
