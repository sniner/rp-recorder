"""What the channels play right now, for the player of rp-web."""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from dataclasses import dataclass

import httpx
import urllib3

from rprecorder import config
from rprecorder.library import artist_key
from rprecorder.shoutcast import ShoutcastReader
from rprecorder.tracker import RPTrack, user_agent

log = logging.getLogger(__name__)

STREAMS = {
    channel: f"https://stream.radioparadise.com/{name}"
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
        self._client = httpx.Client(
            headers={"User-Agent": user_agent(conf.contact)},
            follow_redirects=True,
            timeout=8,
        )
        self._cache: dict[int, tuple[float, OnAir]] = {}
        self._locks: defaultdict[int, threading.Lock] = defaultdict(threading.Lock)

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
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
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
        url = STREAMS.get(channel)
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
