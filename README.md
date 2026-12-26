# Radio Paradise Stream Recording and Playlist Tracking

These are my personal tools for recording [Radio Paradise][1] audio streams and
tracking their playlists. I originally built them for myself, but if they’re
useful to you, feel free to use them.

The recording tool should also work with other Shoutcast streams, but the
playlist tracking is Radio Paradise–specific.

If you enjoy Radio Paradise as much as I do, please consider donating to
support them. They truly deserve it.

## Installation

Build the wheel package with `uv`:

```console
$ uv sync
$ uv build
```

Afterwards, the `dist` directory will contain a `.whl` file that you can
install with `pip`.

> **Note:** Python packaging and installation can be a mess, depending on your
> system. Please avoid polluting your system’s Python installation with `pip`.
> Instead, either use the provided Docker container or run it directly with
> `uv run ...`.

Copy the sample configuration file `radioparadise.toml.sample` to
`radioparadise.toml` (or rename it) and adjust the settings as needed.

### Using the Docker container

The image `ghcr.io/sniner/rp-recorder` runs `rp-track` by default. It expects
`radioparadise.toml` in `/data` and should keep its database there, too:

```toml
[tracking]
database = "/data/rp_tracks.db"
timezone = "Europe/Berlin"
```

```yaml
services:
  rp-track:
    image: ghcr.io/sniner/rp-recorder:latest
    restart: unless-stopped
    stop_grace_period: 30s
    volumes:
      - ./data:/data
```

The container runs as user 1000, which needs write access to the directory. Use
`user:` to run it as somebody else.

Docker shows the container as unhealthy when Radio Paradise has sent no answer
for a channel for more than five minutes. `docker inspect` names the channel.

To browse the playlists as well, add a second container with `rp-web`. It uses the
same image, configuration and database, and can be restarted without interrupting the
tracking:

```yaml
services:
  rp-track:
    image: ghcr.io/sniner/rp-recorder:latest
    restart: unless-stopped
    stop_grace_period: 30s
    volumes:
      - ./data:/data

  rp-web:
    image: ghcr.io/sniner/rp-recorder:latest
    command: rp-web --config /data/radioparadise.toml --host 0.0.0.0
    restart: unless-stopped
    ports:
      - "127.0.0.1:8000:8000"
    volumes:
      - ./data:/data
    healthcheck:
      test: ["CMD", "rp-web", "--health"]
      interval: 1m
      timeout: 10s
      start_period: 30s
```

With `127.0.0.1` in `ports`, only the Docker host itself can open the pages. `rp-web`
has no login; before you make it available to others, see [below](#cli-rp-web).
Without `healthcheck`, Docker would check for `rp-track` in this container, too. On
the very first start `rp-web` may be restarted a few times until `rp-track` has
created the database.

To record audio instead, run `rp-record --config /data/radioparadise.toml` in
the container.

## CLI: `rp-record`

The recorder requires a `[recording]` section and at least one `[[streams]]`
entry in your configuration file.

- `streams.url`: Shoutcast stream URL
- `streams.type`: appropriate file extension, e.g. `aac`, `mp3` or `flac`
- `streams.cuesheet`: set to `true` to generate a cuesheet
- `streams.tracklist`: set to `true` to generate a plain text track list with
  time offsets
- `recording.output`: output directory path
- `recording.cuesheet`: default value for `streams.cuesheet`
- `recording.tracklist`: default value for `streams.tracklist`
- `recording.matroska`: set to true to wrap the final audio recording into a
  Matroska container (`.mka`/`.mkv`) after the session ends (**not yet
  implemented**)
- `recording.start_mode`: skip partial tracks (`on-track`) or start recording
  immediately (`immediate`)
- `recording.stop_mode`: same values as for `start_mode`, but affects how the
  recording will end: strictly at the requested time or when the track ends

Example: record one hour of the main RP mix:

```console
$ uv run rp-record --config rp.toml --duration 3600
```

## CLI: `rp-track`

If you only care about the playlist and not the audio, you can just track
the played titles via the RP API and save bandwidth.

`rp-track` writes the playlists into a SQLite3 database.

It tracks every channel listed as `[[channels]]` in the configuration file. The
sample file has all channels as of December 2026; the current list is at
<https://api.radioparadise.com/api/list_chan>.

Configuration entries, all of them optional:

- `tracking.url`: Radio Paradise API URL, with `{chan}` for the channel number
- `tracking.contact`: contact string sent with each API request (don’t use your
  email address unless you’re comfortable exposing it)
- `tracking.database`: SQLite database path (default: `./rp-tracks.db`)
- `tracking.timezone`: Timezone (e.g. `Europe/Berlin`) used in database
  entries or UTC if missing

Example: track all configured channels until interrupted with `Ctrl-C`:

```console
$ uv run rp-track --config rp.toml
```

`rp-track --health` checks a running `rp-track` that uses the same configuration
file. It exits with 0 if all channels are tracked, and with 1 if not.

To look at the recorded playlists, use `rp-web` (below) or any SQLite3 browser.

Example SQL query:

```sql
SELECT
  pl.time,
  ch.name,
  tr.artist,
  tr.title,
  tr.album,
  tr.year,
  tr.cover
FROM playlists AS pl
JOIN channels AS ch ON ch.channel = pl.channel
JOIN tracks   AS tr ON tr.track   = pl.track
ORDER BY pl.time;
```

## CLI: `rp-web`

`rp-web` shows the recorded playlists in a web browser. Start with a song and see
what was played before and after it, when and on which channels it was played, and
continue from there to other songs, artists, albums, years and days.

```console
$ uv run rp-web --config rp.toml
```

It uses `tracking.database` and `tracking.timezone` from the configuration file,
only reads the database and can run next to `rp-track`. New plays appear within a
few seconds.

- `--host`: address to listen on (default: `127.0.0.1`, this computer only). There
  is no login: anybody who can reach the address can see the playlists.
- `--port`: port to listen on (default: `8000`)
- `--health`: check a running `rp-web` with the same `--host` and `--port`; exits with
  0 if it answers, and with 1 if not

The button next to a channel plays its stream. The player stays open while you
walk on. It shows when the current song was last played and what followed it so far.
With “Follow along”, the page changes to each new song as it starts.

Everything is also available as JSON below `/api`, for example
`/api/channels/2/now` for the current song of a channel; `/docs` lists the calls.

The browser loads the album covers and the audio from Radio Paradise. `rp-web` reads
the addresses of the streams from Radio Paradise's [list of stream links][2] once a
day and uses built-in ones if the list is not available.

Spellings and releases of a song are combined if artist and title are the same.
“Not recorded” marks months without data: a song may have been played then.

## Cuesheets

For audio recordings, you can optionally generate a cuesheet or track list.
Note that timestamps are only as accurate as the stream metadata — not exact
audio positions. The track markers simply reflect when the new-track metadata
was received, assuming the stream plays back in real time.

Limitation of cuesheets: the cuesheet standard supports at most 99 tracks.
That’s fine for CD-like media, but long stream recordings can easily exceed this
limit. Behavior depends on the playback program. As a workaround, this tool
writes multiple cuesheets within the same file, each capped at 99 tracks but all
pointing to the same audio file.

## License

Released under the 2-clause BSD license.

[1]: https://radioparadise.com/
[2]: https://radioparadise.com/listen/stream-links
