"""State of a running rp-track, written to a file for `rp-track --health`."""

from __future__ import annotations

import json
import pathlib
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass

# A status older than this comes from a tracker that is gone or stuck
MAX_AGE = 120


@dataclass
class Status:
    timestamp: float
    channels: int
    silent: list[str]


def write(path: pathlib.Path, channels: int, silent: Sequence[str]) -> None:
    status = Status(timestamp=time.time(), channels=channels, silent=list(silent))
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(asdict(status)), encoding="utf-8")
    # A reader must never see a half-written file
    tmp.replace(path)


def check(path: pathlib.Path) -> tuple[bool, str]:
    """Return whether the tracker is healthy, and a message that says why."""
    try:
        status = Status(**json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return False, f"rp-track is not running: {path} does not exist"
    except (OSError, TypeError, ValueError) as exc:
        return False, f"{path} is not readable: {exc}"

    age = time.time() - status.timestamp
    if age > MAX_AGE:
        return False, f"rp-track is not running: last sign of life {age:.0f} s ago"
    if status.silent:
        return False, f"no answer from Radio Paradise for: {', '.join(status.silent)}"
    return True, f"tracking {status.channels} channel(s)"
