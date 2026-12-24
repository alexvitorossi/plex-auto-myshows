import logging
import time
from typing import Callable

import websocket
from plexapi.alert import AlertListener
from plexapi.server import PlexServer


log = logging.getLogger(__name__)

PING_INTERVAL = 30
PING_TIMEOUT = 10
UNHEALTHY_AFTER_SECONDS = 300


class KeepaliveAlertListener(AlertListener):
    def run(self) -> None:
        url = self._server.url(self.key, includeToken=True).replace("http", "ws", 1)
        self._ws = websocket.WebSocketApp(url, on_message=self._onMessage, on_error=self._onError)
        self._ws.run_forever(ping_interval=PING_INTERVAL, ping_timeout=PING_TIMEOUT)


class PlexListener:
    def __init__(
        self,
        baseurl: str,
        token: str,
        handler: Callable[[dict], None],
        on_server: Callable[[PlexServer], None] | None = None,
    ):
        self.baseurl = baseurl
        self.token = token
        self.handler = handler
        self.on_server = on_server
        self._listener_thread = None
        self._last_alive = time.monotonic()

    def is_alive(self) -> bool:
        return bool(self._listener_thread and self._listener_thread.is_alive())

    def is_healthy(self) -> bool:
        return time.monotonic() - self._last_alive < UNHEALTHY_AFTER_SECONDS

    def run_forever(self) -> None:
        while True:
            try:
                log.info("Connecting to Plex at %s", self.baseurl)
                server = PlexServer(self.baseurl, self.token)
                log.info("Connected to Plex: %s (%s)", server.friendlyName, server.version)
                if self.on_server:
                    self.on_server(server)
                self._listener_thread = KeepaliveAlertListener(server, self.handler)
                self._listener_thread.start()
                while self._listener_thread.is_alive():
                    time.sleep(5)
                    if self._listener_thread.is_alive():
                        self._last_alive = time.monotonic()
                log.warning("Plex alert listener stopped, reconnecting in 10s")
            except Exception:
                log.exception("Plex listener crashed, retrying in 10s")
            time.sleep(10)
