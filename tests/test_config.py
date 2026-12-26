import pathlib

import pytest

from rprecorder import config
from rprecorder.recorder import CutMode

CHANNELS = """
[[channels]]
id = 0
name = "Main Mix"
"""


def load(tmp_path: pathlib.Path, text: str) -> config.AppConfig:
    path = tmp_path / "rp.toml"
    path.write_text(text)
    return config.load_config(path)


def test_sample_configuration_is_valid():
    sample = pathlib.Path(__file__).parent.parent / "radioparadise.toml.sample"
    conf = config.load_config(sample)
    assert [c.id for c in conf.channels] == [0, 1, 2, 3, 5, 9, 13, 42, 945]


def test_tracking_and_recording_sections_are_optional(tmp_path: pathlib.Path):
    conf = load(tmp_path, CHANNELS)
    assert conf.tracking.url == config.DEFAULT_URL
    assert conf.tracking.contact is None
    assert conf.recording.start_mode == CutMode.IMMEDIATE


def test_old_url_placeholder(tmp_path: pathlib.Path):
    conf = load(tmp_path, '[tracking]\nurl = "https://example.com/?chan=%s"')
    assert conf.tracking.url == "https://example.com/?chan={chan}"


@pytest.mark.parametrize(
    "text,message",
    [
        ("[[channels]]\nid = 1", "'name'"),
        ('[tracking]\nurl = "https://example.com/"', "{chan}"),
        ('[tracking]\ntimezone = "Mars/Olympus"', "Mars/Olympus"),
        ('[recording]\nstart_mode = "later"', "'immediate' or 'on-track'"),
        ('[[streams]]\nchannel = 7\nurl = "u"\ntype = "aac"', "channel 7"),
        (CHANNELS + '[[streams]]\nchannel = 0\ntype = "aac"', "'url'"),
        ("no toml", "rp.toml"),
    ],
)
def test_unusable_configuration(tmp_path: pathlib.Path, text: str, message: str):
    with pytest.raises(config.ConfigError) as exc:
        load(tmp_path, text)
    assert message in str(exc.value)


def test_missing_configuration(tmp_path: pathlib.Path):
    with pytest.raises(config.ConfigError, match="--config"):
        config.load_config(tmp_path / "missing.toml")
