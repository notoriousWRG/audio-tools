"""Where the sound comes out: this computer (mpv) or one of the Sonos speakers in data/speakers.json. One of them is
active; the page's /api/player routes talk to it. Switching pauses the one that was playing and makes the new one pick up
whatever queue its speaker already has. Stdlib only (soco is imported by sonos.py when a speaker is first used)."""
import json, re
from pathlib import Path

LOCAL = "local"


def load_speakers(path):
    """data/speakers.json -> ([{id, name, ip}], max_volume). Missing or broken file = no speakers (not an error).
    {"speakers": [{"name": "Den", "ip": "192.168.0.132"}], "max_volume": 70}"""
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return [], 70
    out, seen = [], {LOCAL}
    lst = d.get("speakers") if isinstance(d, dict) else None
    for s in lst if isinstance(lst, list) else []:
        if not isinstance(s, dict) or not isinstance(s.get("ip"), str) or not re.fullmatch(r"[\d.]+|[\w.-]+", s["ip"]):
            continue
        name = str(s.get("name") or s["ip"])
        sid = re.sub(r"[^a-z0-9]+", "-", str(s.get("id") or name).lower()).strip("-") or "speaker"
        while sid in seen:
            sid += "-2"
        seen.add(sid)
        out.append({"id": sid, "name": name, "ip": s["ip"]})
    mv = d.get("max_volume", 70) if isinstance(d, dict) else 70
    return out, (mv if isinstance(mv, int) and 0 < mv <= 100 else 70)


class Outputs:
    def __init__(self, local, speakers, make, max_volume=70):
        """local: the mpv Player. speakers: from load_speakers. make(speaker dict) -> a SonosPlayer (called once per
        speaker, the first time it is picked)."""
        self.local, self.speakers, self.make, self.max_volume = local, {s["id"]: s for s in speakers}, make, max_volume
        self.made = {}
        self.active = LOCAL

    @property
    def current(self):
        return self.get(self.active)

    def get(self, oid):
        if oid == LOCAL:
            return self.local
        if oid not in self.speakers:
            raise ValueError(f"no such output: {oid}")
        if oid not in self.made:
            self.made[oid] = self.make(self.speakers[oid])
        return self.made[oid]

    def listing(self):
        return {"active": self.active,
                "outputs": [{"id": LOCAL, "name": "this computer", "kind": "local"}]
                           + [{"id": i, "name": s["name"], "kind": "sonos"} for i, s in self.speakers.items()]}

    def volmax(self):
        return 130 if self.active == LOCAL else self.max_volume

    def select(self, oid):
        if oid == self.active:
            return
        new, old = self.get(oid), self.current
        if hasattr(new, "probe"):
            new.probe()                                    # unreachable speaker: say so here and stay where we are
        try:
            s = old.status()
            if not s.get("idle") and not s.get("pause"):
                old.action("toggle")                       # two outputs must never play at once
        except Exception:
            pass
        new.qver = max(new.qver, old.qver) + 1             # the page refetches the queue when this number changes
        if hasattr(new, "adopt"):
            try:
                new.adopt()
            except Exception:
                pass
        self.active = oid

    def stop(self):
        for p in [self.local, *self.made.values()]:
            try:
                p.stop()
            except Exception:
                pass
