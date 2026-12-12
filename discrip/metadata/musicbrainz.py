"""MusicBrainz lookup by disc ID and Cover Art Archive URLs."""
import musicbrainzngs as mb

USER_AGENT = ("discrip", "0.1", "wkgreen13@gmail.com")


class NoMatch(Exception):
    pass


def lookup(mb_discid: str) -> dict:
    """Return {'mbid', 'title', 'artist', 'year', 'disc', 'disc_total', 'tracks', 'secondary_types', 'cover'}.

    musicbrainzngs rate-limits to 1 request/second by default.
    Raises NoMatch when the disc is unknown, mb.WebServiceError on network trouble.
    """
    mb.set_useragent(*USER_AGENT)
    try:
        res = mb.get_releases_by_discid(mb_discid, includes=["artists", "recordings", "release-groups"])
    except mb.ResponseError as e:
        if getattr(e.cause, "code", None) == 404:
            raise NoMatch from e
        raise
    releases = res.get("disc", {}).get("release-list", [])
    if not releases:
        raise NoMatch
    return parse_release(releases[0], mb_discid)


def parse_release(rel: dict, mb_discid: str) -> dict:
    out = {
        "mbid": rel["id"],
        "title": rel.get("title", ""),
        "artist": rel.get("artist-credit-phrase", ""),
        "year": (rel.get("date") or "")[:4],
        "disc": None,
        "disc_total": len(rel.get("medium-list", [])) or None,
        "tracks": [],
        "secondary_types": [],
        "cover": None,
    }
    rg = rel.get("release-group", {})
    out["secondary_types"] = list(rg.get("secondary-type-list", []))
    if rg.get("primary-type"):
        out["primary_type"] = rg["primary-type"]
    if rel.get("cover-art-archive", {}).get("front") == "true":
        out["cover"] = f"https://coverartarchive.org/release/{rel['id']}/front"
    for medium in rel.get("medium-list", []):
        if any(d.get("id") == mb_discid for d in medium.get("disc-list", [])):
            out["disc"] = int(medium.get("position", 1))
            out["tracks"] = [t["recording"]["title"] if "recording" in t else t.get("title", "")
                             for t in medium.get("track-list", [])]
    return out
