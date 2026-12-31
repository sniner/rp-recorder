import pathlib
import sqlite3
import time
from datetime import UTC
from typing import Any

import httpx2
import pytest

from rprecorder import config, tracker
from rprecorder.covers import Covers

ROCK = config.ChannelCfg(id=2, name="RockIt!")

SONG: dict[str, Any] = {
    "time": 120,
    "artist": "Artist",
    "title": "Title",
    "album": "Album",
    "year": "1994",
    "cover": "https://example.com/1.jpg",
}

# The tables as the first version of the tracker (2020) created them
OLD_SCHEMA = """
CREATE TABLE tracks (track INTEGER PRIMARY KEY, artist TEXT NOT NULL,
    title TEXT NOT NULL, album TEXT NOT NULL, year INTEGER NOT NULL, cover TEXT,
    UNIQUE (artist, title, album, year) ON CONFLICT IGNORE);
CREATE UNIQUE INDEX idx_tracks_1 ON tracks(track);
CREATE TABLE playlists (time TEXT NOT NULL, channel INTEGER NOT NULL,
    track INTEGER NOT NULL);
CREATE INDEX idx_playlists_1 ON playlists(time, channel);
CREATE TABLE played (channel INTEGER NOT NULL, track INTEGER NOT NULL,
    PRIMARY KEY (channel, track) ON CONFLICT IGNORE) WITHOUT ROWID;
CREATE TABLE channels (channel INTEGER PRIMARY KEY, name TEXT NOT NULL) WITHOUT ROWID;
CREATE UNIQUE INDEX idx_channels_1 ON channels(channel);
INSERT INTO channels VALUES (2, 'Rock');
INSERT INTO tracks VALUES (17, 'Artist', 'Title', 'Album', 1994, 'old.jpg');
INSERT INTO playlists VALUES ('2026-07-03T03:01:57.820511', 2, 17);
INSERT INTO played VALUES (2, 17);
"""


class FakeApi:
    """Answers with the given payloads, then stops the recorder."""

    def __init__(self, *payloads: Any):
        self.payloads = list(payloads)
        self.urls: list[str] = []
        self.recorder: tracker.RPTrackRecorder | None = None

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.urls.append(str(request.url))
        payload = self.payloads.pop(0)
        if not self.payloads and self.recorder:
            self.recorder.stop()
        if isinstance(payload, Exception):
            raise payload
        if isinstance(payload, httpx2.Response):
            return payload
        return httpx2.Response(200, json=payload)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tracker, "seconds_to_next_track", lambda _: 0)
    monkeypatch.setattr(tracker, "MIN_BACKOFF", 0)


def make_conf(path: pathlib.Path, contact: str | None = None) -> config.TrackingCfg:
    return config.TrackingCfg(
        url="https://example.com/now?chan={chan}",
        contact=contact,
        database=path,
        timezone=UTC,
    )


class FakeImages:
    """The server with the covers: knows the status of each link, 200 by default."""

    def __init__(self, status: dict[str, int] | None = None):
        self.status = status or {}
        self.checked: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.method == "HEAD"
        self.checked.append(str(request.url))
        return httpx2.Response(self.status.get(str(request.url), 200))


def track(
    path: pathlib.Path, *payloads: Any, images: FakeImages | None = None
) -> FakeApi:
    (rec,) = tracker.create(make_conf(path), [ROCK])
    transport = httpx2.MockTransport(images or FakeImages())
    rec.covers = Covers(rec.db, httpx2.Client(transport=transport))
    api = FakeApi(*payloads)
    api.recorder = rec
    rec._client = httpx2.Client(
        transport=httpx2.MockTransport(api),
        follow_redirects=True,
    )
    rec.record()
    return api


def query(path: pathlib.Path, sql: str) -> list[tuple[Any, ...]]:
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


def test_configured_url_is_used(tmp_path: pathlib.Path):
    api = track(tmp_path / "rp.db", SONG)
    assert api.urls == ["https://example.com/now?chan=2"]


def test_user_agent_names_the_contact(tmp_path: pathlib.Path):
    conf = make_conf(tmp_path / "rp.db", contact="https://example.com/me")
    (rec,) = tracker.create(conf, [ROCK])
    agent = str(rec._client.headers["User-Agent"])
    assert agent.startswith("rp-recorder/")
    assert agent.endswith("(https://example.com/me)")
    assert "(" not in tracker.user_agent(None)


def test_each_change_is_stored_once(tmp_path: pathlib.Path):
    db = tmp_path / "rp.db"
    other = SONG | {"title": "Other"}
    track(db, SONG, SONG | {"time": 60}, other, SONG)
    titles = query(db, "SELECT title FROM played_view")
    assert len(titles) == 3
    assert query(db, "SELECT count(*) FROM tracks") == [(2,)]


def test_failures_do_not_end_the_tracking(tmp_path: pathlib.Path):
    db = tmp_path / "rp.db"
    track(
        db,
        httpx2.ConnectError("down"),
        httpx2.Response(503),
        httpx2.Response(200, text="<html>"),
        ["not a dict"],
        {"artist": "x"},
        SONG,
    )
    assert query(db, "SELECT count(*) FROM playlists") == [(1,)]


def test_database_of_the_first_version_is_continued(tmp_path: pathlib.Path):
    db = tmp_path / "rp.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(OLD_SCHEMA)
    track(db, SONG, SONG | {"title": "New"})
    assert query(db, "SELECT name FROM channels") == [("RockIt!",)]
    # The song was already the last one played: no second entry, but a new cover
    assert query(db, "SELECT count(*) FROM playlists") == [(2,)]
    assert query(db, "SELECT cover FROM tracks WHERE track=17") == [(SONG["cover"],)]


OLD = "https://example.com/old.jpg"
NEW = "https://example.com/new.jpg"


def covers_after(path: pathlib.Path, images: FakeImages) -> dict[str, str]:
    """Play two songs of an album, the second with a new cover."""
    first = SONG | {"title": "First", "artist": "The Artist", "cover": OLD}
    second = SONG | {"title": "Second", "cover": NEW}
    elsewhere = SONG | {"title": "Third", "album": "Other", "cover": OLD}
    fourth = first | {"title": "Fourth", "cover": NEW}
    track(path, first, elsewhere, second, fourth, images=images)
    return dict(query(path, "SELECT title, cover FROM tracks"))


def test_a_new_cover_replaces_deleted_ones_of_the_album(tmp_path: pathlib.Path):
    images = FakeImages({OLD: 404})
    covers = covers_after(tmp_path / "rp.db", images)
    assert covers == {"First": NEW, "Second": NEW, "Third": OLD, "Fourth": NEW}
    # The fourth song did not lead to another check
    assert images.checked == [OLD, NEW]


@pytest.mark.parametrize(
    "status",
    [{}, {OLD: 503}, {OLD: 403}, {OLD: 404, NEW: 404}, {OLD: 404, NEW: 500}],
)
def test_covers_stay_unless_there_is_a_better_one(
    tmp_path: pathlib.Path, status: dict[str, int]
):
    images = FakeImages(status)
    covers = covers_after(tmp_path / "rp.db", images)
    assert OLD in images.checked
    assert covers["First"] == OLD


def test_a_missing_cover_is_filled_in(tmp_path: pathlib.Path):
    db = tmp_path / "rp.db"
    track(db, SONG | {"cover": ""}, SONG | {"title": "New"})
    assert query(db, "SELECT DISTINCT cover FROM tracks") == [(SONG["cover"],)]


def test_silent_channel(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    (rec,) = tracker.create(make_conf(tmp_path / "rp.db"), [ROCK])
    assert not rec.is_silent
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + tracker.GRACE_PERIOD + 1)
    assert rec.is_silent
