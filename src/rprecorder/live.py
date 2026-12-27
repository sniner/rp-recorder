"""What the channels play right now, for the player of rp-web."""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Any

import httpx2
import urllib3

from rprecorder import config
from rprecorder.library import artist_key
from rprecorder.shoutcast import ShoutcastReader
from rprecorder.tracker import RPTrack, user_agent

log = logging.getLogger(__name__)

STREAM_BASE = "https://stream.radioparadise.com/"
# The data behind https://radioparadise.com/listen/stream-links
STREAM_LIST = "https://vsh-sdata.radioparadise.com/api/pages"
STREAM_LIST_QUERY = {
    "filters[url][$eq]": "/listen/stream-links",
    "pagination[pageSize]": "1",
    "populate": "deep",
}
STREAM_QUALITY = "320k AAC"
STREAM_LIST_LIFE = 24 * 3600
STREAM_LIST_RETRY = 600

# Used until the list has been read, and if Radio Paradise does not deliver it
STREAMS = {
    channel: STREAM_BASE + name
    for channel, name in {
        0: "aac-320",
        1: "mellow-320",
        2: "rock-320",
        3: "global-320",
        5: "beyond-320",
        9: "velvet-320",
        13: "parasoul-320",
        42: "serenity",
        945: "kfat-320",
    }.items()
}

# The server sends 10 s of audio in advance: the listener hears a title that much later
# than it appears in the stream (measured in December 2026)
AUDIO_DELAY = 10
# The stream of a channel is read as long as somebody asks at least this often. Browsers
# slow down the timers of a silent page in the background to one per minute.
IDLE = 150
# How long to wait for the first title of a stream
FIRST_TITLE = 5
# The time between two questions to the API if the song in the stream is not in it
API_INTERVAL = 30
# Stream and API can be minutes apart, but not more than this
MAX_OFFSET = 900
# Announcements between two songs are shorter than this. They have a title in the stream,
# but the API counts them as a part of the song before.
ANNOUNCEMENT = 20


def parse_streams(payload: Any) -> dict[int, str]:
    """The stream of each channel, from the data of the page with the stream links.

    Raises LookupError, TypeError, ValueError or AttributeError if it looks different
    than expected.
    """
    streams: dict[int, str] = {}
    for part in payload["data"][0]["attributes"]["content"]:
        for entry in part.get("channelData") or []:
            channel = entry["options"]
            names = {option["label"]: option["value"] for option in channel["options"]}
            # Serenity, for one, does not come in this quality
            name = names.get(STREAM_QUALITY) or channel["default"]
            streams[int(channel["chan"])] = STREAM_BASE + name
    if not streams:
        raise ValueError("no streams in the list")
    return streams


@dataclass(frozen=True)
class OnAir:
    name: str  # "Artist - Title"
    artist: str
    title: str
    album: str
    year: int
    cover: str
    ends: float | None  # time.time() at which the song is over for the listener

    @property
    def remaining(self) -> int | None:
        return None if self.ends is None else max(0, round(self.ends - time.time()))


class Live:
    """Asks Radio Paradise once, however many people listen."""

    def __init__(self, conf: config.TrackingCfg):
        self._url = conf.url
        self._client = httpx2.Client(
            headers={"User-Agent": user_agent(conf.contact)},
            follow_redirects=True,
            timeout=8,
        )
        self._watches: dict[int, Watch] = {}
        self._locks: defaultdict[int, threading.Lock] = defaultdict(threading.Lock)
        self._streams = STREAMS
        self._streams_until = 0.0
        self._streams_lock = threading.Lock()

    @property
    def streams(self) -> dict[int, str]:
        """URL of the stream by channel. Never waits: a new list is read in a thread."""
        with self._streams_lock:
            due = time.time() >= self._streams_until
            if due:
                self._streams_until = time.time() + STREAM_LIST_RETRY
        if due:
            threading.Thread(target=self.load_streams, daemon=True).start()
        return self._streams

    def load_streams(self) -> None:
        """Read the list of streams; if that fails, the previous one stays in use."""
        try:
            resp = self._client.get(STREAM_LIST, params=STREAM_LIST_QUERY)
            resp.raise_for_status()
            streams = parse_streams(resp.json())
        except (
            httpx2.HTTPError,
            LookupError,
            TypeError,
            ValueError,
            AttributeError,
        ) as exc:
            log.warning("list of streams not read, using the previous one: %s", exc)
            return
        with self._streams_lock:
            self._streams = streams
            self._streams_until = time.time() + STREAM_LIST_LIFE
        log.debug("%d streams in the list", len(streams))

    def now(self, channel: int) -> OnAir | None:
        """The song a listener hears, or None if Radio Paradise does not answer."""
        with self._locks[channel]:
            watch = self._watches.setdefault(channel, Watch(channel))
            watch.follow(self.streams.get(channel))
            streamed = watch.heard()
            name = streamed.name if streamed else None
            announced = watch.find(name)
            if announced is None and time.time() >= watch.ask_api:
                self._ask(watch)
                announced = watch.find(name)
            if streamed is None:
                return announced
            return replace(announced or streamed, ends=watch.end_of(streamed.name))

    def _ask(self, watch: Watch) -> None:
        song = self._from_api(watch.channel)
        watch.ask_api = time.time() + API_INTERVAL
        if song is not None:
            watch.announce(song)
            if song.ends is not None and song.ends > time.time():
                # There is nothing new before
                watch.ask_api = song.ends + 1

    def _from_api(self, channel: int) -> OnAir | None:
        try:
            resp = self._client.get(self._url.replace("{chan}", str(channel)))
            resp.raise_for_status()
            payload = resp.json()
            track = RPTrack.from_api(payload)
            left = float(payload["time"])
        except (httpx2.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
            log.warning("channel %d: no answer from the API: %s", channel, exc)
            return None
        if track is None:
            return None
        return OnAir(
            name=f"{track.artist} - {track.title}",
            artist=track.artist,
            title=track.title,
            album=track.album,
            year=track.year,
            cover=track.cover,
            ends=time.time() + left,
        )


class Watch:
    """Follows the titles in the stream of a channel while somebody listens to it.

    The stream is ahead of the API or behind it, by seconds or minutes, and each channel
    by a time of its own. It shows when a song ends in both.
    """

    def __init__(self, channel: int):
        self.channel = channel
        self.ask_api = 0.0  # when to ask the API again
        self.offset: float | None = None  # from the end in the API to the one here
        self._announced: dict[str, OnAir] = {}  # by artist_key()
        self._latest: OnAir | None = None  # the last one from the API
        self._ended: dict[str, float] = {}  # by artist_key()
        self._songs: list[tuple[float, OnAir]] = []  # the last two, with their start
        self._asked = 0.0
        self._first = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def follow(self, url: str | None) -> None:
        """Read the stream for the next IDLE seconds."""
        self._asked = time.time()
        if url is None or (self._thread is not None and self._thread.is_alive()):
            return
        with self._lock:
            # Songs may have changed since the stream was read last
            self._songs = []
        self._first.clear()
        self._thread = threading.Thread(target=self._read, args=(url,), daemon=True)
        self._thread.start()

    def heard(self) -> OnAir | None:
        """The song that has reached the listener."""
        if self._thread is not None:
            self._first.wait(FIRST_TITLE)
        with self._lock:
            if len(self._songs) == 2 and time.time() < self._songs[1][0] + AUDIO_DELAY:
                return self._songs[0][1]
            return self._songs[-1][1] if self._songs else None

    def find(self, name: str | None) -> OnAir | None:
        """What the API said about a song, or its current one without a name."""
        with self._lock:
            if name is not None:
                return self._announced.get(artist_key(name))
            song = self._latest
            over = song is None or song.ends is None or song.ends <= time.time()
            return None if over else song

    def end_of(self, name: str) -> float | None:
        """When the listener has heard a song to its end, if that is known."""
        key = artist_key(name)
        with self._lock:
            if key in self._ended:
                return self._ended[key] + AUDIO_DELAY
            song = self._announced.get(key)
            if song is None or song.ends is None or self.offset is None:
                return None
            end = song.ends + self.offset + AUDIO_DELAY
            # The song is still going on, so the calculation must be wrong
            return end if end > time.time() else None

    def announce(self, song: OnAir) -> None:
        with self._lock:
            key = artist_key(song.name)
            self._latest = song
            self._announced[key] = song
            if self.offset is None and key in self._ended:
                self._compare(key, self._ended[key])

    def title(self, song: OnAir) -> None:
        """Note the title in the stream."""
        with self._lock:
            if self._songs and self._songs[-1][1].name == song.name:
                return
            now = time.time()
            if self._songs:
                started, before = self._songs[-1]
                self._ended[artist_key(before.name)] = now
                if len(self._songs) == 2 and now - started < ANNOUNCEMENT:
                    before = self._songs[0][1]
                self._compare(artist_key(before.name), now)
            self._forget(artist_key(song.name))
            self._songs = [*self._songs[-1:], (now, song)]
        self._first.set()

    def _compare(self, key: str, ended: float) -> None:
        song = self._announced.get(key)
        if song is None or song.ends is None:
            return
        offset = ended - song.ends
        if abs(offset) <= MAX_OFFSET:
            self.offset = offset
            log.debug("channel %d: stream and API differ by %.0f s", self.channel, offset)

    def _forget(self, playing: str) -> None:
        """Drop what is over, and an earlier play of the song that starts now."""
        self._ended.pop(playing, None)
        old = time.time() - 2 * MAX_OFFSET
        self._ended = {k: t for k, t in self._ended.items() if t > old}
        self._announced = {
            k: s for k, s in self._announced.items() if s.ends is None or s.ends > old
        }

    def _read(self, url: str) -> None:
        ref = config.ChannelCfg(id=self.channel, name=str(self.channel))
        chunks = ShoutcastReader(config.StreamCfg(ref, url, "aac")).read_stream()
        try:
            for chunk in chunks:
                if song := _streamed(chunk.meta_data):
                    self.title(song)
                if time.time() - self._asked > IDLE:
                    break
        except (OSError, urllib3.exceptions.HTTPError) as exc:
            log.warning("channel %d: no answer from the stream: %s", self.channel, exc)
        finally:
            chunks.close()
            self._first.set()


def _streamed(meta: dict[str, str]) -> OnAir | None:
    name = meta.get("streamtitle", "")
    if not name:
        return None
    artist, separator, title = name.partition(" - ")
    cover = meta.get("streamurl", "").replace("http://", "https://")
    return OnAir(
        name=name,
        artist=artist if separator else "",
        title=title if separator else name,
        album="",
        year=0,
        cover=cover if "/covers/" in cover else "",
        ends=None,
    )
