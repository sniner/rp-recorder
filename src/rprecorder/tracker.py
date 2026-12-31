from __future__ import annotations

import logging
import pathlib
import sqlite3
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from importlib.metadata import version
from typing import Any

import httpx2

from rprecorder import config
from rprecorder.covers import Covers
from rprecorder.library import album_key

logger = logging.getLogger(__name__)

# About Radio Paradise API:
#
# * https://github.com/marco79cgn/radio-paradise
# * http://moodeaudio.org/forum/showthread.php?tid=2172&page=2


Params = Sequence[Any] | Mapping[str, Any]

# All in seconds
MIN_WAIT = 5
DEFAULT_WAIT = 30
MIN_BACKOFF = 1
MAX_BACKOFF = 60
# How late an answer may be before a channel counts as silent. Longer than a
# short outage of the API with a few attempts at MAX_BACKOFF.
GRACE_PERIOD = 300


class RPTrackDatabase:
    def __init__(
        self,
        path: pathlib.Path,
        channels: Sequence[config.ChannelCfg] = (),
        tz: tzinfo | None = None,
    ):
        self.path = path
        self.channels = channels
        self._timezone = tz or UTC
        self._connection: sqlite3.Connection | None = None
        self._lock: threading.Lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        if self._connection is None:
            conn = sqlite3.connect(self.path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=5000;")  # 5s
            self._setup(
                conn,
            )
            self._connection = conn
        return self._connection

    def _close(self) -> None:
        if self._connection:
            self._connection.close()
            self._connection = None

    def open(self) -> None:
        """Create the database if necessary and bring its tables up to date."""
        with self._lock:
            self._connect()

    @contextmanager
    def connect(self) -> Generator[sqlite3.Connection, None, None]:
        yield self._connect()

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection, None, None]:
        """Run a block in a transaction; only one at a time."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _exec(self, sql: str, params: Params = ()) -> None:
        """Helper for writing operations (INSERT/UPDATE/DELETE)."""
        with self.transaction() as conn:
            conn.execute(sql, params)

    def _query_one(self, sql: str, params: Params = ()) -> sqlite3.Row | None:
        """Helper for reading operations, only one row as result."""
        with self._lock:
            conn = self._connect()
            return conn.execute(sql, params).fetchone()

    def _query_all(self, sql: str, params: Params = ()) -> Sequence[sqlite3.Row]:
        """Helper for reading operations, all rows as result."""
        with self._lock:
            conn = self._connect()
            return conn.execute(sql, params).fetchall()

    def sync_channels(self, items: list[tuple[int, str]]) -> None:
        # UPSERT needs SQLite 3.24 or later
        sql = """
        INSERT INTO channels(channel, name) VALUES(?, ?)
        ON CONFLICT(channel) DO UPDATE SET name=excluded.name
        """
        with self.transaction() as conn:
            conn.executemany(sql, items)

    def _setup(self, conn: sqlite3.Connection) -> None:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tracks (
                track  INTEGER PRIMARY KEY,
                artist TEXT NOT NULL,
                title  TEXT NOT NULL,
                album  TEXT NOT NULL,
                year   INTEGER NOT NULL,
                cover  TEXT,
                UNIQUE (artist, title, album, year) ON CONFLICT IGNORE
            )
        """)
        # conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_tracks_1 ON tracks(track)")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS playlists (
                time    TEXT NOT NULL,
                channel INTEGER NOT NULL,
                track INTEGER NOT NULL
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_playlists_1 ON playlists(time, channel)"
        )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS played (
                channel INTEGER NOT NULL,
                track   INTEGER NOT NULL,
                PRIMARY KEY (channel, track) ON CONFLICT IGNORE
            ) WITHOUT ROWID
        """)
        # conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_played_1 ON played(channel, track)")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS channels (
                channel INTEGER PRIMARY KEY,
                name    TEXT NOT NULL,
                UNIQUE (channel, name) ON CONFLICT IGNORE
            )
        """)
        # conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_channels_1 ON channels(channel)")

        conn.execute("""
            CREATE VIEW IF NOT EXISTS played_view AS
            SELECT
                p.time                 AS played_time,
                c.name                 AS channel_name,
                t.track                AS track_id,
                t.artist,
                t.title,
                t.album,
                t.year,
                t.cover
            FROM playlists AS p
            JOIN tracks   AS t ON t.track   = p.track
            JOIN channels AS c ON c.channel = p.channel
            ORDER BY p.time ASC;
        """)

        with conn:
            conn.executemany(
                """
                INSERT INTO channels(channel, name) VALUES(?, ?)
                ON CONFLICT(channel) DO UPDATE SET name=excluded.name
            """,
                [(c.id, c.name) for c in self.channels],
            )

    def checkpoint(self, mode: str = "FULL") -> tuple[int, int, int]:
        """Modes: PASSIVE | FULL | RESTART | TRUNCATE"""
        with self.connect() as conn:
            # The row holds (busy, log, checkpointed)
            row = conn.execute(f"PRAGMA wal_checkpoint({mode});").fetchone()
            return tuple(row)  # type: ignore

    @staticmethod
    def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {k: row[k] for k in row.keys()}

    def get_track(
        self, artist: str, title: str, album: str, year: int
    ) -> sqlite3.Row | None:
        return self._query_one(
            "SELECT * FROM tracks WHERE artist=? AND title=? AND album=? AND year=?",
            (artist, title, album, year),
        )

    def get_tracks(self, channel: int | None = None) -> Sequence[sqlite3.Row]:
        if channel is not None:
            return self._query_all(
                "SELECT t.* FROM tracks AS t "
                "INNER JOIN played AS p ON p.track=t.track "
                "WHERE p.channel=?",
                (channel,),
            )
        else:
            return self._query_all("SELECT * FROM tracks")

    def add_track(
        self, artist: str, title: str, album: str, year: int, cover: str = ""
    ) -> None:
        self._exec(
            "INSERT OR IGNORE INTO tracks(artist, title, album, year, cover) "
            "VALUES (?, ?, ?, ?, ?)",
            (artist, title, album, year, cover),
        )

    def add_played(self, channel: int, track: int) -> None:
        self._exec(
            "INSERT OR IGNORE INTO played(channel, track) VALUES (?, ?)",
            (channel, track),
        )

    def set_cover(self, track: int, cover: str) -> None:
        self._exec("UPDATE tracks SET cover=? WHERE track=?", (cover, track))

    def replace_cover(self, track: int, old: str | None, new: str) -> None:
        """Like set_cover(), unless the cover is no longer the old one."""
        self._exec(
            "UPDATE tracks SET cover=? WHERE track=? AND cover IS ?", (new, track, old)
        )

    def get_album(self, artist: str, album: str) -> Sequence[sqlite3.Row]:
        """All tracks of an album, in any spelling of its name and the artist."""
        key = album_key(artist, album)
        rows = self._query_all("SELECT track, artist, album, cover FROM tracks")
        return [r for r in rows if album_key(r["artist"], r["album"]) == key]

    def add_to_playlist(self, channel: int, track: int) -> None:
        last = self._query_one(
            # By rowid, not by time: local times repeat when DST ends
            "SELECT track FROM playlists WHERE channel=? ORDER BY rowid DESC LIMIT 1",
            (channel,),
        )
        if last is None or last["track"] != track:
            self._exec(
                "INSERT OR IGNORE INTO playlists(time, channel, track) VALUES (?, ?, ?)",
                (
                    datetime.now(self._timezone).isoformat(timespec="seconds"),
                    channel,
                    track,
                ),
            )


@dataclass
class RPTrack:
    artist: str
    title: str
    album: str
    year: int
    cover: str

    @staticmethod
    def from_api(d: dict[str, Any]) -> RPTrack | None:
        # Required fields
        for key in ("artist", "title", "album"):
            if not d.get(key):
                return None
        # The API sends the year as a string, sometimes empty
        try:
            year = int(d.get("year", 0))
        except (TypeError, ValueError):
            year = 0
        cover = str(d.get("cover") or "")
        return RPTrack(
            artist=str(d["artist"]),
            title=str(d["title"]),
            album=str(d["album"]),
            year=year,
            cover=cover,
        )


def user_agent(contact: str | None) -> str:
    """Identify the program, and its operator if a contact is configured."""
    agent = f"rp-recorder/{version('rp-recorder')}"
    return f"{agent} ({contact})" if contact else agent


class RPTrackRecorder:
    def __init__(
        self,
        db: RPTrackDatabase,
        channel: config.ChannelCfg,
        conf: config.TrackingCfg,
        covers: Covers,
    ):
        self.db = db
        self.covers = covers
        self.channel = channel
        self._url = conf.url.replace("{chan}", str(channel.id))
        self._cancel = threading.Event()
        self._client = httpx2.Client(
            headers={
                "User-Agent": user_agent(conf.contact),
                "Accept": "application/json",
            },
            follow_redirects=True,
        )
        self._due = time.monotonic() + GRACE_PERIOD

    def stop(self) -> None:
        self._cancel.set()

    @property
    def is_silent(self) -> bool:
        """True if the API should have answered by now, but has not."""
        return time.monotonic() > self._due

    def _fetch_now_playing(self, timeout: float = 10.0) -> dict[str, Any] | None:
        """Return the API answer, or None if the request failed."""
        try:
            resp = self._client.get(self._url, timeout=timeout)
            resp.raise_for_status()
            payload = resp.json()
        except (httpx2.HTTPError, ValueError) as exc:
            logger.warning("[%s] request failed: %s", self.channel.name, exc)
            return None
        if not isinstance(payload, dict):
            logger.warning("[%s] unexpected answer: %r", self.channel.name, payload)
            return None
        return payload

    def _track_stream(self) -> Generator[RPTrack, None, None]:
        """Yield a track each time the 'now playing' entry changes."""
        current: RPTrack | None = None
        backoff = MIN_BACKOFF

        while not self._cancel.is_set():
            payload = self._fetch_now_playing()
            if payload is None:
                logger.info("[%s] next attempt in %d s", self.channel.name, backoff)
                self._cancel.wait(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF)
                continue
            backoff = MIN_BACKOFF

            wait = seconds_to_next_track(payload)
            self._due = time.monotonic() + wait + GRACE_PERIOD

            track = RPTrack.from_api(payload)
            if track is None:
                logger.debug("[%s] incomplete track: %s", self.channel.name, payload)
            elif track != current:
                current = track
                yield track

            logger.debug("[%s] next request in %d s", self.channel.name, wait)
            self._cancel.wait(wait)

    def _store(self, track: RPTrack) -> None:
        key = (track.artist, track.title, track.album, track.year)
        row = self.db.get_track(*key)
        if row is None:
            self.db.add_track(*key, track.cover)
            row = self.db.get_track(*key)
        if row is None:
            logger.warning("[%s] could not store: %s", self.channel.name, track)
            return

        logger.info("[%s] %s - %s", self.channel.name, track.artist, track.title)
        self.db.add_played(self.channel.id, row["track"])
        self.db.add_to_playlist(self.channel.id, row["track"])
        if track.cover and track.cover != row["cover"]:
            self.db.set_cover(row["track"], track.cover)
        if shared := self.covers.share(track.artist, track.album, track.cover):
            logger.info(
                "[%s] replaced the deleted cover of %d other track(s) of the album %s",
                self.channel.name,
                shared,
                track.album,
            )

    def record(self) -> None:
        logger.debug("[%s] tracking started", self.channel.name)
        while not self._cancel.is_set():
            try:
                for track in self._track_stream():
                    self._store(track)
            except Exception:
                # One bad answer must not end the tracking of this channel
                logger.exception("[%s] unexpected error", self.channel.name)
                self._cancel.wait(10)
        logger.debug("[%s] tracking stopped", self.channel.name)


def seconds_to_next_track(payload: Mapping[str, Any]) -> int:
    """Time until the current track ends, as announced by the API."""
    try:
        return max(MIN_WAIT, int(payload["time"]) + 1)
    except (KeyError, TypeError, ValueError):
        return DEFAULT_WAIT


def create(
    conf: config.TrackingCfg,
    channels: Sequence[config.ChannelCfg],
) -> list[RPTrackRecorder]:
    db = RPTrackDatabase(conf.database, channels, conf.timezone)
    db.open()
    client = httpx2.Client(
        headers={"User-Agent": user_agent(conf.contact)},
        follow_redirects=True,
    )
    covers = Covers(db, client)
    return [RPTrackRecorder(db, channel, conf, covers) for channel in channels]
