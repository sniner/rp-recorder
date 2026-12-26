"""Routes: each page exists as HTML and, below /api, as JSON."""

from __future__ import annotations

import logging
import pathlib
import sqlite3
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from rprecorder.library import Library
from rprecorder.live import Live
from rprecorder.web import views
from rprecorder.web.views import NotFound, Views

log = logging.getLogger(__name__)

HERE = pathlib.Path(__file__).parent

templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["period"] = views.period
templates.env.filters["by_month"] = views.by_month
templates.env.filters["thousands"] = lambda n: f"{n:,}"
templates.env.filters["day"] = lambda d: f"{d.day} {d:%b %Y}"
templates.env.filters["clock"] = lambda d: f"{d:%H:%M}"
templates.env.filters["ago"] = views.ago
# Radio Paradise has each cover in three sizes: l, m and s
templates.env.filters["medium"] = lambda url: url.replace("/covers/l/", "/covers/m/")


def get_views(request: Request) -> Views:
    library: Library = request.app.state.library
    try:
        library.refresh()
    except sqlite3.Error as exc:
        log.warning("%s: %s; showing what was read before", library.path, exc)
    return Views(library, request.app.state.live.streams)


ViewsDep = Annotated[Views, Depends(get_views)]
Page = Annotated[int, Query(ge=1)]

api = APIRouter(prefix="/api", tags=["playlists"])
pages = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)


def on_air(request: Request, v: Views, channel: int) -> views.NowView:
    live: Live = request.app.state.live
    if channel not in {c.id for c in v.channels()}:
        raise NotFound(f"Nothing recorded for channel {channel}.")
    song = live.now(channel)
    if song is None:
        raise HTTPException(502, "Radio Paradise does not answer.")
    return v.now(channel, song)


# API


@api.get("/channels")
def api_channels(v: ViewsDep) -> list[views.ChannelRef]:
    """All channels with recorded plays."""
    return v.channels()


@api.get("/channels/{channel}")
def api_channel(v: ViewsDep, channel: int) -> views.ChannelView:
    """Latest plays, length of a round by month, changes in the last round."""
    return v.channel(channel)


@api.get("/channels/{channel}/now")
def api_now(request: Request, v: ViewsDep, channel: int) -> views.NowView:
    """The song on the air, its last play and what usually follows it."""
    return on_air(request, v, channel)


@api.get("/channels/{channel}/days/{day}")
def api_day(v: ViewsDep, channel: int, day: date) -> views.DayView:
    """Everything a channel played on a day."""
    return v.day(day, channel)


@api.get("/songs/random")
def api_random(
    v: ViewsDep, count: Annotated[int, Query(ge=1, le=100)] = 1
) -> list[views.SongRef]:
    """Songs picked at random."""
    return v.picks(count)


@api.get("/songs/{song}")
def api_song(v: ViewsDep, song: int) -> views.SongView:
    """A song: what was played before and after it, when and where it was played."""
    return v.song(song)


@api.get("/artists/{artist}")
def api_artist(v: ViewsDep, artist: int) -> views.ArtistView:
    """An artist with all songs and albums."""
    return v.artist(artist)


@api.get("/albums/{album}")
def api_album(v: ViewsDep, album: int) -> views.AlbumView:
    """The songs played from an album."""
    return v.album(album)


@api.get("/years")
def api_years(v: ViewsDep) -> list[views.YearCount]:
    """Number of songs by year of release."""
    return v.years()


@api.get("/years/{year}")
def api_year(v: ViewsDep, year: int) -> views.YearView:
    """The songs released in a year."""
    return v.year(year)


@api.get("/new")
def api_new(v: ViewsDep, channel: int | None = None, page: Page = 1) -> views.ArrivalPage:
    """Songs by their first play, newest first.

    `since` is set if the recording had paused before: the song may have been new at
    any time from then on.
    """
    return v.arrivals(channel, page)


@api.get("/search")
def api_search(
    v: ViewsDep, q: str, limit: Annotated[int, Query(ge=1, le=1000)] = 60
) -> views.SearchView:
    """Songs whose artist, title or album contain all words."""
    return v.search(q, limit)


# Pages


def render(request: Request, v: Views, name: str, **context: object) -> Response:
    context["all_channels"] = v.channels()
    return templates.TemplateResponse(request, name, context)


@pages.get("/")
def home(request: Request, v: ViewsDep) -> Response:
    return render(request, v, "home.html", view=v.home())


@pages.get("/picks")
def picks(request: Request, v: ViewsDep) -> Response:
    return render(request, v, "_picks.html", picks=v.picks(12))


@pages.get("/player/{channel}")
def player(request: Request, v: ViewsDep, channel: int) -> Response:
    return render(request, v, "_now.html", view=on_air(request, v, channel))


@pages.get("/random")
def random_song(v: ViewsDep) -> Response:
    found = v.picks(1)
    return RedirectResponse(f"/song/{found[0].id}" if found else "/", status_code=303)


@pages.get("/song/{song}")
def song_page(request: Request, v: ViewsDep, song: int) -> Response:
    return render(request, v, "song.html", view=v.song(song))


@pages.get("/artist/{artist}")
def artist_page(request: Request, v: ViewsDep, artist: int) -> Response:
    return render(request, v, "artist.html", view=v.artist(artist))


@pages.get("/album/{album}")
def album_page(request: Request, v: ViewsDep, album: int) -> Response:
    return render(request, v, "album.html", view=v.album(album))


@pages.get("/years")
def years_page(request: Request, v: ViewsDep) -> Response:
    return render(request, v, "years.html", years=v.years())


@pages.get("/year/{year}")
def year_page(request: Request, v: ViewsDep, year: int) -> Response:
    return render(request, v, "year.html", view=v.year(year))


@pages.get("/new")
def new_page(
    request: Request, v: ViewsDep, channel: int | None = None, page: Page = 1
) -> Response:
    return render(request, v, "new.html", view=v.arrivals(channel, page))


@pages.get("/channel/{channel}")
def channel_page(request: Request, v: ViewsDep, channel: int) -> Response:
    return render(request, v, "channel.html", view=v.channel(channel))


@pages.get("/channel/{channel}/{day}")
def day_page(request: Request, v: ViewsDep, channel: int, day: date) -> Response:
    return render(request, v, "day.html", view=v.day(day, channel))


@pages.get("/search")
def search_page(request: Request, v: ViewsDep, q: str = "") -> Response:
    headers = request.headers
    whole = "HX-Boosted" in headers or "HX-History-Restore-Request" in headers
    typing = "HX-Request" in headers and not whole
    name = "_results.html" if typing else "search.html"
    response = render(request, v, name, view=v.search(q))
    response.headers["Vary"] = "HX-Request, HX-Boosted, HX-History-Restore-Request"
    return response


def not_found(request: Request, exc: Exception) -> Response:
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": str(exc)}, status_code=404)
    v = Views(request.app.state.library, request.app.state.live.streams)
    context = {"message": str(exc), "all_channels": v.channels()}
    return templates.TemplateResponse(request, "missing.html", context, status_code=404)


def create_app(library: Library, live: Live) -> FastAPI:
    app = FastAPI(
        title="rp-recorder",
        description="The recorded playlists of Radio Paradise",
    )
    app.state.library = library
    app.state.live = live
    app.include_router(api)
    app.include_router(pages)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.add_exception_handler(NotFound, not_found)
    return app
