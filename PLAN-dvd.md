# discrip dvd: video files to playable DVD-Video discs

General-purpose: any folder of video files in, standard DVD-Video discs out. Nothing here is tuned
to a particular show.

## Rules
- Output is DVD-Video (MPEG-2 + AC-3, `VIDEO_TS`) that plays in ordinary players.
- Never split a file across discs. Order is the input order (`--sort name|natural|mtime|manifest`).
- Disc capacity is a setting (single layer 4.7 GB default, dual layer 8.5 GB).
- A bitrate floor (`--min-vbr`, default 4000 kbps) decides when a disc is full. A file that
  can't fit alone above the floor is refused with a clear message.
- One standard (NTSC or PAL) per run, from the sources' frame rates unless `--standard` is given.
- One aspect (4:3 or 16:9) per disc, from the longest-running aspect unless `--aspect` is given.
  Others are letterboxed or pillarboxed. (One titleset per disc keeps playback chaining simple.)
- Titles come from file names (extension removed) or the manifest.
- The blank DVD-R is single-use: nothing is burned until the ISO has been built and checked.

## Modules (`discrip/dvd/`)
probe.py (ffprobe), pack.py (pure packing + bitrate math), encode.py (ffmpeg),
author.py (dvdauthor XML, ISO), burn.py (growisofs), cli.py.

## Milestones
- D1: probe, manifest, packing function, tests. No encoding.
- D2: encode and author; produce an ISO that plays in `mpv`.
- D3: burn, verify, `--copies`.
- D4: menu templates, subtitles, extra audio tracks, dual layer.

## Test source
Real-video tests use season 21 of the Mister Rogers collection (colour), not the early
black-and-white seasons. Synthetic ffmpeg clips cover everything else.
