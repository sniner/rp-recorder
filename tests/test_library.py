import pathlib
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from rprecorder import library
from rprecorder.library import Library
from rprecorder.live import Live, OnAir
from rprecorder.web import views
from rprecorder.web.app import create_app

BERLIN = ZoneInfo("Europe/Berlin")
START = datetime(2023, 5, 1, tzinfo=BERLIN)
STEP = timedelta(minutes=4)
# 150 songs of 4 minutes: a round of 10 hours
ROUND = [f"Song {n}" for n in range(150)]


class OffAir(Live):
    """Radio Paradise as the tests want it, without a network."""

    def __init__(self, song: OnAir | None = None):
        self.song = song

    @property
    def streams(self) -> dict[int, str]:
        return {2: "https://example.com/rock"}

    def now(self, channel: int) -> OnAir | None:
        return self.song


def on_air(title: str) -> OnAir:
    name = f"Artist - {title}"
    return OnAir(name, "Artist", title, "Album", 1994, "", ends=None)


class Recording:
    """Writes a database as rp-track does."""

    def __init__(self, path: pathlib.Path):
        self.path = path
        self.now = START
        with sqlite3.connect(path) as conn:
            conn.executescript("""
                CREATE TABLE tracks (track INTEGER PRIMARY KEY, artist TEXT, title TEXT,
                    album TEXT, year INTEGER, cover TEXT);
                CREATE TABLE playlists (time TEXT, channel INTEGER, track INTEGER);
                CREATE TABLE channels (channel INTEGER PRIMARY KEY, name TEXT);
                INSERT INTO channels VALUES (0, 'Main'), (2, 'Rock');
            """)

    def track(
        self, title: str, artist: str = "Artist", album: str = "Album", year: int = 1994
    ) -> int:
        row = (artist, title, album, year)
        with sqlite3.connect(self.path) as conn:
            found = conn.execute(
                "SELECT track FROM tracks WHERE (artist, title, album, year)=(?,?,?,?)",
                row,
            ).fetchone()
            if found:
                return found[0]
            cursor = conn.execute(
                "INSERT INTO tracks(artist, title, album, year) VALUES (?,?,?,?)", row
            )
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def play(self, titles: Sequence[str], channel: int = 0) -> None:
        tracks = {t: self.track(t) for t in titles}
        rows: list[tuple[str, int, int]] = []
        for title in titles:
            rows.append((self.now.isoformat(), channel, tracks[title]))
            self.now += STEP
        with sqlite3.connect(self.path) as conn:
            conn.executemany("INSERT INTO playlists VALUES (?,?,?)", rows)

    def pause(self, days: int) -> None:
        self.now += timedelta(days=days)

    def library(self) -> Library:
        lib = Library(self.path, BERLIN)
        lib.refresh()
        return lib


@pytest.fixture
def rec(tmp_path: pathlib.Path) -> Recording:
    return Recording(tmp_path / "rp.db")


def titles(songs: Sequence[library.Song]) -> set[str]:
    return {s.latest.title for s in songs}


def test_spellings_and_releases_are_one_song(rec: Recording):
    first = rec.track("Don't Stop", "The Sweet", "Single", 1978)
    second = rec.track("Don’t  stop", "Sweet", "Best Of", 1990)
    other = rec.track("Other", "sweet")
    lib = rec.library()
    song = lib.song(second)
    assert song is lib.song(first)
    assert song is not None
    assert (song.id, len(song.tracks)) == (first, 2)
    assert {s.id for s in lib.artists[song.artist_id]} == {first, other}


def test_a_replaced_cover_is_noticed(rec: Recording, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(library, "REFRESH_INTERVAL", 0)
    track = rec.track("A")
    lib = rec.library()
    with sqlite3.connect(rec.path) as conn:
        conn.execute("UPDATE tracks SET cover='new.jpg' WHERE track=?", (track,))
    lib.refresh()
    song = lib.song(track)
    assert song is not None
    assert song.latest.cover == "new.jpg"
    assert [t.cover for t in lib.albums[track]] == ["new.jpg"]


def test_an_artist_called_the_the():
    assert library.artist_key("The The") == "the"
    assert library.artist_key("The ") == "the"


def test_search_finds_all_words_in_any_spelling(rec: Recording):
    rec.track("Come Together", "The Beatles", "Abbey Road")
    rec.track("Yesterday", "The Beatles", "Help!")
    lib = rec.library()
    assert titles(lib.search("ROAD the beatles")) == {"Come Together"}
    assert lib.search("  ") == []


def test_neighbours_ignore_pauses(rec: Recording):
    rec.play(["A", "B", "C", "A", "B"])
    rec.pause(1)
    rec.play(["D", "B"])
    lib = rec.library()
    (b,) = lib.search("b")[:1]
    assert b.latest.title == "B"
    after = lib.neighbours([b], 1)
    assert [(n.song.latest.title, n.count) for n in after] == [("C", 1)]
    before = lib.neighbours([b], -1)
    assert [(n.song.latest.title, n.count) for n in before] == [("A", 2), ("D", 1)]


def test_times_without_an_offset_are_local(rec: Recording):
    rec.play(["A"])
    track = rec.track("B")
    with sqlite3.connect(rec.path) as conn:
        row = ("2023-05-01T00:04:00.123456", 0, track)
        conn.execute("INSERT INTO playlists VALUES (?,?,?)", row)
    log = rec.library().channels[0]
    assert log.times[1] - log.times[0] == pytest.approx(240.123456)


def test_rp_track_can_write_while_the_database_is_read(
    rec: Recording, monkeypatch: pytest.MonkeyPatch
):
    rec.play(ROUND)
    monkeypatch.setattr(library, "BATCH", 40)
    lib = Library(rec.path, BERLIN)
    add_play = lib._add_play

    def write_and_add(channel: int, song: library.Song, moment: float) -> None:
        if not lib.channels[0].times:
            with sqlite3.connect(rec.path, timeout=0) as conn:
                conn.execute("INSERT INTO channels VALUES (3, 'Globe')")
        add_play(channel, song, moment)

    monkeypatch.setattr(lib, "_add_play", write_and_add)
    lib.refresh()
    assert len(lib.channels[0]) == len(ROUND)


def test_new_plays_are_picked_up(rec: Recording, monkeypatch: pytest.MonkeyPatch):
    rec.play(["A"])
    lib = rec.library()
    rec.play(["B", "A"])
    lib.refresh()
    assert len(lib.channels[0]) == 1
    monkeypatch.setattr(library, "REFRESH_INTERVAL", 0)
    lib.refresh()
    assert len(lib.channels[0]) == 3
    assert lib.search("a")[0].count == 2


def test_the_length_of_a_round(rec: Recording):
    rec.play(ROUND * 4)
    assert rec.library().rounds(0) == {"2023-05": 10.0}


def test_no_round_without_repetition(rec: Recording):
    rec.play([f"Once {n}" for n in range(300)])
    assert rec.library().rounds(0) == {}


def test_changes_between_two_rounds(rec: Recording):
    changed = ["New" if t == "Song 70" else t for t in ROUND]
    rec.play(ROUND * 4 + changed)
    changes = rec.library().changes(0)
    assert changes is not None
    assert titles(changes.added) == {"New"}
    assert titles(changes.removed) == {"Song 70"}


def test_arrivals_leave_out_the_start_and_mark_a_pause(rec: Recording):
    rec.play(ROUND * 3 + ["Fresh"] + ROUND)
    rec.pause(20)
    rec.play([*ROUND[:50], "Unsure", *ROUND[50:]] + ROUND)
    found = rec.library().arrivals()
    assert [(a.song.latest.title, a.since is None) for a in found] == [
        ("Unsure", False),
        ("Fresh", True),
    ]


def test_stays_end_when_a_song_is_dropped_but_not_at_a_pause(rec: Recording):
    without = [t for t in ROUND if t != "Song 9"]
    rec.play(ROUND * 2)
    rec.pause(20)
    rec.play(ROUND + without * 5 + ROUND)
    lib = rec.library()
    song = next(s for s in lib.search("song 9") if s.latest.title == "Song 9")
    first, second = lib.stays(song, 0)
    assert (first.count, first.open_start, first.open_end) == (3, True, False)
    assert (second.count, second.open_start, second.open_end) == (1, False, True)


def test_all_pages_and_the_api(rec: Recording):
    rec.play(ROUND * 3 + ["Fresh"] + ROUND)
    rec.play(["Song 1"], channel=2)
    client = TestClient(create_app(rec.library(), OffAir()))
    song = client.get("/api/search", params={"q": "fresh"}).json()["songs"][0]
    paths = [
        "/",
        "/picks",
        "/random",
        "/new",
        "/new?channel=0",
        "/years",
        "/year/1994",
        "/channel/0",
        "/channel/2",
        "/channel/0/2023-05-01",
        "/channel/0/2022-01-01",
        "/search?q=song",
        f"/song/{song['id']}",
        f"/artist/{song['artist_id']}",
        f"/album/{song['album_id']}",
        "/api/channels",
        "/api/channels/0",
        "/api/channels/0/days/2023-05-01",
        f"/api/songs/{song['id']}",
        "/api/songs/random?count=3",
        f"/api/artists/{song['artist_id']}",
        f"/api/albums/{song['album_id']}",
        "/api/years",
        "/api/years/1994",
        "/api/new",
    ]
    assert {p: client.get(p).status_code for p in paths} == dict.fromkeys(paths, 200)


def test_unknown_things_are_not_found(rec: Recording):
    client = TestClient(create_app(rec.library(), OffAir()))
    assert client.get("/").status_code == 200
    page = client.get("/song/1")
    assert page.status_code == 404
    assert "There is no song 1." in page.text
    assert client.get("/api/songs/1").json() == {"detail": "There is no song 1."}


def test_names_are_escaped(rec: Recording):
    track = rec.track("<script>alert(1)</script>")
    client = TestClient(create_app(rec.library(), OffAir()))
    assert "<script>alert" not in client.get(f"/song/{track}").text


@pytest.mark.parametrize(
    ("hours", "text"), [(33, "33 hours"), (132, "5.5 days"), (596, "25 days")]
)
def test_period(hours: float, text: str):
    assert views.period(hours) == text


def test_the_play_going_on_now_is_not_the_last_play(rec: Recording):
    rec.play(["A", "B", "A"])
    lib = rec.library()
    song = lib.find("artist - a")
    assert song is not None
    log = lib.channels[0]
    assert lib.previous_play(song, 0, log.times[2] + 60) == 0
    assert lib.previous_play(song, 0, log.times[2] + library.DAY) == 2
    assert lib.previous_play(song, 2, log.times[2]) is None


def test_the_player_shows_what_followed(rec: Recording):
    rec.play(["A", "B", "A", "B", "A", "C", "A", "C", "A", "D", "X"])
    client = TestClient(create_app(rec.library(), OffAir(on_air("A"))))
    now = client.get("/api/channels/0/now").json()
    assert now["plays"] == 5
    assert [
        (f["song"]["title"], f["count"], f["last_time"]) for f in now["followers"]
    ] == [
        ("C", 2, False),
        ("B", 2, False),
        ("D", 1, True),
    ]
    page = client.get("/player/0")
    assert page.status_code == 200
    assert "last time" in page.text


def test_the_player_falls_back_to_other_channels(rec: Recording):
    rec.play(["A", "B"])
    rec.play(["C"], channel=2)
    client = TestClient(create_app(rec.library(), OffAir(on_air("A"))))
    now = client.get("/api/channels/2/now").json()
    assert (now["last"]["channel"]["id"], now["plays"]) == (0, 1)
    assert "never here before" in client.get("/player/2").text


def test_the_player_with_an_unknown_song_or_no_answer(rec: Recording):
    rec.play(["A"])
    client = TestClient(create_app(rec.library(), OffAir(on_air("Unheard"))))
    assert "Never recorded before." in client.get("/player/0").text
    assert client.get("/player/77").status_code == 404
    silent = TestClient(create_app(rec.library(), OffAir()))
    assert silent.get("/player/0").status_code == 502


def test_search_sends_a_whole_page_unless_somebody_is_typing(rec: Recording):
    rec.play(["A"])
    client = TestClient(create_app(rec.library(), OffAir()))
    typing = {"HX-Request": "true"}
    assert "<main" not in client.get("/search?q=a", headers=typing).text
    for header in ("HX-Boosted", "HX-History-Restore-Request"):
        headers = typing | {header: "true"}
        assert "<main" in client.get("/search?q=a", headers=headers).text


@pytest.mark.parametrize(
    ("hours", "text"),
    [(0.5, "within the last hour"), (5, "5 hours ago"), (72, "3 days ago")],
)
def test_ago(hours: float, text: str):
    assert views.ago(datetime.now(BERLIN) - timedelta(hours=hours)) == text
