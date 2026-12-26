"""What the channels play right now, for the player of rp-web."""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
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

# The server sends 10 s of audio in advance, and the title in the stream changes about
# 5 s after the end that the API announces (measured in December 2026).
AUDIO_DELAY = 15
# How long an answer is used if the end of the song is unknown
SHORT_LIFE = 10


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
    """Asks Radio Paradise, but only once per song however many people listen."""

    def __init__(self, conf: config.TrackingCfg):
        self._url = conf.url
        self._client = httpx2.Client(
            headers={"User-Agent": user_agent(conf.contact)},
            follow_redirects=True,
            timeout=8,
        )
        self._cache: dict[int, tuple[float, OnAir]] = {}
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
            until, song = self._cache.get(channel, (0.0, None))
            if song and time.time() < until:
                return song
            song = self._ask(channel)
            if song:
                until = song.ends or time.time() + SHORT_LIFE
                self._cache[channel] = (until, song)
            return song

    def _ask(self, channel: int) -> OnAir | None:
        announced = self._from_api(channel)
        streamed = self._from_stream(channel)
        # On some channels the API is several songs away from the stream
        if announced and streamed:
            same = artist_key(announced.name) == artist_key(streamed.name)
            return announced if same else streamed
        return streamed or announced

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
            ends=time.time() + left + AUDIO_DELAY,
        )

    def _from_stream(self, channel: int) -> OnAir | None:
        url = self.streams.get(channel)
        if url is None:
            return None
        ref = config.ChannelCfg(id=channel, name=str(channel))
        chunks = ShoutcastReader(config.StreamCfg(ref, url, "aac")).read_stream()
        try:
            # The first block already names the current song
            chunk = next(chunks, None)
        except (OSError, urllib3.exceptions.HTTPError) as exc:
            log.warning("channel %d: no answer from the stream: %s", channel, exc)
            return None
        finally:
            chunks.close()
        name = chunk.meta_data.get("streamtitle", "") if chunk else ""
        if not chunk or not name:
            return None
        artist, separator, title = name.partition(" - ")
        cover = chunk.meta_data.get("streamurl", "").replace("http://", "https://")
        return OnAir(
            name=name,
            artist=artist if separator else "",
            title=title if separator else name,
            album="",
            year=0,
            cover=cover if "/covers/" in cover else "",
            ends=None,
        )
