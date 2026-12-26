from __future__ import annotations

import argparse
import logging
import pathlib
import sqlite3

import httpx2
import uvicorn

from rprecorder import config, library, live, utils
from rprecorder.web.app import create_app

log = logging.getLogger(__name__)

HEALTH_TIMEOUT = 5  # seconds


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Browse the playlists recorded by rp-track in a web browser."
    )
    parser.add_argument("--verbose", action="store_true", help="Log every request")
    parser.add_argument(
        "--config",
        type=pathlib.Path,
        default=config.DEFAULT_CONFIG_FILE,
        help="TOML file with the configuration of rp-track (default: %(default)s)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Address to listen on, 0.0.0.0 for all (default: %(default)s)",
    )
    parser.add_argument(
        "--port", type=int, default=8000, help="Port to listen on (default: %(default)s)"
    )
    parser.add_argument(
        "--health",
        action="store_true",
        help="Check a running rp-web with the same --host and --port: exit code 0 if it "
        "answers, 1 if not",
    )
    return parser.parse_args()


def check(host: str, port: int) -> tuple[bool, str]:
    """Return whether rp-web answers, and a message that says why."""
    # These stand for all addresses and cannot be connected to everywhere
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    url = httpx2.URL(scheme="http", host=host, port=port, path="/api/channels")
    try:
        # A proxy from the environment must not be asked for a local address
        with httpx2.Client(trust_env=False, timeout=HEALTH_TIMEOUT) as client:
            client.get(url).raise_for_status()
    except httpx2.HTTPStatusError as exc:
        return False, f"rp-web has a problem: {url} returns {exc.response.status_code}"
    except httpx2.HTTPError as exc:
        return False, f"rp-web does not answer at {url}: {exc}"
    return True, f"rp-web answers at {url}"


def main() -> int:
    args = parse_arguments()
    utils.setup_logger(loglevel=logging.DEBUG if args.verbose else logging.INFO)

    if args.health:
        healthy, message = check(args.host, args.port)
        print(message)
        return 0 if healthy else 1

    try:
        tracking = config.load_config(args.config).tracking
        if not tracking.database.exists():
            raise config.ConfigError(
                f"{tracking.database}: not found; run rp-track first or correct "
                f"tracking.database in {args.config}"
            )
        log.info("Reading %s", tracking.database)
        lib = library.Library(tracking.database, tracking.timezone)
        lib.refresh()
    except (config.ConfigError, OSError, sqlite3.Error) as exc:
        log.error("%s", exc)
        return 1

    plays = sum(len(c) for c in lib.channels.values())
    log.info("%d plays of %d songs", plays, len(lib.songs))
    log.info("Open http://%s:%d/ in a browser, stop with Ctrl-C", args.host, args.port)
    uvicorn.run(
        create_app(lib, live.Live(tracking)),
        host=args.host,
        port=args.port,
        log_config=None,
        log_level="info" if args.verbose else "warning",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
