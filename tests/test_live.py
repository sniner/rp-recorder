import pathlib
import threading
import time
from collections.abc import Generator
from datetime import UTC
from typing import Any

import httpx2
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
        self.answer = httpx2.Response(200, json=SONG)
        self.live = live.Live(
            config.TrackingCfg(
                "https://example.com/{chan}", None, pathlib.Path("rp.db"), UTC
            )
        )
        # Not due, so that no thread asks for the list of streams
        self.live._streams_until = float("inf")
        self.live._client = httpx2.Client(transport=httpx2.MockTransport(self._api))

        def read_stream(_: object) -> Generator[shoutcast.StreamChunk, None, None]:
            if streamed is None:
                raise OSError("no network")
            yield shoutcast.StreamChunk(0.0, b"", {"streamtitle": streamed})

        monkeypatch.setattr(shoutcast.ShoutcastReader, "read_stream", read_stream)

    def _api(self, _: httpx2.Request) -> httpx2.Response:
        self.requests += 1
        return self.answer


def stream_list(*channels: dict[str, Any]) -> dict[str, Any]:
    entries = [{"name": "x", "options": channel} for channel in channels]
    content = [{"html": "no list here"}, {"channelData": entries}]
    return {"data": [{"attributes": {"content": content}}]}


def options(chan: int, default: str, **qualities: str) -> dict[str, Any]:
    pairs = [{"label": k.replace("_", " "), "value": v} for k, v in qualities.items()]
    return {"chan": chan, "default": default, "options": pairs}


ROCK = options(2, "rock-128", **{"128k_AAC": "rock-128", "320k_AAC": "rock-320"})
SERENITY = options(42, "serenity", **{"64k_AAC+": "serenity", "FLAC": "serenity-flac"})


def test_streams_come_from_the_list(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, None)
    rp.answer = httpx2.Response(200, json=stream_list(ROCK, SERENITY))
    rp.live.load_streams()
    assert rp.live.streams == {
        2: "https://stream.radioparadise.com/rock-320",
        42: "https://stream.radioparadise.com/serenity",
    }


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(503),
        httpx2.Response(200, text="<html>"),
        httpx2.Response(200, json={"data": []}),
        httpx2.Response(200, json={"data": [{"attributes": None}]}),
        httpx2.Response(200, json=stream_list()),
        httpx2.Response(200, json=stream_list({"chan": 2})),
    ],
)
def test_streams_without_a_usable_list(
    monkeypatch: pytest.MonkeyPatch, answer: httpx2.Response
):
    rp = RadioParadise(monkeypatch, None)
    rp.answer = answer
    rp.live.load_streams()
    assert rp.live.streams == live.STREAMS


def test_the_list_is_read_in_the_background_when_due(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, None)
    called = threading.Event()
    monkeypatch.setattr(rp.live, "load_streams", called.set)
    assert not called.is_set()
    rp.live._streams_until = 0
    assert rp.live.streams == live.STREAMS
    assert called.wait(5)
    called.clear()
    assert rp.live.streams and not called.wait(0.1)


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
    rp.answer = httpx2.Response(503)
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
