import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from plexapi.video import Episode

from .cache import Cache
from .matcher import Matcher
from .myshows import MyShowsClient


log = logging.getLogger(__name__)


def _label(episode: Episode) -> str:
    return f"{episode.grandparentTitle} S{episode.seasonNumber or 0:02d}E{episode.index or 0:02d}"


class Marker:
    def __init__(self, matcher: Matcher, client: MyShowsClient, cache: Cache, dry_run: bool = False):
        self.matcher = matcher
        self.client = client
        self.cache = cache
        self.dry_run = dry_run
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="marker")

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def submit(self, episode: Episode, username: str | None = None) -> None:
        rating_key = str(episode.ratingKey)
        if not self.dry_run and not self.cache.is_watched(rating_key):
            self.cache.add_pending(rating_key, username)
        self._executor.submit(self.mark, episode, username)

    def mark(self, episode: Episode, username: str | None = None) -> bool:
        rating_key = str(episode.ratingKey)
        with self._lock:
            try:
                if self.cache.is_watched(rating_key):
                    return True

                episode_id = self.matcher.resolve_episode_id(episode)
                if self.dry_run:
                    log.info(
                        "[DRY-RUN] would mark watched: %s (by %s), MyShows episode_id=%s",
                        _label(episode), username or "?", episode_id or "not found",
                    )
                    return True

                if episode_id is None:
                    log.warning("No MyShows match for %s; will retry on next catch-up", _label(episode))
                    self.cache.add_pending(rating_key, username)
                    return False

                self.client.check_episode(episode_id)
                self.cache.mark_watched(rating_key, episode_id)
                log.info("Marked watched on MyShows: %s episode_id=%s", _label(episode), episode_id)
                return True
            except Exception:
                log.exception("Failed to mark ratingKey=%s; will retry on next catch-up", rating_key)
                if not self.dry_run:
                    self.cache.add_pending(rating_key, username)
                return False
