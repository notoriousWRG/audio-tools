"""rune-sync outputs: speaker config parsing and switching between this computer and a speaker."""
import json, sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import outputs  # noqa: E402


class P:
    def __init__(self, name, playing=False, reachable=True):
        self.name, self.playing, self.reachable, self.qver, self.log, self.adopted = name, playing, reachable, 0, [], 0

    def status(self): return {"idle": not self.playing, "pause": not self.playing, "qver": self.qver}
    def action(self, a, v=None): self.log.append(a); self.playing = False if a == "toggle" else self.playing
    def stop(self): self.log.append("stop")
    def probe(self):
        if not self.reachable:
            raise OSError("no route")
    def adopt(self): self.adopted += 1


def mk(tmp_path, body):
    f = tmp_path / "s.json"
    f.write_text(body if isinstance(body, str) else json.dumps(body))
    return outputs.load_speakers(f)


def test_load_speakers(tmp_path):
    spk, mv = mk(tmp_path, {"speakers": [{"name": "Den", "ip": "192.168.0.132"}, {"name": "Den", "ip": "10.0.0.2"},
                                         {"ip": "10.0.0.3"}, {"name": "x"}, "junk", {"name": "Local", "ip": "1.1.1.1", "id": "local"}],
                            "max_volume": 40})
    assert mv == 40 and [s["id"] for s in spk] == ["den", "den-2", "10-0-0-3", "local-2"]
    assert spk[0] == {"id": "den", "name": "Den", "ip": "192.168.0.132"}


@pytest.mark.parametrize("body", ["not json", "[]", '{"speakers": 5}', {"max_volume": 900}])
def test_load_speakers_bad_input_means_none(tmp_path, body):
    assert mk(tmp_path, body) == ([], 70)
    assert outputs.load_speakers(tmp_path / "missing.json") == ([], 70)


def make_outs(den=None):
    local, den = P("local", playing=True), den or P("den")
    return outputs.Outputs(local, [{"id": "den", "name": "Den", "ip": "1.2.3.4"}], lambda s: den, 55), local, den


def test_listing_and_volmax():
    o, _, _ = make_outs()
    assert [x["id"] for x in o.listing()["outputs"]] == ["local", "den"] and o.listing()["active"] == "local"
    assert o.volmax() == 130
    o.select("den")
    assert o.volmax() == 55 and o.listing()["active"] == "den"


def test_select_pauses_old_bumps_qver_and_adopts():
    o, local, den = make_outs()
    local.qver = 7
    o.select("den")
    assert local.log == ["toggle"] and den.qver == 8 and den.adopted == 1 and o.current is den
    den.playing = True
    o.select("local")
    assert den.log == ["toggle"] and local.qver == 9 and o.current is local


def test_unreachable_speaker_changes_nothing():
    o, local, den = make_outs(P("den", reachable=False))
    with pytest.raises(OSError):
        o.select("den")
    assert o.active == "local" and local.playing is True and local.log == []


def test_unknown_output_and_same_output():
    o, local, _ = make_outs()
    with pytest.raises(ValueError):
        o.select("kitchen")
    o.select("local")
    assert local.log == []


def test_speaker_made_lazily_and_stop_stops_all():
    made = []
    local = P("local")
    o = outputs.Outputs(local, [{"id": "den", "name": "Den", "ip": "x"}], lambda s: made.append(1) or P("den"))
    assert made == []
    o.select("den"); o.select("local"); o.select("den")
    assert made == [1]
    o.stop()
    assert "stop" in local.log and "stop" in o.made["den"].log
