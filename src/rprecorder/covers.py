"""Replaces links to covers that Radio Paradise has deleted."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import httpx2

from rprecorder.library import album_key

if TYPE_CHECKING:
    from rprecorder.tracker import RPTrackDatabase

logger = logging.getLogger(__name__)

# In seconds. The channel is not tracked while a link is being checked.
CHECK_TIMEOUT = 5.0
# How long the links of an album are not checked again
CHECK_INTERVAL = 7 * 24 * 3600.0


class Covers:
    def __init__(self, db: RPTrackDatabase, client: httpx2.Client):
        self._db = db
        self._client = client
        # Album -> the cover it was compared with, and when
        self._checked: dict[tuple[str, str], tuple[str, float]] = {}

    def is_gone(self, cover: str) -> bool:
        """True if the server no longer has the cover.

        Raises httpx2.HTTPError if the server gives no clear answer.
        """
        if not cover:
            return True
        resp = self._client.head(cover, timeout=CHECK_TIMEOUT)
        if resp.status_code in (404, 410):
            return True
        resp.raise_for_status()
        return False

    def share(self, artist: str, album: str, cover: str) -> int:
        """Store the cover for all tracks of the album whose own cover is gone.

        Returns the number of tracks changed.
        """
        if not cover or not album.strip():
            return 0
        key = album_key(artist, album)
        known, checked = self._checked.get(key, ("", 0.0))
        if known == cover and time.monotonic() - checked < CHECK_INTERVAL:
            return 0

        others = [t for t in self._db.get_album(artist, album) if t["cover"] != cover]
        try:
            links = {t["cover"] or "" for t in others}
            gone = {link for link in links if self.is_gone(link)}
            if gone and self.is_gone(cover):
                gone.clear()
        except httpx2.HTTPError as exc:
            logger.warning("Covers of %s - %s not checked: %s", artist, album, exc)
            return 0

        outdated = [t for t in others if (t["cover"] or "") in gone]
        for t in outdated:
            self._db.replace_cover(t["track"], t["cover"], cover)
        self._checked[key] = (cover, time.monotonic())
        return len(outdated)
