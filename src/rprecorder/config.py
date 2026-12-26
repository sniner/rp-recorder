from __future__ import annotations

import logging
import pathlib
import tomllib
from dataclasses import dataclass
from datetime import tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from rprecorder import recorder

DEFAULT_CONFIG_FILE = "radioparadise.toml"
DEFAULT_RECORDINGS_DIR = "./recordings"
DEFAULT_DATABASE_PATH = "./rp-tracks.db"
DEFAULT_URL = "https://api.radioparadise.com/api/now_playing?chan={chan}"
DEFAULT_TIMEZONE = "UTC"


log = logging.getLogger(__name__)


class ConfigError(Exception):
    """The configuration file is missing or not usable."""


@dataclass
class ChannelCfg:
    id: int
    name: str


@dataclass
class TrackingCfg:
    url: str  # e.g. "https://...now_playing?chan=%s" or "...?chan={chan}"
    contact: str | None  # sent to the API in the User-Agent
    database: pathlib.Path  # SQLite database path
    timezone: tzinfo

    @property
    def status_file(self) -> pathlib.Path:
        """Where the running tracker reports its state, next to the database."""
        return self.database.with_name(self.database.name + ".status")


@dataclass
class RecordingCfg:
    output: pathlib.Path
    cuesheet: bool = False
    tracklist: bool = True
    matroska: bool = True
    start_mode: recorder.CutMode = recorder.CutMode.IMMEDIATE
    stop_mode: recorder.CutMode = recorder.CutMode.IMMEDIATE


@dataclass
class StreamCfg:
    channel: ChannelCfg
    url: str
    type: str
    cuesheet: bool | None = None
    tracklist: bool | None = None


@dataclass
class AppConfig:
    channels: list[ChannelCfg]
    tracking: TrackingCfg
    recording: RecordingCfg
    streams: list[StreamCfg]


def _coerce_url_template(s: str) -> str:
    # %s is the older placeholder
    return s.replace("%s", "{chan}")


def _cut_mode(section: dict[str, Any], key: str) -> recorder.CutMode:
    value = section.get(key) or recorder.CutMode.IMMEDIATE.value
    try:
        return recorder.CutMode(value)
    except ValueError:
        modes = " or ".join(repr(m.value) for m in recorder.CutMode)
        raise ConfigError(f"recording.{key} is {value!r}, expected {modes}") from None


def _tracking(section: dict[str, Any]) -> TrackingCfg:
    url = _coerce_url_template(section.get("url") or DEFAULT_URL)
    if "{chan}" not in url:
        raise ConfigError(f"tracking.url needs '{{chan}}' for the channel number: {url}")
    tz_name = section.get("timezone") or DEFAULT_TIMEZONE
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError(f"tracking.timezone is unknown: {tz_name!r}") from None
    return TrackingCfg(
        url=url,
        contact=section.get("contact") or None,
        database=pathlib.Path(section.get("database", DEFAULT_DATABASE_PATH)),
        timezone=tz,
    )


def _recording(section: dict[str, Any]) -> RecordingCfg:
    return RecordingCfg(
        output=pathlib.Path(section.get("output", DEFAULT_RECORDINGS_DIR)),
        cuesheet=bool(section.get("cuesheet", False)),
        tracklist=bool(section.get("tracklist", True)),
        matroska=bool(section.get("matroska", True)),
        start_mode=_cut_mode(section, "start_mode"),
        stop_mode=_cut_mode(section, "stop_mode"),
    )


def _read(path: pathlib.Path) -> dict[str, Any]:
    try:
        with path.open("rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(
            f"{path}: not found; name a configuration file with --config"
        ) from None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def load_config(path: str | pathlib.Path) -> AppConfig:
    data = _read(pathlib.Path(path))

    try:
        channels = [
            ChannelCfg(id=c["id"], name=c["name"]) for c in data.get("channels", [])
        ]
    except KeyError as exc:
        raise ConfigError(f"{path}: a [[channels]] entry has no {exc}") from None
    by_id = {c.id: c for c in channels}

    tracking = _tracking(data.get("tracking", {}))
    recording = _recording(data.get("recording", {}))

    streams: list[StreamCfg] = []
    for st in data.get("streams", []):
        try:
            stream = StreamCfg(
                channel=by_id[st["channel"]],
                url=st["url"],
                type=st["type"],
                cuesheet=bool(st.get("cuesheet") or recording.cuesheet),
                tracklist=bool(st.get("tracklist") or recording.tracklist),
            )
        except KeyError as exc:
            if st.get("channel") is not None and st["channel"] not in by_id:
                raise ConfigError(
                    f"{path}: a stream uses channel {st['channel']}, "
                    "but no [[channels]] entry has this id"
                ) from None
            raise ConfigError(f"{path}: a [[streams]] entry has no {exc}") from None
        streams.append(stream)

    return AppConfig(
        channels=channels,
        tracking=tracking,
        recording=recording,
        streams=streams,
    )
