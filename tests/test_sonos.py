"""rune-sync sonos: SonosPlayer keeps our queue and the speaker's queue in lockstep. Offline, against a fake zone
(the real thing was checked against a Play:1; see PLAN.md)."""
import sys
from pathlib import Path

import pytest

pytest.importorskip("soco")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import sonos  # noqa: E402


class FakeUPnPError(Exception):
    pass


FakeUPnPError.__name__ = "SoCoUPnPException"


class FakeAV:
    def __init__(self, z):
        self.z = z

    def ReorderTracksInQueue(self, args):
        a = dict(args)
        s, ib = a["StartingIndex"] - 1, a["InsertBefore"] - 1      # UPnP: 1-based, InsertBefore in the old numbering
        item = self.z.q.pop(s)
        self.z.q.insert(ib - 1 if ib > s else ib, item)


class FakeZone:
    def __init__(self):
        self.q, self.cur, self.state, self.pos = [], None, "STOPPED", "0:00:00"      # q: list of uris; cur: uri playing
        self.volume, self.play_mode, self.avTransport = 12, "REPEAT_ALL", FakeAV(self)
        self.calls = []

    @property
    def queue_size(self): return len(self.q)

    def get_queue(self, start=0, max_items=100):
        return [type("Q", (), {"resources": [type("R", (), {"uri": u})()]})() for u in self.q[start:start + max_items]]

    def clear_queue(self): self.q, self.cur = [], None
    def add_multiple_to_queue(self, items): self.q += [i.resources[0].uri for i in items]
    def add_to_queue(self, item, position=0): self.q.insert(position - 1 if position else len(self.q), item.resources[0].uri)
    def remove_from_queue(self, i): self.q.pop(i)
    def remove_range_from_queue(self, start, n): del self.q[start:start + n]
    def play_from_queue(self, i): self.cur, self.state = self.q[i], "PLAYING"
    def play(self): self.state = "PLAYING"
    def pause(self): self.state = "PAUSED_PLAYBACK"
    def stop(self): self.state = "STOPPED"
    def seek(self, t): self.calls.append(("seek", t))

    def _idx(self): return self.q.index(self.cur)

    def next(self):
        if self._idx() == len(self.q) - 1:
            raise FakeUPnPError("701")
        self.cur = self.q[self._idx() + 1]

    def previous(self):
        if self._idx() == 0:
            raise FakeUPnPError("701")
        self.cur = self.q[self._idx() - 1]

    def get_current_transport_info(self): return {"current_transport_state": self.state}

    def get_current_track_info(self):
        if self.cur not in self.q:
            return {"uri": "", "position": "0:00:00", "duration": "0:00:00"}
        return {"uri": self.cur, "playlist_position": str(self._idx() + 1), "position": self.pos, "duration": "0:03:20"}


class FakeCast:
    base = "http://h:1/m/t/"
    def url(self, rel): return f"{self.base}{rel}"
    def art_url(self, d): return f"http://h:1/a/t/{d}"
    def resolve_audio(self, rel): return Path(rel) if rel.endswith(".flac") else None
    def stop(self): self.stopped = True


@pytest.fixture
def pl():
    z = FakeZone()
    return sonos.SonosPlayer("/m", "1.2.3.4", zone=z, cast=FakeCast(), meta=lambda r: {"title": r, "artist": "A", "dur": 200})


R = [f"A/B/0{i}.flac" for i in range(1, 6)]


def names(p): return [u.rsplit("/", 1)[1] for u in p.z.q]
def ours(p): return [r.rsplit("/", 1)[1] for r in p.queue]


def lockstep(p):
    assert names(p) == ours(p) and len(p.seq) == len(p.queue)


def test_play_loads_queue_and_resets_mode(pl):
    pl.play(R, 2)
    lockstep(pl)
    assert pl.z.cur.endswith("03.flac") and pl.z.play_mode == "NORMAL" and pl.qver == 1
    s = pl.status()
    assert (s["pos"], s["idle"], s["pause"], s["dur"], s["qlen"]) == (2, False, False, 200, 5)


def test_bad_id_touches_nothing(pl):
    with pytest.raises(ValueError):
        pl.play([R[0], "A/B/nope.txt"])
    assert pl.z.q == [] and pl.qver == 0


def test_enqueue_end_next_and_when_idle(pl):
    pl.enqueue(R[:2])                       # nothing playing: same as play
    assert pl.z.cur.endswith("01.flac")
    pl.enqueue([R[4]])
    pl.enqueue([R[2], R[3]], nxt=True)
    assert ours(pl) == ["01.flac", "03.flac", "04.flac", "02.flac", "05.flac"]
    lockstep(pl)


@pytest.mark.parametrize("i,j", [(0, 4), (4, 0), (1, 3), (3, 1), (2, 2), (1, 2), (2, 1)])
def test_move(pl, i, j):
    pl.play(R)
    want = list(R)
    want.insert(j, want.pop(i))
    pl.move(i, j)
    assert pl.queue == want
    lockstep(pl)


def test_move_playing_track_is_followed(pl):
    pl.play(R, 0)
    pl.move(0, 3)
    assert pl.status()["pos"] == 3


def test_remove(pl):
    pl.play(R, 3)
    pl.remove(0)
    lockstep(pl)
    assert pl.status()["pos"] == 2
    with pytest.raises(ValueError):
        pl.remove(9)


def test_shuffle_on_keeps_playing_track_first_and_off_restores(pl):
    pl.play(R, 2)
    pl.set_shuffle(True)
    lockstep(pl)
    assert pl.queue[0] == R[2] and sorted(pl.queue) == R and pl.status()["pos"] == 0
    pl.set_shuffle(False)
    lockstep(pl)
    assert pl.queue == R and pl.status()["pos"] == 2


def test_shuffle_play_starts_with_the_picked_track(pl):
    pl.set_shuffle(True)
    pl.play(R, 3)
    assert pl.queue[0] == R[3] and sorted(pl.queue) == R
    lockstep(pl)


def test_toggle_next_prev(pl):
    pl.play(R, 0)
    pl.action("toggle"); assert pl.status()["pause"] is True
    pl.action("toggle"); assert pl.status()["pause"] is False
    pl.action("prev")                                      # at the start: tolerated, restarts
    assert pl.status()["pos"] == 0 and ("seek", "0:00:00") in pl.z.calls
    pl.action("next"); assert pl.status()["pos"] == 1
    pl.z.pos = "0:01:00"
    pl.action("prev"); assert pl.status()["pos"] == 1      # more than 3 s in: restart this track, not the one before
    pl.action("jump", 4)
    pl.action("next"); assert pl.status()["pos"] == 4      # at the end: tolerated


def test_volume_is_capped(pl):
    pl.max_volume = 50
    pl.action("volume", 130)
    assert pl.z.volume == 50
    pl.action("volume", -5)
    assert pl.z.volume == 0
    assert pl.status()["vol"] == 0


def test_clear_and_idle_status(pl):
    pl.play(R)
    pl.action("clear")
    assert pl.queue == [] and pl.z.q == []
    assert pl.status()["idle"] is True and pl.status()["pos"] == -1


def test_something_else_playing_is_idle(pl):
    pl.play(R)
    pl.z.cur = "x-sonos-spotify:abc"                       # someone started Spotify from the Sonos app
    pl.z.q.append(pl.z.cur)
    assert pl.status()["idle"] is True


def test_stop_pauses_and_stops_listener(pl):
    cast = pl._cast
    pl.play(R)
    pl.stop()
    assert pl.z.state == "PAUSED_PLAYBACK" and cast.stopped and pl._cast is None


def test_time_helpers():
    assert sonos.hms(3725) == "1:02:05" and sonos.hms(None) == "0:00:00"
    assert sonos.secs("0:03:20") == 200 and sonos.secs("NOT_IMPLEMENTED") == 0 and sonos.secs(None) == 0


# ---------- taking over the speaker's queue ----------
def test_restart_adopts_queue_with_same_urls(pl):
    pl.play(R, 2)
    fresh = sonos.SonosPlayer("/m", "1.2.3.4", zone=pl.z, cast=FakeCast(), meta=pl.meta)        # rune-sync restarted
    assert fresh.queue == []
    s = fresh.status()                                     # the first poll notices the queue size differs and adopts
    assert fresh.queue == R and (s["pos"], s["idle"], s["qlen"]) == (2, False, 5)
    lockstep(fresh)
    fresh.set_shuffle(True)                                # and it is fully usable
    lockstep(fresh)


def test_adopt_with_old_token_relays_and_keeps_place(pl):
    pl.play(R, 3)
    old = FakeCast(); old.base = "http://h:1/m/OLD/"
    pl.z.q = [old.url(r) for r in R]
    pl.z.cur = pl.z.q[3]; pl.z.pos = "0:01:10"
    fresh = sonos.SonosPlayer("/m", "1.2.3.4", zone=pl.z, cast=FakeCast(), meta=pl.meta)
    assert fresh.adopt() is True
    assert fresh.queue == R and all(u.startswith("http://h:1/m/t/") for u in pl.z.q)      # laid again with live URLs
    assert pl.z.cur.endswith("04.flac") and ("seek", "0:01:10") in pl.z.calls
    lockstep(fresh)


def test_relay_of_a_paused_speaker_stays_paused(pl):
    pl.play(R, 1)
    old = FakeCast(); old.base = "http://h:1/m/OLD/"
    pl.z.q = [old.url(r) for r in R]; pl.z.cur = pl.z.q[1]; pl.z.state = "PAUSED_PLAYBACK"
    fresh = sonos.SonosPlayer("/m", "1.2.3.4", zone=pl.z, cast=FakeCast(), meta=pl.meta)
    fresh.adopt()
    assert pl.z.state == "PAUSED_PLAYBACK" and pl.z.cur.endswith("02.flac")


def test_someone_elses_queue_is_left_alone(pl):
    pl.z.q = ["x-sonos-spotify:track1", "x-sonos-spotify:track2"]
    pl.z.cur = pl.z.q[0]
    assert pl.adopt() is False and pl.queue == [] and pl.z.q == ["x-sonos-spotify:track1", "x-sonos-spotify:track2"]
    calls = []
    orig = pl.adopt
    pl.adopt = lambda: calls.append(1) or orig()
    pl.status(); pl.status()
    assert calls == []                                     # same foreign size: not re-read every poll
    pl.z.q.append("x-sonos-spotify:track3")
    pl.status()
    assert calls == [1]


def test_queue_changed_elsewhere_is_picked_up(pl):
    pl.play(R[:3])
    pl.z.q.append(pl.cast.url(R[4]))                       # added from another controller
    pl.status()
    assert pl.queue == R[:3] + [R[4]]
    pl.z.q.append("x-sonos-spotify:zzz")                   # now it is mixed with something not ours
    s = pl.status()
    assert pl.queue == [] and s["idle"] is True


def test_adopt_reads_long_queues_in_pages(pl):
    many = [f"A/B/{i:04d}.flac" for i in range(450)]
    pl.z.q = [pl.cast.url(r) for r in many]
    assert pl.adopt() and pl.queue == many
