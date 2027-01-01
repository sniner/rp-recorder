# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

### Fixed
- **`rp-web`** showed the Listen button on the page of a channel lower than the channel name

## [0.3.2] - 2026-12-31

### Added
- **Deleted covers**: when Radio Paradise plays a song, `rp-track` also stores its cover for the
  other tracks of the same album if theirs no longer exists

### Fixed
- **`rp-web`** showed a replaced cover only after a restart

## [0.3.1] - 2026-12-27

### Added
- **`rp-web`** has an icon for the browser tab and for bookmarks

### Fixed
- **`rp-web`** kept `rp-track` from writing while it read a large database at its start; `rp-track`
  reported "database is locked" and tried again a few seconds later

## [0.3.0] - 2026-12-27

### Added
- **`rp-web`**: browse the recorded playlists in a web browser, from song to song, by artist,
  album, year and day, and see how long the playlist of a channel runs until it starts over; also
  as a REST API
- **`rp-web` player**: listen to a channel while browsing, and see when the current song was last
  played and what followed it so far
- **`rp-web --health`**: checks a running `rp-web`
- **`docker-compose.yml`**: example that runs `rp-track` and `rp-web` in two containers

### Changed
- **HTTPS connections of `rp-track`** are checked with the certificates of the operating system; a
  minimal system may need the package `ca-certificates`

### Fixed
- **Track titles with an apostrophe** were cut off in the cuesheets and track lists of `rp-record`

## [0.2.0] - 2026-12-26

### Added
- **Docker image**: `ghcr.io/sniner/rp-recorder` for amd64 and arm64, see the README
- **`rp-track --health`**: checks a running `rp-track`; exit code 1 if a channel gets no answer
  from Radio Paradise
- **Sample configuration**: the channels Beyond..., Velvet, ParaSoul, Serenity and KFAT, and the
  current names of the others

### Changed
- **Exit code**: `rp-track` and `rp-record` exit with 1 if the configuration, the database or the
  output directory is not usable
- **Configuration errors**: the message names the entry that is wrong
- **`rp-track` log**: one line per track; everything else needs `--verbose`

### Fixed
- **`tracking.url` and `tracking.contact`** were ignored, `rp-track` always used built-in values
- **`[recording]`** was required, even for `rp-track`
- **Playlist**: a track could be missing or appear twice in the hour after daylight saving time
  ends
