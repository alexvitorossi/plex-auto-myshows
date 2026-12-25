# plex-auto-myshows

English · [Русский](README.ru.md)

A small docker service that watches Plex over websocket and automatically marks watched TV episodes and movies on [myshows.me](https://myshows.me/).

## How it works

1. Connects to Plex with your token and subscribes to alert notifications.
2. When playback is stopped or paused at ≥ `WATCHED_THRESHOLD_PERCENT` (default 90%), the episode or movie counts as watched.
3. The show is matched to MyShows by external id (tvdb/imdb) via `shows.GetByExternalId`; the mapping is cached in SQLite.
4. The episode is marked on MyShows via `manage.CheckEpisode` (v2 JSON-RPC API).
5. A movie is searched by title via `movies.GetCatalog`, confirmed by its IMDb id and marked via `manage.SetMovieStatus`. Set `MARK_MOVIES=false` to mark TV episodes only.

In parallel, a catch-up scan runs on startup and daily: episodes watched while the container was down get marked on the next run via `Plex.history()`. Partially played episodes are skipped. For users other than the server owner their watch state is read with their own token, obtained from plex.tv.

Episodes that could not be marked (MyShows unavailable or the episode not there yet) are retried on each catch-up run for 30 days.

**Existing marks are never touched.** The service only sets "watched"; it cannot unset.

## Configuration

Copy `.env.example` to `.env` and fill it in:

```
PLEX_URL=http://<plex-ip>:32400
PLEX_TOKEN=<plex token>
PLEX_USERNAME=                # empty = react to all sessions

MYSHOWS_LOGIN=<myshows.me login>
MYSHOWS_PASSWORD=<password>

DRY_RUN=false                 # true = only log what would be marked
MARK_MOVIES=true              # false = TV episodes only
```

Plex token — see [the official guide](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/).

Optional env (with defaults):

```
WATCHED_THRESHOLD_PERCENT=90
CATCHUP_ON_START=true
CATCHUP_INTERVAL_HOURS=24
CATCHUP_LOOKBACK_HOURS=24
```

## Run

The container runs as uid 1000, so on Linux `./data` must be owned by it.

```sh
mkdir -p data && sudo chown 1000:1000 data
docker compose up --build -d
docker compose logs -f
```

`./data` is a volume for the SQLite cache (show mappings, watched episodes, catch-up last-run timestamp) and the OAuth refresh token. It survives container rebuilds.

Show mappings are permanent. If a show was matched wrongly, fix its match in Plex, or delete `data/plex-auto-myshows.db`.

## Tests

```sh
docker build -t plex-auto-myshows:test .
docker run --rm -v "$PWD":/src:ro -w /src --entrypoint python plex-auto-myshows:test -B -m unittest discover -s tests -v
```
