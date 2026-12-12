"""One GitHub issue per playlist for tracks not in the library.

    python3 playlist-match/issues.py [REPORT.json] [playlist_slug ...]   (needs gh, label "missing-tracks")
"""
import json, re, subprocess, sys, time
args = sys.argv[1:]
UPDATE = bool(args and args[0] == "--update")
report = args.pop(0) if args and args[0].endswith(".json") else "report.json"
r = {} if UPDATE else json.load(open(report))
def pretty(k): return re.sub(r"\s+"," ",k.replace("_"," ")).strip().title().replace("(Clean)","(clean)")
only = args
for k, v in r.items():
    if not v["total"] or not v["missing"]: continue
    if only and k not in only: continue
    name = pretty(k)
    unc = {m["uri"] for m in v["uncertain"]}
    lines = [f"Spotify playlist **{name}** (`{k}.csv`): {len(v['matched'])} of {v['total']} tracks are in the library; "
             f"these {len(v['missing'])} are not.", ""]
    for m in v["missing"]:
        note = " _(library only has a different-length version)_" if m["uri"] in unc else ""
        lines.append(f"- [ ] {m['artist']} – {m['title']} _({m['album']})_{note}")
    lines += ["", "Playlists written to `_playlists/` skip these tracks; re-run the match after acquiring them."]
    title = f"Missing tracks: {name} ({len(v['missing'])} of {v['total']})"
    out = subprocess.run(["gh","issue","create","--repo","notoriousWRG/audio-tools","--title",title,
                          "--body","\n".join(lines),"--label","missing-tracks"],capture_output=True,text=True)
    print(k, out.stdout.strip() or out.stderr.strip()); time.sleep(1.5)


# ---- update mode: python3 playlist-match/issues.py --update REPORT.json
# Rewrites the existing "Missing tracks: ..." issues (matched by playlist name) after a re-run.
def update(report):
    r = json.load(open(report))
    by_name = {pretty(k): (k, v) for k, v in r.items()}
    ls = subprocess.run(["gh", "issue", "list", "--repo", "notoriousWRG/audio-tools", "--label", "missing-tracks",
                         "--state", "open", "--limit", "200", "--json", "number,title"],
                        capture_output=True, text=True, check=True).stdout
    for i in json.loads(ls):
        m = re.match(r"Missing tracks: (.*) \(\d+ of \d+\)$", i["title"])
        if not m or m.group(1) not in by_name:
            print("skip", i["number"], i["title"]); continue
        name = m.group(1); k, v = by_name[name]
        if v["missing"]:
            lines = [f"Spotify playlist **{name}** (`{k}.csv`): {len(v['matched'])} of {v['total']} tracks are in the library; "
                     f"these {len(v['missing'])} are not.", ""]
            lines += [f"- [ ] {x['artist']} – {x['title']} _({x['album']})_" for x in v["missing"]]
            lines += ["", "Tracks with a close-but-not-identical name or different length count as matched. "
                      "Re-run the match after acquiring these."]
        else:
            lines = [f"Spotify playlist **{name}** (`{k}.csv`): all {v['total']} tracks are in the library."]
        title = f"Missing tracks: {name} ({len(v['missing'])} of {v['total']})"
        out = subprocess.run(["gh", "issue", "edit", str(i["number"]), "--repo", "notoriousWRG/audio-tools",
                              "--title", title, "--body", "\n".join(lines)], capture_output=True, text=True)
        print(i["number"], title, "->", "ok" if out.returncode == 0 else out.stderr.strip()); time.sleep(1.0)


if args and args[0] == "--update":
    update(args[1] if len(args) > 1 else "report.json")
