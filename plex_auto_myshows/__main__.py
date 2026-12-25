import logging
import signal
import sqlite3
import sys

from . import __version__
from .alerts.playing import PlayingHandler
from .cache import Cache
from .catchup import CatchUp
from .config import Config
from .healthcheck import start_healthcheck
from .marker import Marker
from .matcher import Matcher
from .myshows import MyShowsClient
from .plex_listener import PlexListener
from .scheduler import schedule_periodic


def _stop(signum, frame) -> None:
    sys.exit(0)


def main() -> int:
    signal.signal(signal.SIGTERM, _stop)
    cfg = Config.from_env()
    logging.basicConfig(
        level=cfg.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log = logging.getLogger("plex-auto-myshows")
    log.info(
        "Starting plex-auto-myshows v%s (dry_run=%s, movies=%s)",
        __version__, cfg.dry_run, cfg.mark_movies,
    )

    try:
        cache = Cache(cfg.data_dir)
    except (OSError, sqlite3.OperationalError) as e:
        log.error(
            "Cannot write to %s (%s). The container runs as uid 1000: "
            "run `sudo chown -R 1000:1000 ./data` on the host.",
            cfg.data_dir, e,
        )
        return 1
    myshows = MyShowsClient(
        cfg.myshows_client_id,
        cfg.myshows_client_secret,
        cfg.myshows_login,
        cfg.myshows_password,
        session_path=f"{cfg.data_dir}/myshows_token.json",
    )
    marker = Marker(
        Matcher(myshows, cache), myshows, cache,
        dry_run=cfg.dry_run, mark_movies=cfg.mark_movies,
    )

    playing_handler = PlayingHandler(
        on_watched=marker.submit,
        username_filter=cfg.plex_username,
        watched_threshold=cfg.watched_threshold,
        mark_movies=cfg.mark_movies,
    )
    listener = PlexListener(
        baseurl=cfg.plex_url,
        token=cfg.plex_token,
        handler=playing_handler.handle,
        on_server=playing_handler.set_server,
    )
    start_healthcheck(listener.is_healthy, listener.is_alive)

    try:
        myshows.authenticate()
    except Exception:
        log.exception("MyShows authentication failed (will retry lazily on first event)")

    catchup = CatchUp(
        cfg.plex_url, cfg.plex_token, cache, marker.mark,
        lookback_hours=cfg.catchup_lookback_hours,
        username_filter=cfg.plex_username,
        tz=cfg.timezone,
        dry_run=cfg.dry_run,
        watched_threshold=cfg.watched_threshold,
        mark_movies=cfg.mark_movies,
    )
    schedule_periodic(
        "catchup", cfg.catchup_interval_hours * 3600, catchup.run, run_now=cfg.catchup_on_start
    )

    try:
        listener.run_forever()
    finally:
        log.info("Stopping")
        marker.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
