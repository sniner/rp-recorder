"""What the pages show and the API returns, built from the library."""

from __future__ import annotations

import random
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date, datetime

from pydantic import BaseModel

from rprecorder.library import HOUR, Arrival, ChannelLog, Library, Neighbour, Song
from rprecorder.live import OnAir

NEIGHBOURS = 8
LATEST_PLAYS = 25
PAGE_SIZE = 60


class ChannelRef(BaseModel):
    id: int
    name: str
    stream: str | None = None


class SongRef(BaseModel):
    id: int
    artist: str
    artist_id: int
    title: str
    album: str
    album_id: int | None
    year: int | None
    cover: str
    plays: int


class PlayView(BaseModel):
    time: datetime
    channel: ChannelRef
    position: int
    song: SongRef


class NeighbourView(BaseModel):
    song: SongRef
    count: int
    last: datetime


class Release(BaseModel):
    album: str
    album_id: int | None
    year: int | None


class StayView(BaseModel):
    first: datetime
    last: datetime
    plays: int
    open_start: bool
    open_end: bool


class MonthView(BaseModel):
    month: str
    recorded: bool
    value: float


class SongOnChannel(BaseModel):
    channel: ChannelRef
    plays: int
    first: datetime
    last: datetime
    interval_hours: float | None
    stays: list[StayView]
    months: list[MonthView]


class SongView(BaseModel):
    song: SongRef
    releases: list[Release]
    before: list[NeighbourView]
    after: list[NeighbourView]
    channels: list[SongOnChannel]
    latest: list[PlayView]


class ArtistRef(BaseModel):
    id: int
    name: str
    plays: int
    songs: int
    cover: str


class ArtistView(BaseModel):
    artist: ArtistRef
    songs: list[SongRef]
    albums: list[AlbumRef]
    near: list[ArtistRef]


class AlbumRef(BaseModel):
    id: int
    title: str
    artist: str
    artist_id: int
    year: int | None
    cover: str
    songs: int


class AlbumView(BaseModel):
    album: AlbumRef
    songs: list[SongRef]


class ArrivalView(BaseModel):
    song: SongRef
    channel: ChannelRef
    time: datetime
    since: datetime | None


class ArrivalPage(BaseModel):
    channel: ChannelRef | None
    arrivals: list[ArrivalView]
    page: int
    pages: int


class ChangesView(BaseModel):
    start: datetime
    end: datetime
    added: list[SongRef]
    removed: list[SongRef]
    kept: int


class ChannelView(BaseModel):
    channel: ChannelRef
    plays: int
    songs: int
    first: datetime
    last: datetime
    round_hours: float | None
    round_songs: int | None
    rounds: list[MonthView]
    latest: list[PlayView]
    changes: ChangesView | None


class DayView(BaseModel):
    day: date
    channel: ChannelRef
    plays: list[PlayView]
    previous: date | None
    next: date | None


class YearCount(BaseModel):
    year: int
    songs: int


class YearView(BaseModel):
    year: int
    songs: list[SongRef]
    previous: int | None
    next: int | None


class Memory(BaseModel):
    years: int
    play: PlayView


class HomeView(BaseModel):
    now: list[PlayView]
    arrivals: list[ArrivalView]
    picks: list[SongRef]
    memories: list[Memory]


class Follower(BaseModel):
    song: SongRef
    count: int
    last_time: bool


class NowView(BaseModel):
    """The song on the air and what the recordings know about it."""

    channel: ChannelRef
    artist: str
    title: str
    album: str
    year: int | None
    cover: str
    remaining: int | None
    song: SongRef | None
    plays: int
    last: PlayView | None
    followers: list[Follower]


class SearchView(BaseModel):
    query: str
    artists: list[ArtistRef]
    songs: list[SongRef]
    total: int


class NotFound(LookupError):
    """There is no such song, artist, channel, ..."""


class Views:
    def __init__(self, library: Library, streams: Mapping[int, str]):
        self.lib = library
        self.streams = streams

    # Building blocks

    def _channel(self, channel: int) -> ChannelRef:
        return ChannelRef(
            id=channel,
            name=self.lib.channels[channel].name,
            stream=self.streams.get(channel),
        )

    def _log(self, channel: int) -> ChannelLog:
        log = self.lib.channels.get(channel)
        if log is None or not len(log):
            raise NotFound(f"Nothing recorded for channel {channel}.")
        return log

    def _song(self, song: Song) -> SongRef:
        track = song.latest
        return SongRef(
            id=song.id,
            artist=track.artist,
            artist_id=song.artist_id,
            title=track.title,
            album=track.album,
            album_id=self.lib.album_id(track),
            year=track.year or None,
            cover=track.cover,
            plays=song.count,
        )

    def _play(self, log: ChannelLog, pos: int) -> PlayView:
        return PlayView(
            time=self.lib.local(log.times[pos]),
            channel=self._channel(log.id),
            position=pos,
            song=self._song(self.lib.songs[log.songs[pos]]),
        )

    def _neighbours(self, found: Sequence[Neighbour]) -> list[NeighbourView]:
        return [
            NeighbourView(
                song=self._song(n.song), count=n.count, last=self.lib.local(n.last)
            )
            for n in found
        ]

    def _artist(self, artist_id: int) -> ArtistRef:
        songs = self.lib.artists[artist_id]
        top = max(songs, key=lambda s: s.count)
        return ArtistRef(
            id=artist_id,
            name=top.latest.artist,
            plays=sum(s.count for s in songs),
            songs=len(songs),
            cover=top.latest.cover,
        )

    def _album(self, album_id: int) -> AlbumRef:
        tracks = self.lib.albums[album_id]
        song = self.lib.song(album_id)
        assert song is not None
        years = Counter(t.year for t in tracks if t.year)
        return AlbumRef(
            id=album_id,
            title=tracks[-1].album,
            artist=tracks[-1].artist,
            artist_id=song.artist_id,
            year=years.most_common(1)[0][0] if years else None,
            cover=tracks[-1].cover,
            songs=len({s.id for t in tracks if (s := self.lib.song(t.id))}),
        )

    def _arrival(self, arrival: Arrival) -> ArrivalView:
        return ArrivalView(
            song=self._song(arrival.song),
            channel=self._channel(arrival.channel),
            time=self.lib.local(arrival.time),
            since=None if arrival.since is None else self.lib.local(arrival.since),
        )

    def _by_plays(self, songs: Sequence[Song]) -> list[SongRef]:
        return [self._song(s) for s in sorted(songs, key=lambda s: -s.count)]

    # Pages

    def channels(self) -> list[ChannelRef]:
        logs = self.lib.channels.values()
        return [self._channel(log.id) for log in logs if len(log)]

    def home(self) -> HomeView:
        logs = [log for log in self.lib.channels.values() if len(log)]
        arrivals = [a for a in self.lib.arrivals() if a.since is None]
        return HomeView(
            now=[self._play(log, len(log) - 1) for log in logs],
            arrivals=[self._arrival(a) for a in arrivals[:12]],
            picks=self.picks(12),
            memories=self._memories(),
        )

    def picks(self, count: int) -> list[SongRef]:
        songs = [s for s in self.lib.songs.values() if s.plays]
        return [self._song(s) for s in random.sample(songs, min(count, len(songs)))]

    def _memories(self) -> list[Memory]:
        """What the first channel played at this time of the day, years ago."""
        logs = [log for log in self.lib.channels.values() if len(log)]
        if not logs:
            return []
        log = logs[0]
        found: list[Memory] = []
        now = datetime.now(self.lib.timezone)
        for years in range(1, 30):
            try:
                then = now.replace(year=now.year - years).timestamp()
            except ValueError:  # 29 February
                continue
            if then < log.times[0]:
                break
            before = log.between(then - 1800, then)
            if len(before):
                found.append(Memory(years=years, play=self._play(log, before[-1])))
        return found

    def now(self, channel: int, on_air: OnAir) -> NowView:
        self._log(channel)
        song = self.lib.find(on_air.name)
        view = NowView(
            channel=self._channel(channel),
            artist=on_air.artist,
            title=on_air.title,
            # The stream names neither album nor year
            album=on_air.album or (song.latest.album if song else ""),
            year=on_air.year or (song.latest.year if song else 0) or None,
            cover=on_air.cover or (song.latest.cover if song else ""),
            remaining=on_air.remaining,
            song=self._song(song) if song else None,
            plays=0,
            last=None,
            followers=[],
        )
        if song is None:
            return view
        now = time.time()
        found = [
            (self.lib.channels[number], pos)
            for number in song.plays
            if (pos := self.lib.previous_play(song, number, now)) is not None
        ]
        # What another channel did only counts if this one never played the song
        here = [f for f in found if f[0].id == channel]
        if not found:
            return view
        log, pos = max(here or found, key=lambda f: f[0].times[f[1]])
        view.last = self._play(log, pos)
        view.plays = sum(1 for p in song.plays[log.id] if p <= pos)
        view.followers = self._followers(song, log, pos)
        return view

    def _followers(self, song: Song, log: ChannelLog, last: int) -> list[Follower]:
        """The two most frequent followers, and the one of the last play."""
        latest = log.songs[last + 1] if log.is_adjacent(last) else None
        near = self.lib.neighbours([song], 1, log.id)
        shown = near[:2] + [n for n in near[2:] if n.song.id == latest]
        return [
            Follower(
                song=self._song(n.song), count=n.count, last_time=n.song.id == latest
            )
            for n in shown
        ]

    def song(self, track_id: int) -> SongView:
        song = self.lib.song(track_id)
        if song is None:
            raise NotFound(f"There is no song {track_id}.")
        releases: dict[tuple[int | None, int], Release] = {}
        for t in song.tracks:
            album_id = self.lib.album_id(t)
            releases[album_id, t.year] = Release(
                album=t.album, album_id=album_id, year=t.year or None
            )
        latest = [
            self._play(log, pos)
            for (log, pos), _ in zip(self.lib.plays(song), range(LATEST_PLAYS))
        ]
        return SongView(
            song=self._song(song),
            releases=sorted(releases.values(), key=lambda r: r.year or 9999),
            before=self._neighbours(self.lib.neighbours([song], -1)[:NEIGHBOURS]),
            after=self._neighbours(self.lib.neighbours([song], 1)[:NEIGHBOURS]),
            channels=[
                self._song_on_channel(song, channel)
                for channel in sorted(song.plays, key=lambda c: -len(song.plays[c]))
            ],
            latest=latest,
        )

    def _song_on_channel(self, song: Song, channel: int) -> SongOnChannel:
        log = self.lib.channels[channel]
        positions = song.plays[channel]
        interval = self.lib.interval(song, channel)
        counts = Counter(f"{self.lib.local(log.times[p]):%Y-%m}" for p in positions)
        recorded = self.lib.recorded_months(channel)
        return SongOnChannel(
            channel=self._channel(channel),
            plays=len(positions),
            first=self.lib.local(log.times[positions[0]]),
            last=self.lib.local(log.times[positions[-1]]),
            interval_hours=None if interval is None else round(interval / HOUR, 1),
            stays=[
                StayView(
                    first=self.lib.local(s.first),
                    last=self.lib.local(s.last),
                    plays=s.count,
                    open_start=s.open_start,
                    open_end=s.open_end,
                )
                for s in self.lib.stays(song, channel)
            ],
            months=[
                MonthView(month=m, recorded=m in recorded, value=counts[m])
                for m in self.lib.months()
            ],
        )

    def artist(self, artist_id: int) -> ArtistView:
        song = self.lib.song(artist_id)
        if song is None or song.artist_id not in self.lib.artists:
            raise NotFound(f"There is no artist {artist_id}.")
        songs = self.lib.artists[song.artist_id]
        albums = {self.lib.album_id(t) for s in songs for t in s.tracks}
        refs = [self._album(a) for a in albums if a is not None]
        near = self.lib.artist_neighbours(song.artist_id)[:12]
        return ArtistView(
            artist=self._artist(song.artist_id),
            songs=self._by_plays(songs),
            albums=sorted(refs, key=lambda a: (a.year or 9999, a.title)),
            near=[self._artist(i) for i, _ in near],
        )

    def album(self, album_id: int) -> AlbumView:
        if album_id not in self.lib.albums:
            raise NotFound(f"There is no album {album_id}.")
        tracks = self.lib.albums[album_id]
        songs = {s.id: s for t in tracks if (s := self.lib.song(t.id))}
        return AlbumView(
            album=self._album(album_id), songs=self._by_plays(list(songs.values()))
        )

    def arrivals(self, channel: int | None, page: int) -> ArrivalPage:
        if channel is not None:
            self._log(channel)
        found = self.lib.arrivals(channel)
        start = (page - 1) * PAGE_SIZE
        return ArrivalPage(
            channel=None if channel is None else self._channel(channel),
            arrivals=[self._arrival(a) for a in found[start : start + PAGE_SIZE]],
            page=page,
            pages=max(1, -(-len(found) // PAGE_SIZE)),
        )

    def channel(self, channel: int) -> ChannelView:
        log = self._log(channel)
        rounds = self.lib.rounds(channel)
        recorded = self.lib.recorded_months(channel)
        length = self.lib.round_at(channel, log.times[-1])
        changes = self.lib.changes(channel)
        view = None
        if changes:
            view = ChangesView(
                start=self.lib.local(changes.start),
                end=self.lib.local(changes.end),
                added=self._by_plays(changes.added),
                removed=self._by_plays(changes.removed),
                kept=changes.kept,
            )
        return ChannelView(
            channel=self._channel(channel),
            plays=len(log),
            songs=len(set(log.songs)),
            first=self.lib.local(log.times[0]),
            last=self.lib.local(log.times[-1]),
            round_hours=None if length is None else length / HOUR,
            round_songs=changes.kept + len(changes.added) if changes else None,
            rounds=[
                MonthView(month=m, recorded=m in recorded, value=rounds.get(m, 0.0))
                for m in self.lib.months()
            ],
            latest=[
                self._play(log, pos)
                for pos in range(len(log) - 1, max(-1, len(log) - 1 - LATEST_PLAYS), -1)
            ],
            changes=view,
        )

    def day(self, day: date, channel: int) -> DayView:
        log = self._log(channel)
        start, end = self.lib.day_bounds(day)
        plays = log.between(start, end)
        before, after = plays.start - 1, plays.stop
        return DayView(
            day=day,
            channel=self._channel(channel),
            plays=[self._play(log, pos) for pos in plays],
            previous=self.lib.local(log.times[before]).date() if before >= 0 else None,
            next=self.lib.local(log.times[after]).date() if after < len(log) else None,
        )

    def years(self) -> list[YearCount]:
        counts = Counter(s.latest.year for s in self.lib.songs.values() if s.latest.year)
        return [YearCount(year=y, songs=n) for y, n in sorted(counts.items())]

    def year(self, year: int) -> YearView:
        songs = [s for s in self.lib.songs.values() if s.latest.year == year]
        years = sorted({s.latest.year for s in self.lib.songs.values() if s.latest.year})
        earlier = [y for y in years if y < year]
        later = [y for y in years if y > year]
        return YearView(
            year=year,
            songs=self._by_plays(songs),
            previous=earlier[-1] if earlier else None,
            next=later[0] if later else None,
        )

    def search(self, query: str, limit: int = 60) -> SearchView:
        songs = self.lib.search(query)
        words = query.casefold().split()
        artists = {s.artist_id for s in songs}
        refs = [self._artist(a) for a in artists]
        named = [a for a in refs if all(w in a.name.casefold() for w in words)]
        return SearchView(
            query=query,
            artists=sorted(named, key=lambda a: -a.plays)[:12],
            songs=[self._song(s) for s in songs[:limit]],
            total=len(songs),
        )


ArtistView.model_rebuild()


def period(hours: float) -> str:
    """A length of time in words: "33 hours", "5.5 days"."""
    if hours < 72:
        return f"{hours:.0f} hours"
    days = hours / 24
    return f"{days:.1f} days" if days < 10 else f"{days:.0f} days"


def by_month(arrivals: Sequence[ArrivalView]) -> list[tuple[str, list[ArrivalView]]]:
    """Group songs by month, or by the pause in the recording they came in."""
    groups: list[tuple[str, list[ArrivalView]]] = []
    for a in arrivals:
        label = f"{a.time:%B %Y}"
        if a.since:
            label += f", or during the pause since {a.since:%B %Y}"
        if not groups or groups[-1][0] != label:
            groups.append((label, []))
        groups[-1][1].append(a)
    return groups


def ago(moment: datetime) -> str:
    """How long ago in words: "3 hours ago", "5 months ago"."""
    hours = (datetime.now(moment.tzinfo) - moment).total_seconds() / 3600
    for size, unit in ((24 * 365.25, "year"), (24 * 30.44, "month"), (24, "day")):
        if hours >= 2 * size:
            return f"{hours / size:.0f} {unit}s ago"
    return f"{hours:.0f} hours ago" if hours >= 1.5 else "within the last hour"
