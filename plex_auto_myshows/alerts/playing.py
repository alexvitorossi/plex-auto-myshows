import logging
from collections import OrderedDict
from typing import Callable

from plexapi.server import PlexServer
from plexapi.video import Episode, Movie

from ..marker import label


log = logging.getLogger(__name__)

WATCHED_THRESHOLD = 0.90
SESSION_CACHE_MAX = 100


class PlayingHandler:
    def __init__(
        self,
        on_watched: Callable[[Episode | Movie, str | None], object],
        username_filter: str | None = None,
        server: PlexServer | None = None,
        watched_threshold: float = WATCHED_THRESHOLD,
        mark_movies: bool = True,
    ):
        self.server = server
        self.on_watched = on_watched
        self.username_filter = username_filter
        self.watched_threshold = watched_threshold
        self.video_types = (Episode, Movie) if mark_movies else (Episode,)
        self._users: "OrderedDict[tuple, str]" = OrderedDict()
        self._offsets: "OrderedDict[tuple, int]" = OrderedDict()

    def set_server(self, server: PlexServer) -> None:
        self.server = server

    def handle(self, msg: dict) -> None:
        if msg.get("type") != "playing":
            return
        for note in msg.get("PlaySessionStateNotification", []):
            try:
                self._on_note(note)
            except Exception:
                log.exception("Failed to handle playing note: %s", note)

    @staticmethod
    def _remember(cache: OrderedDict, key: tuple, value) -> None:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > SESSION_CACHE_MAX:
            cache.popitem(last=False)

    def _resolve_username(self, key: tuple) -> str | None:
        if key in self._users:
            return self._users[key]
        machine_id = key[0]
        if not machine_id or self.server is None:
            return None
        try:
            for s in self.server.sessions():
                for p in getattr(s, "players", []) or []:
                    if getattr(p, "machineIdentifier", None) == machine_id:
                        users = getattr(s, "usernames", None) or []
                        if users:
                            self._remember(self._users, key, users[0])
                            return users[0]
        except Exception:
            log.exception("Failed to resolve username for machine_id=%s", machine_id)
        return None

    def _on_note(self, note: dict) -> None:
        state = note.get("state")
        rating_key = note.get("ratingKey")
        view_offset = note.get("viewOffset") or 0
        if not rating_key:
            return
        key = (note.get("clientIdentifier"), str(note.get("sessionKey")), str(rating_key))

        # Resolve username while the session is active; it can disappear by stopped.
        if state in ("playing", "buffering"):
            self._resolve_username(key)
            if view_offset:
                self._remember(self._offsets, key, view_offset)
            return

        if state not in ("stopped", "paused"):
            return

        view_offset = view_offset or self._offsets.get(key, 0)
        username = self._resolve_username(key)

        if self.username_filter:
            if (username or "").casefold() != self.username_filter.casefold():
                log.debug(
                    "Skipping ratingKey=%s for username=%s; filter=%s",
                    rating_key, username or "?", self.username_filter,
                )
                return

        try:
            item = self.server.fetchItem(int(rating_key))
        except Exception:
            log.exception("Failed to fetch item ratingKey=%s", rating_key)
            return

        if not isinstance(item, self.video_types):
            return

        duration = getattr(item, "duration", 0) or 0
        progress = (view_offset / duration) if duration else 0.0
        if progress < self.watched_threshold:
            return

        title = label(item) if isinstance(item, Movie) else f"{label(item)} ({item.title})"
        log.info("Watched by %s: %s progress=%.0f%%", username or "?", title, progress * 100)
        self.on_watched(item, username)
