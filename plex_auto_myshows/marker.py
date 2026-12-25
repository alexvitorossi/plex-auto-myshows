import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from plexapi.video import Episode, Movie

from .cache import Cache
from .matcher import Matcher
from .myshows import MyShowsClient


log = logging.getLogger(__name__)


def label(item: Episode | Movie) -> str:
    if isinstance(item, Movie):
        return f"{item.title} ({item.year or '?'})"
    return f"{item.grandparentTitle} S{item.seasonNumber or 0:02d}E{item.index or 0:02d}"


class Marker:
    def __init__(
        self,
        matcher: Matcher,
        client: MyShowsClient,
        cache: Cache,
        dry_run: bool = False,
        mark_movies: bool = True,
    ):
        self.matcher = matcher
        self.client = client
        self.cache = cache
        self.dry_run = dry_run
        self.mark_movies = mark_movies
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="marker")

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def submit(self, item: Episode | Movie, username: str | None = None) -> None:
        rating_key = str(item.ratingKey)
        if not self.dry_run and not self.cache.is_watched(rating_key):
            self.cache.add_pending(rating_key, username)
        self._executor.submit(self.mark, item, username)

    def mark(self, item: Episode | Movie, username: str | None = None) -> bool:
        rating_key = str(item.ratingKey)
        is_movie = isinstance(item, Movie)
        with self._lock:
            try:
                if self.cache.is_watched(rating_key):
                    return True
                if is_movie and not self.mark_movies:
                    self.cache.delete_pending(rating_key)
                    return True

                if is_movie:
                    kind, myshows_id = "movie_id", self.matcher.resolve_movie_id(item)
                else:
                    kind, myshows_id = "episode_id", self.matcher.resolve_episode_id(item)
                if self.dry_run:
                    log.info(
                        "[DRY-RUN] would mark watched: %s (by %s), MyShows %s=%s",
                        label(item), username or "?", kind, myshows_id or "not found",
                    )
                    return True

                if myshows_id is None:
                    log.warning("No MyShows match for %s; will retry on next catch-up", label(item))
                    self.cache.add_pending(rating_key, username)
                    return False

                if is_movie:
                    self.client.watch_movie(myshows_id)
                else:
                    self.client.check_episode(myshows_id)
                self.cache.mark_watched(rating_key, myshows_id)
                log.info("Marked watched on MyShows: %s %s=%s", label(item), kind, myshows_id)
                return True
            except Exception:
                log.exception("Failed to mark ratingKey=%s; will retry on next catch-up", rating_key)
                if not self.dry_run:
                    self.cache.add_pending(rating_key, username)
                return False
