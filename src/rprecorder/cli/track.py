from __future__ import annotations

import argparse
import logging
import pathlib
import signal
import sqlite3
import threading

from rprecorder import config, status, tracker, utils

log = logging.getLogger(__name__)

STATUS_INTERVAL = 15  # seconds


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Record which tracks Radio Paradise plays, until interrupted."
    )

    parser.add_argument("--logfile", type=pathlib.Path, help="Log file path")
    parser.add_argument("--verbose", action="store_true", help="Set log level to DEBUG")
    parser.add_argument(
        "--config",
        type=pathlib.Path,
        default=config.DEFAULT_CONFIG_FILE,
        help="TOML file with tracking configuration (default: %(default)s)",
    )
    parser.add_argument(
        "--health",
        action="store_true",
        help="Check a running rp-track with the same configuration: exit code 0 if all "
        "channels are tracked, 1 if not",
    )

    return parser.parse_args()


def run(conf: config.AppConfig, stop_event: threading.Event) -> None:
    """Track all channels until stop_event is set."""
    tracking = conf.tracking
    tracking.database.parent.mkdir(parents=True, exist_ok=True)
    trackers = tracker.create(tracking, conf.channels)
    threads = [threading.Thread(target=t.record, name=t.channel.name) for t in trackers]
    for thread in threads:
        thread.start()
    log.info("Tracking %d channel(s) into %s", len(trackers), tracking.database)

    try:
        while not stop_event.is_set():
            silent = [t.channel.name for t in trackers if t.is_silent]
            status.write(tracking.status_file, len(trackers), silent)
            stop_event.wait(STATUS_INTERVAL)
    finally:
        for t in trackers:
            t.stop()
        for thread in threads:
            thread.join()
        tracking.status_file.unlink(missing_ok=True)
    log.info("Stopped")


def main() -> int:
    args = parse_arguments()

    utils.setup_logger(
        logfile=args.logfile,
        loglevel=logging.DEBUG if args.verbose else logging.INFO,
    )

    stop_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda _sig, _frame: stop_event.set())

    try:
        conf = config.load_config(args.config)
        if args.health:
            healthy, message = status.check(conf.tracking.status_file)
            print(message)
            return 0 if healthy else 1
        if not conf.channels:
            raise config.ConfigError(
                f"{args.config}: no [[channels]] entry, nothing to do"
            )
        run(conf, stop_event)
    except (config.ConfigError, OSError, sqlite3.Error) as exc:
        log.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
