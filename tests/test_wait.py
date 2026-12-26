import pytest

from rprecorder import tracker


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({"time": 120}, 121),
        ({"time": "120"}, 121),
        ({"time": 0}, tracker.MIN_WAIT),
        ({"time": None}, tracker.DEFAULT_WAIT),
        ({"time": "soon"}, tracker.DEFAULT_WAIT),
        ({}, tracker.DEFAULT_WAIT),
    ],
)
def test_seconds_to_next_track(payload: dict[str, object], expected: int):
    assert tracker.seconds_to_next_track(payload) == expected
