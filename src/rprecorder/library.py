"""The recorded playlists in memory, arranged for browsing."""

from __future__ import annotations

import pathlib
import sqlite3
import threading
import time
import unicodedata
from array import array
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from statistics import median
from typing import Any

HOUR = 3600.0
DAY = 24 * HOUR

# Two plays further apart than this have something missing between them. Some
# tracks on the quiet channels run for more than 20 minutes.
MAX_TRACK = 30 * 60
# A pause in the recording that long can hide changes of the playlist
LONG_PAUSE = DAY
# How often to look for new plays, in seconds
REFRESH_INTERVAL = 10
# Rows per query. rp-track cannot write while a query is running and gives up after 5 s.
BATCH = 20_000

_PLAIN = str.maketrans(
    {"‘": "'", "’": "'", "“": '"', "”": '"', "‐": "-", "‑": "-", "–": "-", "—": "-"}
)


def normalize(text: str) -> str:
    """Reduce a name to what makes it the same name in another spelling."""
    text = unicodedata.normalize("NFKC", text).translate(_PLAIN)
    return " ".join(text.casefold().split())


def artist_key(name: str) -> str:
    """Like normalize(), and "The Sweet" is the same artist as "Sweet"."""
    name = normalize(name)
    return name.removeprefix("the ") or name


def album_key(artist: str, album: str) -> tuple[str, str]:
    return artist_key(artist), normalize(album)


@dataclass
class Track:
    """A row of the table tracks: one spelling of a song on one release."""

    id: int
    artist: str
    title: str
    album: str
    year: int
    cover: str


@dataclass
class Song:
    """All tracks with the same artist and title. The id is the lowest of theirs."""

    id: int
    artist_id: int
    tracks: list[Track] = field(default_factory=list)
    # Channel -> positions in the log of that channel
    plays: dict[int, array[int]] = field(default_factory=dict)

    @property
    def latest(self) -> Track:
        return self.tracks[-1]

    @property
    def count(self) -> int:
        return sum(len(p) for p in self.plays.values())


@dataclass
class ChannelLog:
    """The plays of one channel in the order they were recorded."""

    id: int
    name: str
    times: array[float] = field(default_factory=lambda: array("d"))
    songs: array[int] = field(default_factory=lambda: array("q"))
    # Positions after which the recording paused for longer than LONG_PAUSE
    pauses: list[int] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.times)

    def is_adjacent(self, pos: int) -> bool:
        """True if the play after pos directly followed it on the air."""
        return (
            0 <= pos < len(self) - 1 and self.times[pos + 1] - self.times[pos] < MAX_TRACK
        )

    def between(self, start: float, end: float) -> range:
        return range(bisect_left(self.times, start), bisect_left(self.times, end))


@dataclass(frozen=True)
class Neighbour:
    song: Song
    count: int
    last: float


@dataclass(frozen=True)
class Stay:
    """A time during which a song kept coming back on a channel."""

    first: float
    last: float
    count: int
    # The recording paused before or after it: the real stay may be longer
    open_start: bool
    open_end: bool


@dataclass(frozen=True)
class Arrival:
    """The first recorded play of a song."""

    song: Song
    channel: int
    time: float
    # Start of the pause in the recording during which it may have arrived
    since: float | None


class Library:
    """Reads the database of rp-track without ever writing to it."""

    def __init__(self, path: pathlib.Path, timezone: tzinfo):
        self.path = path
        self.timezone = timezone
        self.channels: dict[int, ChannelLog] = {}
        self.songs: dict[int, Song] = {}
        self.artists: dict[int, list[Song]] = {}
        self.albums: dict[int, list[Track]] = {}
        self._tracks: dict[int, Track] = {}
        self._song_of: dict[int, Song] = {}  # by track id
        self._album_of: dict[int, int] = {}  # by track id
        self._song_keys: dict[str, Song] = {}  # by "artist - title"
        self._artist_keys: dict[str, int] = {}
        self._album_keys: dict[tuple[str, str], int] = {}
        self._search: dict[int, str] = {}
        self._last_play = 0
        self._last_track = 0
        self._checked = 0.0
        self._lock = threading.Lock()
        self._rounds: dict[int, tuple[int, dict[str, float]]] = {}

    # Loading

    def _connect(self) -> sqlite3.Connection:
        uri = f"{self.path.resolve().as_uri()}?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=5)

    def _timestamp(self, text: str) -> float:
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            # The first tracker stored local time without an offset
            moment = moment.replace(tzinfo=self.timezone)
        return moment.timestamp()

    def refresh(self) -> None:
        """Read what was recorded since the last call."""
        with self._lock:
            if self._checked and time.monotonic() - self._checked < REFRESH_INTERVAL:
                return
            conn = self._connect()
            try:
                self._read(conn)
            finally:
                conn.close()
            self._checked = time.monotonic()

    def _read(self, conn: sqlite3.Connection) -> None:
        for number, name in conn.execute("SELECT channel, name FROM channels"):
            self.channels.setdefault(number, ChannelLog(number, name)).name = name

        # rp-track replaces the covers of known tracks, too
        for number, cover in self._batches(
            conn,
            "SELECT track, cover FROM tracks WHERE track > ? ORDER BY track LIMIT ?",
            0,
        ):
            if known := self._tracks.get(number):
                known.cover = cover or ""

        for row in self._batches(
            conn,
            "SELECT track, artist, title, album, year, cover FROM tracks "
            "WHERE track > ? ORDER BY track LIMIT ?",
            self._last_track,
        ):
            self._add_track(Track(*row[:5], cover=row[5] or ""))

        for rowid, text, channel, track in self._batches(
            conn,
            "SELECT rowid, time, channel, track FROM playlists "
            "WHERE rowid > ? ORDER BY rowid LIMIT ?",
            self._last_play,
        ):
            song = self._song_of.get(track)
            if song is None:
                # Added between the two queries, comes with the next refresh
                break
            self._add_play(channel, song, self._timestamp(text))
            self._last_play = rowid

    @staticmethod
    def _batches(
        conn: sqlite3.Connection, sql: str, last: int
    ) -> Iterator[tuple[Any, ...]]:
        """The rows after the id `last`, without a lock on the database in between."""
        while rows := conn.execute(sql, (last, BATCH)).fetchall():
            yield from rows
            last = rows[-1][0]

    def _add_track(self, track: Track) -> None:
        artist, title = artist_key(track.artist), normalize(track.title)
        artist_id = self._artist_keys.setdefault(artist, track.id)
        name = f"{artist} - {title}"
        song = self._song_keys.get(name)
        if song is None:
            song = Song(track.id, artist_id)
            self._song_keys[name] = song
            self.songs[song.id] = song
            self.artists.setdefault(artist_id, []).append(song)
        song.tracks.append(track)
        self._tracks[track.id] = track
        self._song_of[track.id] = song

        if track.album.strip():
            key = album_key(track.artist, track.album)
            album_id = self._album_keys.setdefault(key, track.id)
            self._album_of[track.id] = album_id
            self.albums.setdefault(album_id, []).append(track)

        names = normalize(f"{track.artist} {track.title} {track.album}")
        self._search[song.id] = f"{self._search.get(song.id, '')} {names}"
        self._last_track = track.id

    def _add_play(self, channel: int, song: Song, moment: float) -> None:
        log = self.channels.setdefault(channel, ChannelLog(channel, f"Channel {channel}"))
        pos = len(log)
        if pos:
            # Local times repeat when DST ends; positions must stay in order
            moment = max(moment, log.times[-1])
            if moment - log.times[-1] > LONG_PAUSE:
                log.pauses.append(pos - 1)
        log.times.append(moment)
        log.songs.append(song.id)
        song.plays.setdefault(channel, array("q")).append(pos)

    # Looking up

    def song(self, track_id: int) -> Song | None:
        """The song any of its tracks belongs to."""
        return self._song_of.get(track_id)

    def find(self, name: str) -> Song | None:
        """The song called "Artist - Title" in any spelling."""
        return self._song_keys.get(artist_key(name))

    def album_id(self, track: Track) -> int | None:
        return self._album_of.get(track.id)

    def local(self, moment: float) -> datetime:
        return datetime.fromtimestamp(moment, self.timezone)

    def day_bounds(self, day: date) -> tuple[float, float]:
        start = datetime(day.year, day.month, day.day, tzinfo=self.timezone)
        following = day + timedelta(days=1)
        end = datetime(
            following.year, following.month, following.day, tzinfo=self.timezone
        )
        return start.timestamp(), end.timestamp()

    def search(self, text: str) -> list[Song]:
        """Songs whose artist, title or album contain all words, most played first."""
        words = normalize(text).split()
        if not words:
            return []
        found = [
            self.songs[song_id]
            for song_id, haystack in self._search.items()
            if all(word in haystack for word in words)
        ]
        return sorted(found, key=lambda s: -s.count)

    # Walking

    def neighbours(
        self, songs: Iterable[Song], step: int, channel: int | None = None
    ) -> list[Neighbour]:
        """What was played directly before (step -1) or after (step 1) the songs."""
        counts: Counter[int] = Counter()
        last: dict[int, float] = {}
        for song in songs:
            for number, positions in song.plays.items():
                if channel is not None and number != channel:
                    continue
                log = self.channels[number]
                for pos in positions:
                    if log.is_adjacent(pos if step > 0 else pos - 1):
                        other = log.songs[pos + step]
                        counts[other] += 1
                        last[other] = max(last.get(other, 0.0), log.times[pos])
        found = [Neighbour(self.songs[i], n, last[i]) for i, n in counts.items()]
        return sorted(found, key=lambda n: (-n.count, -n.last))

    def previous_play(self, song: Song, channel: int, now: float) -> int | None:
        """Position of the last play on a channel, without the one going on now."""
        log = self.channels[channel]
        positions = song.plays.get(channel, array("q"))
        for pos in reversed(positions):
            if pos < len(log) - 1 or now - log.times[pos] > MAX_TRACK:
                return pos
        return None

    def artist_neighbours(self, artist_id: int) -> list[tuple[int, int]]:
        """Artists played next to this one, with the number of times."""
        counts: Counter[int] = Counter()
        for step in (-1, 1):
            for near in self.neighbours(self.artists[artist_id], step):
                if near.song.artist_id != artist_id:
                    counts[near.song.artist_id] += near.count
        return counts.most_common()

    def plays(self, song: Song) -> Iterator[tuple[ChannelLog, int]]:
        """All plays of a song on all channels, newest first."""
        found = [
            (self.channels[number], pos)
            for number, positions in song.plays.items()
            for pos in positions
        ]
        found.sort(key=lambda p: -p[0].times[p[1]])
        yield from found

    def arrivals(self, channel: int | None = None) -> list[Arrival]:
        """The first play of every song, newest first.

        Without a channel, the first play anywhere. Songs from the first round of a
        channel are left out: they were there before the recording started.
        """
        found: list[Arrival] = []
        for song in self.songs.values():
            firsts = [
                (self.channels[number].times[positions[0]], number, positions[0])
                for number, positions in song.plays.items()
                if channel is None or number == channel
            ]
            if not firsts:
                continue
            moment, number, pos = min(firsts)
            log = self.channels[number]
            settled = self._settling(log)
            if moment < log.times[0] + settled:
                continue
            since = None
            before = bisect_left(log.pauses, pos) - 1
            if before >= 0:
                pause = log.pauses[before]
                if moment < log.times[pause + 1] + settled:
                    since = log.times[pause]
            found.append(Arrival(song, number, moment, since))
        found.sort(key=lambda a: -a.time)
        return found

    def interval(self, song: Song, channel: int) -> float | None:
        """Median time between the latest plays of a song on a channel."""
        log = self.channels[channel]
        positions = song.plays.get(channel, array("q"))[-20:]
        found = [
            log.times[b] - log.times[a]
            for a, b in zip(positions, positions[1:])
            if not self._has_pause(log, a, b)
        ]
        return median(found) if len(found) >= 2 else None

    def months(self) -> list[str]:
        """All months from the first to the last play, "2020-12" to "2026-12"."""
        logs = [log for log in self.channels.values() if len(log)]
        if not logs:
            return []
        first = self.local(min(log.times[0] for log in logs))
        last = self.local(max(log.times[-1] for log in logs))
        count = (last.year - first.year) * 12 + last.month - first.month + 1
        numbers = range(first.month - 1, first.month - 1 + count)
        return [f"{first.year + n // 12}-{n % 12 + 1:02d}" for n in numbers]

    def recorded_months(self, channel: int) -> set[str]:
        """Months of which at least one day was recorded."""
        log = self.channels[channel]
        found: set[str] = set()
        starts = [0, *(p + 1 for p in log.pauses)]
        ends = [*log.pauses, len(log) - 1]
        for first, last in zip(starts, ends):
            if last < first:
                continue
            moment = log.times[first]
            while moment <= log.times[last]:
                found.add(f"{self.local(moment):%Y-%m}")
                moment += DAY
            found.add(f"{self.local(log.times[last]):%Y-%m}")
        return found

    # Rounds: the channels play a long list over and over

    def rounds(self, channel: int) -> dict[str, float]:
        """Length of a round in hours by month ("2023-05"), where it can be told.

        A round is the time after which the same three songs come in the same order
        again. Months in which that time varies too much are left out.
        """
        log = self.channels[channel]
        size, known = self._rounds.get(channel, (0, {}))
        if size and len(log) - size < 500:
            return known
        lags: defaultdict[str, Counter[int]] = defaultdict(Counter)
        last: dict[tuple[int, int, int], int] = {}
        for pos in range(len(log) - 2):
            if log.times[pos + 2] - log.times[pos] > 2 * MAX_TRACK:
                continue
            key = (log.songs[pos], log.songs[pos + 1], log.songs[pos + 2])
            before = last.get(key)
            last[key] = pos
            if before is None or self._has_pause(log, before, pos):
                continue
            lag = round((log.times[pos] - log.times[before]) / HOUR)
            lags[f"{self.local(log.times[pos]):%Y-%m}"][lag] += 1
        result: dict[str, float] = {}
        for month, counter in lags.items():
            total = sum(counter.values())
            lag, _ = counter.most_common(1)[0]
            # The length drifts by an hour or two when songs are exchanged
            near = sum(counter[h] for h in range(lag - 2, lag + 3))
            if total >= 100 and near / total >= 0.4 and lag > 2:
                result[month] = float(lag)
        self._rounds[channel] = (len(log), result)
        return result

    @staticmethod
    def _has_pause(log: ChannelLog, start: int, end: int) -> bool:
        return bisect_left(log.pauses, start) != bisect_left(log.pauses, end)

    def round_at(self, channel: int, moment: float) -> float | None:
        """Length in seconds of the round at a time, from the closest month known."""
        rounds = self.rounds(channel)
        if not rounds:
            return None
        month = f"{self.local(moment):%Y-%m}"
        earlier = [m for m in sorted(rounds) if m <= month]
        return rounds[earlier[-1] if earlier else min(rounds)] * HOUR

    def _settling(self, log: ChannelLog) -> float:
        """How long after a start of the recording everything still looks new."""
        rounds = self.rounds(log.id)
        return max(rounds.values()) * HOUR if rounds else 30 * DAY

    def stays(self, song: Song, channel: int) -> list[Stay]:
        """When the song was part of the playlist of a channel, oldest first."""
        log = self.channels[channel]
        positions = song.plays.get(channel)
        if not positions:
            return []
        groups: list[list[int]] = [[positions[0]]]
        for pos in positions[1:]:
            before = groups[-1][-1]
            limit = 2.5 * (self.round_at(channel, log.times[before]) or 30 * DAY)
            missed = self._recorded(log, before, pos)
            if missed > limit:
                groups.append([])
            groups[-1].append(pos)
        return [self._stay(log, g) for g in groups]

    @staticmethod
    def _recorded(log: ChannelLog, start: int, end: int) -> float:
        """Time between two plays without the pauses in the recording."""
        first, last = bisect_left(log.pauses, start), bisect_left(log.pauses, end)
        paused = sum(log.times[p + 1] - log.times[p] for p in log.pauses[first:last])
        return log.times[end] - log.times[start] - paused

    def _stay(self, log: ChannelLog, positions: Sequence[int]) -> Stay:
        first, last = positions[0], positions[-1]
        length = self.round_at(log.id, log.times[first]) or 30 * DAY
        starts = [0, *(p + 1 for p in log.pauses)]
        ends = [*log.pauses, len(log) - 1]
        begun = starts[bisect_right(starts, first) - 1]
        ended = ends[bisect_left(ends, last)]
        return Stay(
            first=log.times[first],
            last=log.times[last],
            count=len(positions),
            open_start=log.times[first] - log.times[begun] < 1.1 * length,
            open_end=log.times[ended] - log.times[last] < 1.1 * length,
        )

    def changes(self, channel: int) -> Changes | None:
        """Compare the last two rounds of a channel that were recorded without a pause."""
        log = self.channels[channel]
        if not len(log):
            return None
        starts = [0, *(p + 1 for p in log.pauses)]
        ends = [*log.pauses, len(log) - 1]
        for first, last in zip(reversed(starts), reversed(ends)):
            end = log.times[last]
            length = self.round_at(channel, end)
            if length is None:
                return None
            begin = end - 2.1 * length
            if begin < log.times[first]:
                continue
            middle = end - length
            older = {log.songs[p] for p in log.between(begin, middle)}
            newer = {log.songs[p] for p in log.between(middle, end + 1)}
            # What came at the very end of the older round may be due any minute
            due = {log.songs[p] for p in log.between(middle - 0.1 * length, middle)}
            return Changes(
                start=middle,
                end=end,
                added=[self.songs[i] for i in newer - older],
                removed=[self.songs[i] for i in older - newer - due],
                kept=len(newer & older),
            )
        return None


@dataclass(frozen=True)
class Changes:
    """What differs between a round of a channel and the round before it."""

    start: float
    end: float
    added: list[Song]
    removed: list[Song]
    kept: int
