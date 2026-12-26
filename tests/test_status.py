import pathlib

from freezegun import freeze_time

from rprecorder import status


def test_healthy(tmp_path: pathlib.Path):
    path = tmp_path / "rp.db.status"
    status.write(path, 9, [])
    assert status.check(path) == (True, "tracking 9 channel(s)")


def test_silent_channel_is_named(tmp_path: pathlib.Path):
    path = tmp_path / "rp.db.status"
    status.write(path, 9, ["Velvet"])
    healthy, message = status.check(path)
    assert not healthy
    assert "Velvet" in message


def test_tracker_is_gone(tmp_path: pathlib.Path):
    path = tmp_path / "rp.db.status"
    assert not status.check(path)[0]
    with freeze_time("2026-01-01 12:00:00"):
        status.write(path, 9, [])
    with freeze_time("2026-01-01 12:05:00"):
        healthy, message = status.check(path)
    assert not healthy
    assert "300 s" in message


def test_damaged_status(tmp_path: pathlib.Path):
    path = tmp_path / "rp.db.status"
    path.write_text("{")
    assert not status.check(path)[0]
