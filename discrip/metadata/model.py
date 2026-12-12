"""DiscInfo / TrackInfo: every field remembers where its value came from."""
from dataclasses import dataclass, field

TYPES = ("audiobook", "music")
# user-editable fields, in display order
FIELDS = ["type", "title", "artist", "narrator", "publisher", "year", "series", "disc", "disc_total", "genre"]
LABELS = {"artist": "author/artist"}
OPTIONAL = {"narrator", "publisher", "year", "series", "genre", "disc_total"}


@dataclass
class TrackInfo:
    number: int
    title: str
    source: str
    start: int  # LBA
    length: int  # sectors
    artist: str = ""


@dataclass
class DiscInfo:
    values: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)
    tracks: list[TrackInfo] = field(default_factory=list)
    ids: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    cover: str | None = None  # file path or http(s) URL
    cover_source: str = ""
    path_override: str | None = None

    def set(self, name: str, value, source: str):
        self.values[name] = value
        self.sources[name] = source

    def missing(self) -> list[str]:
        """Fields that have no value (author is the one that really matters)."""
        return [f for f in FIELDS if self.values.get(f) in (None, "")]

    @property
    def is_audiobook(self) -> bool:
        return self.values.get("type") == "audiobook"
