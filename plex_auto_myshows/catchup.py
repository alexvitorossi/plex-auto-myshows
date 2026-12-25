import logging
import time
from datetime import datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from plexapi.exceptions import NotFound
from plexapi.server import PlexServer
from plexapi.video import Episode, Movie

from .cache import Cache
from .marker import label


log = logging.getLogger(__name__)

META_LAST_RUN = "last_catchup_ts"
OWNER_ACCOUNT_ID = 1
OVERLAP_SECONDS = 600
PENDING_TTL_DAYS = 30


class CatchUp:
    def __init__(
        self,
        baseurl: str,
        token: str,
        cache: Cache,
        on_watched: Callable[[Episode | Movie, str | None], bool],
        lookback_hours: int,
        username_filter: str | None = None,
        tz: str = "Europe/Belgrade",
        dry_run: bool = False,
        watched_threshold: float = 0.90,
        mark_movies: bool = True,
    ):
        self.baseurl = baseurl
        self.token = token
        self.cache = cache
        self.on_watched = on_watched
        self.lookback_hours = lookback_hours
        self.username_filter = username_filter
        self.dry_run = dry_run
        self.watched_threshold = watched_threshold
        self.history_types = ("episode", "movie") if mark_movies else ("episode",)
        self.video_types = (Episode, Movie) if mark_movies else (Episode,)
        try:
            self.tz = ZoneInfo(tz)
        except ZoneInfoNotFoundError:
            log.warning("Unknown timezone %r, falling back to Europe/Belgrade", tz)
            self.tz = ZoneInfo("Europe/Belgrade")

    def _mindate(self) -> datetime:
        floor = datetime.now(self.tz) - timedelta(hours=self.lookback_hours)
        last = self.cache.get_meta(META_LAST_RUN)
        if last:
            try:
                return min(floor, datetime.fromtimestamp(float(last) - OVERLAP_SECONDS, self.tz))
            except ValueError:
                pass
        return floor

    def _retry_pending(self, server: PlexServer) -> None:
        for rating_key in self.cache.expire_pending(PENDING_TTL_DAYS):
            log.warning("Catch-up: giving up on ratingKey=%s after %d days", rating_key, PENDING_TTL_DAYS)
        for rating_key, username in self.cache.list_pending():
            try:
                item = server.fetchItem(int(rating_key))
            except NotFound:
                log.warning("Catch-up: pending ratingKey=%s is no longer in Plex, dropping", rating_key)
                self.cache.delete_pending(rating_key)
                continue
            except Exception:
                log.warning("Catch-up: failed to fetch pending ratingKey=%s", rating_key)
                continue
            self.on_watched(item, username)

    def run(self) -> None:
        started = time.time()
        mindate = self._mindate()
        log.info("Catch-up scan since %s", mindate.isoformat(timespec="seconds"))
        try:
            server = PlexServer(self.baseurl, self.token)
            if not self.dry_run:
                self._retry_pending(server)
            history = server.history(mindate=mindate)
            accounts = {int(a.id): a.name for a in server.systemAccounts() if a.name}
        except Exception:
            log.exception("Catch-up: Plex request failed")
            return

        servers: dict[int, PlexServer | None] = {}
        wanted = self.username_filter.casefold() if self.username_filter else None
        seen: set[tuple[int, str]] = set()
        processed = queued = skipped = failed = 0

        for h in history:
            if getattr(h, "type", None) not in self.history_types:
                continue
            try:
                account_id = int(getattr(h, "accountID", None))
            except (TypeError, ValueError):
                account_id = OWNER_ACCOUNT_ID if wanted is None else 0
            username = accounts.get(account_id)
            if wanted is not None and (username or "").casefold() != wanted:
                log.debug("Catch-up: skipping accountID=%s (%s)", account_id, username or "?")
                skipped += 1
                continue
            rating_key = getattr(h, "ratingKey", None)
            if rating_key is None:
                continue
            rating_key = str(rating_key)
            if (account_id, rating_key) in seen:
                continue
            seen.add((account_id, rating_key))
            if self.cache.is_watched(rating_key) or self.cache.is_pending(rating_key):
                continue

            try:
                if account_id not in servers:
                    servers[account_id] = self._server_for(server, account_id, username)
                if servers[account_id] is None:
                    skipped += 1
                    continue
                item = servers[account_id].fetchItem(int(rating_key))
            except NotFound:
                log.warning("Catch-up: ratingKey=%s not found, skipping", rating_key)
                continue
            except Exception:
                log.warning(
                    "Catch-up: failed to fetch ratingKey=%s for %s (transient)",
                    rating_key, username or "?", exc_info=True,
                )
                failed += 1
                continue
            if not isinstance(item, self.video_types):
                continue

            # Plex logs a history entry as soon as playback starts, so an episode
            # that was merely sampled shows up here. Mark only if Plex counts it
            # watched, or the resume position is past the threshold.
            duration = getattr(item, "duration", 0) or 0
            view_offset = getattr(item, "viewOffset", 0) or 0
            view_count = getattr(item, "viewCount", 0) or 0
            progress = (view_offset / duration) if duration else 0.0
            if not (view_count > 0 or progress >= self.watched_threshold):
                log.debug("Catch-up: skipping %s, only %.0f%% watched", label(item), progress * 100)
                skipped += 1
                continue
            log.info("Catch-up: %s", label(item))
            if self.on_watched(item, username):
                processed += 1
            else:
                queued += 1

        summary = f"processed {processed}, pending {queued}, skipped {skipped}, failed {failed}"
        if failed or self.dry_run:
            log.info("Catch-up done, %s; last-run timestamp not advanced", summary)
            return
        self.cache.set_meta(META_LAST_RUN, str(started))
        log.info("Catch-up done, %s", summary)

    def _server_for(
        self, admin: PlexServer, account_id: int, username: str | None
    ) -> PlexServer | None:
        if account_id == OWNER_ACCOUNT_ID:
            return admin
        if not username:
            return None
        try:
            user = admin.myPlexAccount().user(username)
        except NotFound:
            log.warning("Catch-up: Plex user %s not found on plex.tv, skipping", username)
            return None
        token = user.get_token(admin.machineIdentifier)
        if not token:
            raise RuntimeError(f"No access token for Plex user {username}")
        return PlexServer(self.baseurl, token)
