import pathlib
import time
from collections.abc import Generator
from datetime import UTC
from typing import Any

import httpx
import pytest

from rprecorder import config, live, shoutcast

SONG: dict[str, Any] = {
    "time": 120,
    "artist": "The Artist",
    "title": "Title",
    "album": "Album",
    "year": "1994",
    "cover": "https://example.com/covers/l/1.jpg",
}


class RadioParadise:
    """Answers for the API and names a song in the stream."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, streamed: str | None):
        self.requests = 0
        self.answer = httpx.Response(200, json=SONG)
        self.live = live.Live(
            config.TrackingCfg(
                "https://example.com/{chan}", None, pathlib.Path("rp.db"), UTC
            )
        )
        self.live._client = httpx.Client(transport=httpx.MockTransport(self._api))

        def read_stream(_: object) -> Generator[shoutcast.StreamChunk, None, None]:
            if streamed is None:
                raise OSError("no network")
            yield shoutcast.StreamChunk(0.0, b"", {"streamtitle": streamed})

        monkeypatch.setattr(shoutcast.ShoutcastReader, "read_stream", read_stream)

    def _api(self, _: httpx.Request) -> httpx.Response:
        self.requests += 1
        return self.answer


def test_api_and_stream_agree(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, "Artist - title")
    song = rp.live.now(0)
    assert song is not None
    assert (song.title, song.album) == ("Title", "Album")
    assert song.remaining == 120 + live.AUDIO_DELAY


def test_the_stream_is_right_if_they_differ(monkeypatch: pytest.MonkeyPatch):
    song = RadioParadise(monkeypatch, "Other - Song - Live").live.now(945)
    assert song is not None
    assert (song.artist, song.title, song.remaining) == ("Other", "Song - Live", None)


def test_one_of_them_is_enough(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, None)
    song = rp.live.now(0)
    assert song is not None and song.title == "Title"
    rp.answer = httpx.Response(503)
    assert rp.live.now(1) is None


def test_radio_paradise_is_asked_once_per_song(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, "The Artist - Title")
    rp.live.now(0)
    rp.live.now(0)
    assert rp.requests == 1
    later = time.time() + 120 + live.AUDIO_DELAY + 1
    monkeypatch.setattr(time, "time", lambda: later)
    rp.live.now(0)
    assert rp.requests == 2


@pytest.mark.parametrize(
    ("block", "title"),
    [
        (b"StreamTitle='A - B';StreamUrl='http://x/1.jpg';\0\0", "A - B"),
        (
            b"StreamTitle='J - Nothin' But the Blues';StreamUrl='';",
            "J - Nothin' But the Blues",
        ),
        (b'StreamTitle="A - The "B" Side";', 'A - The "B" Side'),
    ],
)
def test_quotes_in_stream_titles(block: bytes, title: str):
    assert shoutcast._parse_metablock(block)["streamtitle"] == title
