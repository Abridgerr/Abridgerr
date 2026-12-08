<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/abridgerr-logo-n-dark-bg.svg">
    <img alt="abridgerr" src="assets/abridgerr-logo-n.svg" width="520">
  </picture>
</p>

Abridged versions of your movies, managed like any other Radarr library.

abridgerr re-encodes a movie onto a fixed 59.94fps (60000/1001) timeline,
speeding up dialog gently (1.25x, still easy to follow) and everything
between dialog much more (2.5x or 5x), and resyncs the subtitles to the new
timeline. How much shorter a film gets depends on how much of it is
dialog.

It comes with **its own Radarr** for abridged movies, built in, and acts as
both that Radarr's indexer and its download client. Requesting an abridged
movie is just adding it there, by hand or through Seerr. Progress,
history and errors show up in Radarr's own Activity pages, like any other
download. The source file comes from your existing Radarr library, which
abridgerr only ever reads.

TV shows work the same way: set `SONARR_URL` and abridgerr also runs **its
own Sonarr**, at `/sonarr` on the same port, fed from your main Sonarr's
library. Everything below that says Radarr or movie applies to Sonarr and
episodes too.

## Why

Many films are worth watching but not worth their full runtime. Some
examples:

- Long epics where you mostly want the story, like *Titanic* (3h14),
  *Avatar: The Way of Water* (3h12) or *Killers of the Flower Moon* (3h26).
- Films you're curious about but not invested in, such as a much-discussed
  drama or the Best Picture nominees before the Oscars.
- Catching up before a sequel, e.g. the last *Mission: Impossible* or
  Marvel film.
- Rewatching something before discussing it or showing it to someone.

Books and audiobooks have had abridged editions for a long time. Unlike a
recap video, an abridged film keeps every line of dialog, the actual
performances and the original shots; only the stretches between dialog go
by faster. On the Heavy profile, a 100-minute film came out at 58 minutes.

abridgerr never modifies the originals, and keeping a movie out of it is a
single delete.

## How it works

Every movie in your main library that has a file also appears in the
abridged Radarr instance, and is abridged there as soon as it arrives,
through an import list abridgerr provides (see "Your library" below). If a
movie isn't one you want abridged, delete it from the abridged instance.

1. A movie arrives in the abridged Radarr instance from the import list
   (or you add one by hand, or request it through Seerr), monitored, with
   a quality profile: **Light**, **Medium** or **Heavy** (see below).
2. That Radarr searches abridgerr's indexer. If your main Radarr has a file
   for the same movie, abridgerr offers one release per speed, named after
   the source file with the speed added before the release group, e.g.
   `Movie.2024.1080p.AMZN.WEB-DL.DDP5.1.H.264.ABRIDGED.HEAVY-GROUP`. The
   abridged file keeps that name, so Radarr reads the same quality,
   edition, PROPER/REPACK and release group from it as it did for the
   source.
   The profile accepts only its own speed.
3. Radarr sends the release to abridgerr's download client, which runs
   `abridge.py` on the source file. Only one encode runs at a time; the
   rest wait in the queue.
4. When it finishes, Radarr imports the result like any completed download.
   If it fails, Radarr marks the download failed and shows abridge.py's
   error in its history.

If a movie isn't in your main library yet, nothing is offered. Radarr's
regular feed check picks it up automatically once the source file arrives.

### Your library

The abridged instance has a "Radarr" import list (the kind normally used
to copy movies from another Radarr instance) pointed at abridgerr, which
answers as if it were your main Radarr but lists only the movies that have
a file. Radarr syncs it on its own every 15 minutes and adds new movies
monitored, on the Heavy profile, searching for them right away: a new
download in your main library is abridged without you doing anything.

To keep a movie from being abridged, delete it from the abridged instance
with **Add List Exclusion** ticked in the delete dialog, so the import list
doesn't add it straight back. It's then listed under **Settings → Import
Lists → List Exclusions**; remove it there to get the movie back.

The list's settings (whether new movies arrive monitored, their profile,
their minimum availability) are only set when abridgerr creates it.
Change them under **Settings → Import Lists → abridgerr** and they stay
changed: for example, set it to add movies unmonitored if you'd rather
pick which ones to abridge. Radarr's own **List Sync Level** (Settings →
Import Lists) decides what happens when a movie leaves your main library;
it's off by default, so the abridged copy stays.

### Speed profiles

| Profile | Dialog | Everything else |
|---|---|---|
| **Light** | 1.25x | 1.25x (the whole film at one speed, 20% shorter) |
| **Medium** | 1.25x | 2.5x |
| **Heavy** | 1.25x | 5x |

The multipliers are for a standard 23.976fps source; other frame rates are
scaled so they land cleanly on the 59.94fps output. Medium suits films that
are action-heavy throughout, where 5x would skip through too much.

To change a movie's speed, change its quality profile. Radarr then treats
the other speed as an upgrade, re-abridges the movie and replaces the file.
Likewise, whenever your main library upgrades a movie, the abridged copy
follows: to a better quality, and to a better-scoring release of the same
quality too, because the speed profiles carry your main Radarr's own
custom formats and scores (see "What abridgerr configures" below).

### Language

abridge.py picks the audio and subtitle tracks by language, using the
movie's original language from your main Radarr. To use another language
for a movie, give it an `abridgerr-lang-<code>` tag in the abridged
instance, e.g. `abridgerr-lang-spa`.

### Failures

A failed encode appears as a failed download, with abridge.py's last error
(see "Logs" below for the rest). Radarr also blocklists the release, so it isn't retried endlessly. To try
again, remove it under **Activity → Blocklist**, or grab it from the
movie's interactive search anyway.

### Short results

Radarr rejects files whose runtime is far below the movie's expected
runtime as "samples", which an abridged short film can be. Such a download
stays in **Activity → Queue** with that warning; import it from there by
hand (manual import), as with any download client.

### Logs

abridgerr writes its logs into its Radarr's own logs folder, in Radarr's
format, so they appear in that Radarr under
**System → Log Files** next to `radarr.txt`:

- `abridgerr.txt`: each job being queued, started, finished or failed,
  with abridge.py's summary (how much dialog and non-dialog time was saved)
  on success, and the last 30 lines of its output on failure.
- `abridgerr.debug.txt`: all of the above plus abridge.py's full output,
  line by line as it runs. Only written while the instance's **Log Level**
  (Settings → General) is Debug or Trace, like `radarr.debug.txt`.

Both roll over at the instance's log size limit, keeping 50 old files, and
Radarr's "Clear log files" button clears them too.

## Requirements

- Docker.
- Your existing Radarr instance (the source library).
- The same media mount in abridgerr as in your main Radarr: abridgerr
  reads source files through the paths your main Radarr reports.
- Optional: a GPU for hardware encoding, Intel or AMD via `/dev/dri`, or
  NVIDIA via the NVIDIA Container Toolkit. Falls back to CPU otherwise. See
  "Hardware encoding" below.

## Setup

1. Copy `docker-compose.example.yml` to `docker-compose.yml`, or add the
   service to your existing stack. Set your media mount path,
   `RADARR_URL` / `RADARR_API_KEY` (your main Radarr) and the folders
   (see "Environment variables" below).
2. `docker compose up -d`. abridgerr starts its Radarr and sets it up; the
   log line `provisioned (indexer, download client, quality profiles, root
   folder, import list)` means it's ready.
3. Open `http://<host>:5656/radarr` and set up the login. Behind a reverse
   proxy, point it at port 5656: the Radarr lives under `/radarr`, and
   redirects keep your proxy's hostname and https.
4. Optional: in Seerr, add it as a second Radarr server (not the default
   one), with URL base `/radarr`, its root folder and a default profile.
   Seerr then lets you choose the speed profile on each request. Its API key
   is in `config/api_key`.

### The built-in Radarr

abridgerr installs Radarr per the [official Linux
guide](https://wiki.servarr.com/radarr/installation/linux) and runs it next
to itself, with its data in `config/radarr`. It only listens inside the
container; port 5656 serves it at `/radarr`. Each build of the abridgerr
image installs the current Radarr release, so Radarr is updated by updating
the image, not from inside Radarr.

### What abridgerr configures

On every startup abridgerr makes sure its Radarr has:

- an indexer and a SABnzbd download client, both named `abridgerr`
- the custom formats `Abridged Light`, `Abridged Medium` and
  `Abridged Heavy`, and the **Light**, **Medium** and **Heavy** quality
  profiles
- a copy of every custom format in your main Radarr, scored in the speed
  profiles as your main Radarr's quality profiles score them (if titles
  there use several profiles that score a format differently, the highest
  score wins)
- the root folder from `RADARR_ROOT_FOLDER`
- a "Radarr" import list named `abridgerr`, mirroring your main library

The custom formats and their scores are synced again every 15 minutes, so
changes in your main Radarr (by hand or by a tool like recyclarr) follow on
their own; edits to those scores in the abridged Radarr are overwritten.
Each speed's own format scores 1,000,000 and the profiles require 500,000,
so a profile still accepts only its own speed.

It also removes Radarr's built-in quality profiles (Any, SD, HD-720p,
HD-1080p, Ultra-HD, HD - 720p/1080p) once no movie uses them. Profiles you
create yourself are never touched.

Indexers, download clients and custom formats are managed by abridgerr,
so they can be viewed but not changed. Saving one shows
*"abridgerr manages indexers, download clients and custom formats in this
instance"*. Everything else (profiles, import lists, naming, notifications,
tags...) is yours to change.

## Image

Published automatically on every push to `master` via GitHub Actions:

```
ghcr.io/abridgerr/abridgerr:latest
```

Tagged images (`vX.Y.Z`) are also published for any pushed `v*.*.*` git
tag.

## Environment variables

All paths are as seen inside the container.

| Variable | Description |
|---|---|
| `PUID` / `PGID` | User/group ID the container runs as (linuxserver.io-style). Default `1000`/`1000`. |
| `TZ` | Timezone, e.g. `Europe/Madrid`. Default `Etc/UTC`. |
| `RADARR_URL` / `RADARR_API_KEY` | Your main Radarr, the source library. Setting `RADARR_URL` enables the built-in Radarr. |
| `RADARR_ROOT_FOLDER` | The abridged movie library folder (the built-in Radarr's root folder). Required with `RADARR_URL`. |
| `RADARR_EXTRA_ARGS` | Optional. Extra command-line arguments passed to every `abridge.py` run for movies, e.g. `--jobs 2`. |
| `SONARR_URL` / `SONARR_API_KEY` / `SONARR_ROOT_FOLDER` / `SONARR_EXTRA_ARGS` | The same for shows: your main Sonarr, which enables the built-in Sonarr. |
| `DOWNLOADS_FOLDER` | Required. Where encodes are written and handed over to Radarr/Sonarr from (in an `abridgerr` subfolder). Put it on the same filesystem as the root folders, so imports are instant moves. |
| `MIN_FREE_GB` | Optional. Hold queued encodes while `DOWNLOADS_FOLDER`'s filesystem has less than this many GB free. Default `0` (no check). |
| `ABRIDGERR_API_KEY` | Optional. The built-in Radarr's API key (also used inside the container for abridgerr's indexer and download client). Generated and saved to `/config/api_key` when unset. |
| `ABRIDGERR_PORT` | Optional. The port the built-in Radarr is served on. Default `5656`. |
| `ENCODER` | Hardware encoder vendor: `auto`, `qsv`, `vaapi`, `nvenc`, or `cpu`. Default `auto`. See "Hardware encoding" below. |
| `VIDEO_CODEC` | Output video codec: `h264` or `hevc`. Default `h264`. |

## Hardware encoding

`ENCODER` picks the vendor and `VIDEO_CODEC` picks the output codec. The
two are independent (e.g. `ENCODER=vaapi` + `VIDEO_CODEC=hevc` encodes
`hevc_vaapi`). `auto` (the default) tries `qsv`, then `vaapi`, then
`nvenc`, then `cpu`, falling back per-segment at runtime if a hardware
encoder fails partway through a file. The codec never changes during
that fallback, only the vendor does.

| `ENCODER` | Hardware | Host requirements |
|---|---|---|
| `qsv` | Intel Quick Sync | `/dev/dri` passed through (see `docker-compose.example.yml`). |
| `vaapi` | Intel **or** AMD | `/dev/dri` passed through. Same setting for both vendors: VAAPI is vendor-neutral, and this image bakes in both Intel's (`intel-media-va-driver-non-free`) and AMD's (`mesa-libgallium`, Mesa's `radeonsi` driver) open-source drivers already. |
| `nvenc` | NVIDIA | The [NVIDIA Container Toolkit](https://github.com/NVIDIA/nvidia-container-toolkit) installed on the host, plus `runtime: nvidia` and `NVIDIA_VISIBLE_DEVICES`/`NVIDIA_DRIVER_CAPABILITIES` in compose (see the commented-out block in `docker-compose.example.yml`). NVIDIA's driver is proprietary and version-locked to the host, so unlike Intel/AMD it's never baked into the image; the toolkit injects it into the container at startup instead. |
| `cpu` | none | Always available (`libx264`/`libx265`). |

Whichever device gets passed through (`/dev/dri` or NVIDIA's), this image
automatically ensures the container's `abc` user has the right permissions
to access it, the same way [linuxserver.io images](https://hub.docker.com/r/linuxserver/plex) do, so no manual `chmod`/group setup is needed on the host.

## Running `abridge.py` standalone

The container is just a wrapper: `abridge.py` can also be run directly
against a single file or a directory for one-off/batch use, outside of
Radarr/Sonarr entirely. The output is always a folder; the file name is
derived from the input's:

```
python3 app/abridge.py input.mkv output-folder/ --speed heavy --lang eng --embed-subs
```

`--speed` takes `light`, `medium` or `heavy` (the default), the same three
modes as the quality profiles described above.

Run `python3 app/abridge.py --help` for the full set of options (encoder
selection, subtitle/audio track selection, burn-in vs. soft subs,
segment dump/debug flags, etc).

## Credits

The abridgerr icon is based on [Radarr](https://github.com/Radarr/Radarr)'s.
