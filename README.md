<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/abridgerr-logo-dark-bg.svg">
    <img alt="Abridgerr" src="assets/abridgerr-logo.svg" width="520">
  </picture>
</p>

Abridgerr is a self-hosted companion for Radarr, Sonarr, and Plex/Jellyfin that generates abridged versions of your movies and TV shows in separate libraries. Your original files are never modified.

## What this is (and why some people hate it)

If you mention speeding up movies on Reddit, you will get downvoted. Plenty of people feel pacing is untouchable, and for movies you really love, they have a point. Keep watching those at 1x in your normal library.

This project is for everything else sitting on your watchlist: the 2h 40m movie you are mildly curious about on a weeknight, the 6-season show you want to get through without spending 50 hours on it, or a rewatch before a sequel comes out.

Podcast players have had Smart Speed and silence trimming for years, and Plex and Jellyfin already let you speed up a whole movie uniformly. The problem with uniform playback speed is that dialogue hits a ceiling fast: past ~1.25x conversations feel rushed, so you cannot speed up the quiet, non-dialogue stretches any further without ruining the talking parts.

Abridgerr decouples dialogue speed from non-dialogue speed. It uses the subtitle track (including automatic OCR for Blu-ray PGS subtitles) to separate dialogue from everything else, then pre-encodes the file onto a constant 59.94 fps (`60000/1001`) timeline:

- Dialogue plays at 1.25x with pitch preserved and subtitles resynced. After about a minute your brain adjusts and it sounds natural.
- Non-dialogue stretches (walking shots, transitions, quiet pauses, credits) accelerate independently to 2.5x (`Medium`) or 5x (`Heavy`).
- Playback stays smooth with zero extra client CPU overhead. Because the output is a standard constant-frame-rate 59.94 fps file built with exact integer frame ratios, it matches standard 59.94 Hz TVs and monitors natively and direct-plays on any Plex or Jellyfin client without stutter or transcoding.

Nothing is cut out. Every line, shot, and performance is still there, usually in 40% to 60% less time.

## Speed profiles

| Profile | Dialogue | Non-dialogue | Notes |
|---|---|---|---|
| Off | - | - | Skipped (removes any output and cached versions) |
| Original | 1x | 1x | Zero-byte hardlink to untouched source (instant switch, 0 extra space) |
| Light | 1.25x | 1.25x | Uniform pace, ~20% shorter |
| Medium | 1.25x | 2.5x | Better for horror, thrillers, and action |
| Heavy | 1.25x | 5x | Best for dialogue-heavy dramas and comedies |

Multipliers above are for standard 23.976 fps sources. 25 fps, 29.97 fps, and 50/59.94/60 fps sources are scaled onto exact small-integer frame ratios on the 59.94 fps grid so audio and video stay in sync over long runtimes.

## What it does

- **Web UI on port 5656:** Syncs your movies and TV shows from your existing Radarr and Sonarr instances, with show/season/episode speed overrides, poster and table views, bulk editing, URL routing (`/movies/{tmdb_id}`, `/shows/{tvdb_id}`), and live SSE encode progress and logs.
- **Ratings and triage info:** Pulls IMDb (rating + vote count), Rotten Tomatoes Critics and Audience scores, genres, and digital release dates, plus optional personalized MovieLens predictions (0-10 scale via a mounted `cookies.txt` file).
- **Opening studio logo screenshots:** Scans the first 45 seconds of each movie and grabs the first stable studio logo frame (Universal, Warner Bros., Sony, MGM, Netflix, etc.) so you can see who actually distributed the film instead of whatever minor production company shows up in TMDB metadata.
- **Timeline and busyness analysis:** Background queued analysis (including `pgsrip`/Tesseract OCR for image-based PGS subtitles) estimates exact Light/Medium/Heavy runtimes and plots audio loudness, transients, MKV bitrate complexity, and keyframe/cut density. A "Dim dialog" toggle lets you inspect only what happens during the sped-up gaps so you can tell whether Heavy will ruin an action or horror movie.
- **Auto-speed rules:** First-match-wins rules based on MovieLens, IMDb, RT Critics/Audience, genre, runtime, or busy-gap minutes (for example: MovieLens >= 7.0 -> Medium, otherwise Heavy). New downloads wait for ratings and analysis before queueing, and manual overrides are never overwritten.
- **Mid-watch speed switching and Plex cursor remapping:** If you start watching a movie in Heavy or Medium and a sequence feels too fast, switch it to a slower speed or even **Original (1x)** (an instant zero-byte hardlink to the untouched source file). Abridgerr keeps encoded speeds as hidden dotfiles (`.ORIGINAL_NAME.ABRIDGED.HEAVY.HEVC.mkv`, which Plex and Jellyfin ignore) so switching back is instant. It also reads your current Plex watch position from your library, calculates the matching timestamp in the new speed (including `1x <-> Medium/Heavy`) from the exact segment boundaries, refreshes only that folder in Plex, sets Plex's native **Edition** tag (`Abridged Light`, `Abridged Medium`, `Abridged Heavy`, or cleared for `Original`), and moves your resume cursor to the same frame. Clicking **Re-abridge** deletes all cached speed versions and encodes fresh.
- **Delete and block in Radarr:** Remove a movie and its files in Radarr and add an Import Exclusion directly from the movie drawer (with confirmation).
- **Single-pass hardware encoding:** Automatically probes `qsv -> vaapi -> nvenc -> cpu`, streams decoded frames through an exact integer frame scheduler into one continuous 10-bit HEVC (`Main 10`, Q20) encode with B-frames and matched streaming audio (no segment boundaries, no concat stutter, low constant RAM), and moves the finished `.mkv` into place atomically.

## Quick start

1. Copy [`docker-compose.example.yml`](docker-compose.example.yml) to `docker-compose.yml` and set your media mount, `RADARR_URL`/`RADARR_API_KEY`, and `MOVIES_OUTPUT_DIR` (plus `SONARR_*` and `SHOWS_OUTPUT_DIR` if you want TV shows).
2. Mount a local SSD/NVMe directory to `/scratch` for intermediate encode and mux files.
3. Add the output directories to Plex or Jellyfin as separate libraries (for example, `Abridged Movies` and `Abridged Shows`) alongside your regular libraries.
4. Run `docker compose up -d` and open `http://<host>:5656/`.

## Output naming and speed caching

Output files mirror your source folder layout under `MOVIES_OUTPUT_DIR` and `SHOWS_OUTPUT_DIR`:

```text
<Folder>/<ORIGINAL_NAME>.ABRIDGED.<SPEED>.<CODEC>.mkv
```

Output is `.mkv` with native UTF-8 SRT subtitles, where `<CODEC>` is `HEVC` or `H264`. Because video and audio are encoded in a single continuous pass locked to exact frame counts, A/V sync stays tight across full-length movies without timestamp drift.

When you switch speeds on an already abridged title, the old file is renamed to `.<ORIGINAL_NAME>.ABRIDGED.<OLD_SPEED>.<CODEC>.mkv` so you can switch back without re-encoding. **Re-abridge**, **Off**, **Delete**, and Radarr/Sonarr file upgrades delete all hidden cached versions.

## Environment variables

All paths are inside the container.

| Variable | Description |
|---|---|
| `PUID` / `PGID` | User and group ID the container runs as (default `1000`/`1000`). |
| `TZ` | Timezone, e.g. `Europe/Madrid` (default `Etc/UTC`). |
| `RADARR_URL` / `RADARR_API_KEY` | Your Radarr instance. |
| `MOVIES_OUTPUT_DIR` | Output folder for abridged movies. Required when `RADARR_URL` is set (`RADARR_ROOT_FOLDER` still accepted as fallback). |
| `MOVIES_EXTRA_ARGS` | Optional extra CLI flags passed to `abridge.py` for movies. |
| `SONARR_URL` / `SONARR_API_KEY` / `SHOWS_OUTPUT_DIR` / `SHOWS_EXTRA_ARGS` | Same for TV shows from Sonarr (`SONARR_ROOT_FOLDER` still accepted as fallback). |
| `MIN_FREE_GB` | Pause starting new encodes when `/scratch` or the output filesystem has less free space than this (default `0`, editable in Settings). |
| `SCRATCH_FOLDER` | Optional override for the scratch path (default `/scratch`). |
| `ABRIDGERR_PORT` | Web UI port (default `5656`). |
| `ENCODER` | Default encoder: `auto` (`qsv`, `vaapi`, `nvenc`, `cpu`), `qsv`, `vaapi`, `nvenc`, or `cpu`. |
| `VIDEO_CODEC` | Default video codec: `hevc` (10-bit Main 10 when supported, default) or `h264`. |
| `VIDEO_QUALITY` | Default constant-quality target (QSV `global_quality` / VAAPI `qp` / NVENC `cq` / CPU `crf`, default `20`). |
| `PLEX_URL` / `PLEX_TOKEN` | Optional Plex server for targeted abridged-library refreshes and watch-cursor remapping on speed switches. |
| `JELLYFIN_URL` / `JELLYFIN_API_KEY` | Optional Jellyfin server to refresh when an encode completes. |
| `MOVIELENS_COOKIES_FILE` | Optional path to a MovieLens cookies file containing `ml4_session` (Netscape `cookies.txt`, JSON export, or plain `ml4_session=...`; default `/config/movielens_cookies.txt`). |

## Hardware encoding

`auto` probes hardware encoders on startup (`qsv`, `vaapi`, `nvenc`, `cpu`), switches to software decode + hardware encode on codecs where hardware decode is unreliable (such as VC-1), and falls back automatically (`hw_decode -> sw_decode -> vaapi -> cpu`) without changing your chosen codec (`hevc`/`h264`).

- **Intel QSV / VAAPI and AMD VAAPI:** pass `/dev/dri:/dev/dri` in compose. `entrypoint.sh` automatically grants the container user access to the host render group.
- **NVIDIA NVENC:** install the NVIDIA Container Toolkit on the host and set `runtime: nvidia`, `NVIDIA_VISIBLE_DEVICES=all`, and `NVIDIA_DRIVER_CAPABILITIES=all`.
- **CPU:** always available (`libx264` / `libx265`).

## Running `abridge.py` standalone

```bash
python3 app/abridge.py input.mkv output-folder/ --speed heavy --lang eng --embed-subs
```

Run `python3 app/abridge.py --help` for all options.
