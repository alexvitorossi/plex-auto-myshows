import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from plexapi.exceptions import NotFound
from plexapi.video import Episode

from plex_auto_myshows import catchup as catchup_module
from plex_auto_myshows.alerts.playing import PlayingHandler
from plex_auto_myshows.cache import Cache
from plex_auto_myshows.catchup import META_LAST_RUN, CatchUp
from plex_auto_myshows.marker import Marker
from plex_auto_myshows.matcher import Matcher
from plex_auto_myshows.myshows import MyShowsClient, MyShowsError


def episode(rating_key=1, view_count=0, view_offset=0):
    item = mock.MagicMock(spec=Episode)
    item.ratingKey = rating_key
    item.grandparentTitle, item.title = "Show", "Title"
    item.seasonNumber, item.index = 1, 1
    item.duration, item.viewCount, item.viewOffset = 1000, view_count, view_offset
    return item


class FakeServer:
    def __init__(self, items=(), history=(), users=None):
        self.items = {i.ratingKey: i for i in items}
        self.entries = [SimpleNamespace(type="episode", accountID=a, ratingKey=k) for k, a in history]
        self.users = users or {}

    def history(self, **kwargs):
        assert "maxresults" not in kwargs, "history must not be truncated"
        return self.entries

    def systemAccounts(self):
        return [SimpleNamespace(id=1, name="boss"), SimpleNamespace(id=2, name="kid")]

    machineIdentifier = "srv"

    def myPlexAccount(self):
        def user(name):
            if name not in self.users:
                raise NotFound(name)
            token = name if self.users[name] else None
            return SimpleNamespace(get_token=lambda machine_id: token)

        return SimpleNamespace(user=user)

    def fetchItem(self, rating_key):
        if rating_key not in self.items:
            raise NotFound(str(rating_key))
        return self.items[rating_key]

    def sessions(self):
        player = SimpleNamespace(machineIdentifier="m")
        return [SimpleNamespace(players=[player], usernames=["kid"])]


class Base(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache = Cache(directory.name)
        self.addCleanup(self.cache.conn.close)


class MarkerTest(Base):
    def marker(self, episode_id=10, check_error=None):
        matcher = mock.Mock()
        matcher.resolve_episode_id.return_value = episode_id
        client = mock.Mock()
        client.check_episode.side_effect = check_error
        return Marker(matcher, client, self.cache), matcher, client

    def test_unmatched_episode_stays_pending_until_found(self):
        marker, matcher, _ = self.marker(episode_id=None)
        self.assertFalse(marker.mark(episode()))
        self.assertTrue(self.cache.is_pending("1"))
        matcher.resolve_episode_id.return_value = 10
        self.assertTrue(marker.mark(episode()))
        self.assertFalse(self.cache.is_pending("1"))
        self.assertTrue(self.cache.is_watched("1"))

    def test_api_failure_stays_pending(self):
        marker, _, _ = self.marker(check_error=RuntimeError("down"))
        with self.assertLogs(level="ERROR"):
            self.assertFalse(marker.mark(episode()))
        self.assertTrue(self.cache.is_pending("1"))

    def test_already_marked_is_not_sent_again(self):
        marker, _, client = self.marker()
        marker.mark(episode())
        marker.mark(episode())
        client.check_episode.assert_called_once_with(10)

    def test_dry_run_marks_nothing(self):
        marker, _, client = self.marker()
        marker.dry_run = True
        marker.submit(episode())
        marker._executor.shutdown(wait=True)
        client.check_episode.assert_not_called()
        self.assertFalse(self.cache.is_pending("1"))

    def test_old_pending_entries_expire(self):
        self.cache.add_pending("1", None)
        self.cache.add_pending("2", None)
        self.cache.conn.execute("UPDATE pending SET added_at = datetime('now', '-31 days') WHERE plex_rating_key = '1'")
        self.assertEqual(self.cache.expire_pending(30), ["1"])
        self.assertTrue(self.cache.is_pending("2"))


class CatchUpTest(Base):
    def run_catchup(self, server, username="kid", result=True, **kwargs):
        marked = []

        def on_watched(item, user):
            marked.append((item.ratingKey, user))
            return result

        def connect(url, token):
            return server.users.get(token) or server

        with mock.patch.object(catchup_module, "PlexServer", side_effect=connect):
            CatchUp("url", "token", self.cache, on_watched, 24, username_filter=username, **kwargs).run()
        return marked

    def test_uses_the_viewers_watch_state_not_the_owners(self):
        kid = FakeServer([episode(1, view_count=1), episode(2)])
        owner = FakeServer([episode(1), episode(2, view_count=1)], history=[(1, 2), (2, 2)], users={"kid": kid})
        self.assertEqual(self.run_catchup(owner), [(1, "kid")])

    def test_user_without_token_is_never_read_as_someone_else(self):
        owner = FakeServer([episode(1, view_count=1)], history=[(1, 2)], users={"kid": None})
        with self.assertLogs(level="WARNING"):
            self.assertEqual(self.run_catchup(owner), [])
        self.assertIsNone(self.cache.get_meta(META_LAST_RUN))

    def test_owner_needs_no_user_switch(self):
        server = FakeServer([episode(1, view_offset=950)], history=[(1, 1)])
        self.assertEqual(self.run_catchup(server, username="Boss"), [(1, "boss")])

    def test_sampled_episode_is_skipped(self):
        server = FakeServer([episode(1, view_offset=100)], history=[(1, 1)])
        self.assertEqual(self.run_catchup(server, username=None), [])

    def test_cursor_is_the_start_of_the_run(self):
        server = FakeServer([episode(1, view_count=1)], history=[(1, 1)])
        before = time.time()
        server.history = lambda **kw: time.sleep(0.2) or server.entries
        self.run_catchup(server, username=None)
        self.assertLess(float(self.cache.get_meta(META_LAST_RUN)) - before, 0.15)

    def test_cursor_is_held_when_an_item_cannot_be_fetched(self):
        server = FakeServer(history=[(1, 1)])
        server.fetchItem = mock.Mock(side_effect=ConnectionError)
        with self.assertLogs(level="WARNING"):
            self.run_catchup(server, username=None)
        self.assertIsNone(self.cache.get_meta(META_LAST_RUN))

    def test_pending_episode_is_retried_without_history(self):
        self.cache.add_pending("1", "kid")
        server = FakeServer([episode(1)])
        self.assertEqual(self.run_catchup(server), [(1, "kid")])

    def test_scan_never_shorter_than_lookback(self):
        self.cache.set_meta(META_LAST_RUN, str(time.time()))
        catchup = CatchUp("url", "token", self.cache, mock.Mock(), 24)
        self.assertAlmostEqual(time.time() - catchup._mindate().timestamp(), 24 * 3600, delta=5)


class PlayingTest(Base):
    def play(self, item, *steps, username="kid"):
        marked = []
        handler = PlayingHandler(lambda i, u: marked.append(u), username_filter=username, server=FakeServer([item]))
        for state, offset in steps:
            handler.handle({"type": "playing", "PlaySessionStateNotification": [{
                "state": state, "ratingKey": "1", "clientIdentifier": "m",
                "sessionKey": "5", "viewOffset": offset}]})
        return marked

    def test_owners_view_count_does_not_mark_a_pause(self):
        self.assertEqual(self.play(episode(view_count=1), ("playing", 5), ("paused", 10)), [])

    def test_stop_without_offset_uses_last_position(self):
        self.assertEqual(self.play(episode(), ("playing", 950), ("stopped", 0)), ["kid"])

    def test_other_user_is_ignored(self):
        self.assertEqual(self.play(episode(), ("stopped", 990), username="boss"), [])


class LookupTest(Base):
    def client(self, responses):
        client = MyShowsClient("i", "s", "l", "p")

        def rpc(method, params=None):
            value = responses[method]
            if isinstance(value, Exception):
                raise value
            return value

        client._rpc = rpc
        return client

    def test_remake_with_same_title_is_rejected(self):
        client = self.client({"shows.Search": [{"id": 1, "title": "Show", "year": 1990}, {"id": 2, "title": "Show", "year": 2020}]})
        self.assertEqual(client.find_show_by_title("Show", year=2020), 2)
        self.assertIsNone(client.find_show_by_title("Show", year=2005))

    def test_unknown_external_id_is_cached_as_missing_show(self):
        client = MyShowsClient("i", "s", "l", "p")
        client._access_token, client._expires_at = "t", time.time() + 60

        def post(url, json, **kwargs):
            body = {"result": []} if json["method"] == "shows.Search" else {
                "error": {"code": 404, "message": "Internal error", "data": "show was not found"}}
            return SimpleNamespace(status_code=200, json=lambda: body)

        client.s.post = post
        item = episode()
        item.show.return_value = SimpleNamespace(
            guid="g", title="Show", year=2020, guids=[SimpleNamespace(id="imdb://tt1")])
        with self.assertLogs(level="WARNING"):
            self.assertIsNone(Matcher(client, self.cache).resolve_episode_id(item))
        self.assertEqual(self.cache.get_show_mapping("g")[0], 0)

    def test_api_error_is_not_cached_as_missing_show(self):
        client = self.client({"shows.Search": MyShowsError("boom")})
        item = episode()
        item.show.return_value = SimpleNamespace(guid="g", title="Show", guids=[], year=2020)
        with self.assertLogs(level="WARNING"):
            self.assertIsNone(Matcher(client, self.cache).resolve_episode_id(item))
        self.assertIsNone(self.cache.get_show_mapping("g"))


if __name__ == "__main__":
    unittest.main()
