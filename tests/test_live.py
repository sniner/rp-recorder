import pathlib
import threading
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
    """An API and a stream, each with its own idea of what is on the air."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, streamed: str | None):
        self.clock = 1_000_000.0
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
        self.watch = live.Watch(0)
        self.live._watches[0] = self.watch
        monkeypatch.setattr(self.watch, "follow", lambda _: None)
        monkeypatch.setattr(live.time, "time", lambda: self.clock)
        if streamed is not None:
            self.stream(streamed)

    def stream(self, name: str) -> None:
        song = live._streamed({"streamtitle": name})
        assert song is not None
        self.watch.title(song)

    def announce(self, title: str, seconds: int) -> None:
        self.answer = httpx2.Response(200, json=SONG | {"title": title, "time": seconds})

    def now(self) -> tuple[str, int | None]:
        song = self.live.now(0)
        assert song is not None
        return song.title, song.remaining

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


def test_details_come_from_the_api(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, "Artist - title")
    song = rp.live.now(0)
    assert song is not None
    assert (song.title, song.album) == ("Title", "Album")
    # Nobody knows yet how far the stream is from the API
    assert song.remaining is None


def test_the_stream_is_right_if_they_differ(monkeypatch: pytest.MonkeyPatch):
    song = RadioParadise(monkeypatch, "Other - Song - Live").live.now(0)
    assert song is not None
    assert (song.artist, song.title, song.remaining) == ("Other", "Song - Live", None)


def test_one_of_them_is_enough(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, None)
    assert rp.now() == ("Title", 120)
    rp.clock += 121
    rp.answer = httpx2.Response(503)
    assert rp.live.now(0) is None


@pytest.mark.parametrize("offset", [-40, 5])
def test_the_end_follows_the_stream(monkeypatch: pytest.MonkeyPatch, offset: int):
    rp = RadioParadise(monkeypatch, "The Artist - A")
    change = rp.clock + 100  # from A to B in the API, B ends 200 s later

    def heard_at(moment: float) -> tuple[str, int | None]:
        rp.clock = moment
        left = change - moment
        rp.announce("A", int(left)) if left > 0 else rp.announce("B", int(left + 200))
        return rp.now()

    assert heard_at(change - 100) == ("A", None)
    rp.clock = change + offset
    rp.stream("The Artist - B")
    # The listener still hears the 10 s that were sent in advance
    assert heard_at(change + offset) == ("A", 10)
    assert heard_at(change + offset + 4) == ("A", 6)
    assert heard_at(change + offset + 10)[0] == "B"
    assert heard_at(change + 50) == ("B", 200 + offset + 10 - 50)


def test_an_announcement_belongs_to_the_song_before(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, "The Artist - A")
    rp.announce("A", 100)
    rp.now()
    rp.clock += 93
    rp.stream("Commercial-free - Listener-supported")
    rp.clock += 10
    rp.stream("The Artist - B")
    assert rp.watch.offset == 3


def test_the_api_can_be_behind(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, "The Artist - A")
    rp.announce("Older", 100)
    rp.now()
    rp.clock += 50
    rp.stream("The Artist - B")
    rp.clock += 60
    rp.announce("A", 240)
    assert rp.now() == ("B", None)
    assert rp.watch.offset == -300


def test_a_wrong_end_is_not_shown(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, "The Artist - A")
    rp.announce("A", 100)
    rp.watch.offset = -40
    assert rp.now() == ("A", 70)
    rp.clock += 71
    assert rp.now() == ("A", None)


def test_the_api_is_asked_once_per_song(monkeypatch: pytest.MonkeyPatch):
    rp = RadioParadise(monkeypatch, "Other - Song")
    for _ in range(12):
        rp.live.now(0)
        rp.clock += 10
    assert rp.requests == 1
    rp.clock += 2
    rp.live.now(0)
    assert rp.requests == 2


def test_the_stream_is_read_while_somebody_listens(monkeypatch: pytest.MonkeyPatch):
    more = threading.Event()

    def read_stream(_: object) -> Generator[shoutcast.StreamChunk, None, None]:
        yield shoutcast.StreamChunk(0.0, b"", {"streamtitle": "A - B"})
        while more.wait(5):
            yield shoutcast.StreamChunk(0.0, b"", {})

    monkeypatch.setattr(shoutcast.ShoutcastReader, "read_stream", read_stream)
    watch = live.Watch(2)
    watch.follow("https://example.com/rock")
    song = watch.heard()
    assert song is not None and song.name == "A - B"
    thread = watch._thread
    assert thread is not None
    watch.follow("https://example.com/rock")
    assert watch._thread is thread and thread.is_alive()
    watch._asked -= live.IDLE + 1
    more.set()
    thread.join(5)
    assert not thread.is_alive()


def test_a_stream_without_an_answer(monkeypatch: pytest.MonkeyPatch):
    def read_stream(_: object) -> Generator[shoutcast.StreamChunk, None, None]:
        raise OSError("no network")
        yield

    monkeypatch.setattr(shoutcast.ShoutcastReader, "read_stream", read_stream)
    watch = live.Watch(2)
    watch.follow("https://example.com/rock")
    assert watch.heard() is None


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
