# plex-auto-myshows

[English](README.md) · Русский

Лёгкий docker сервис, который слушает Plex по websocket и автоматически отмечает просмотренные эпизоды сериалов и фильмы в [myshows.me](https://myshows.me/).

## Как это работает

1. Подключается к Plex с твоим токеном и подписывается на alert-уведомления.
2. Когда воспроизведение остановлено или поставлено на паузу на ≥ `WATCHED_THRESHOLD_PERCENT` (по умолчанию 90%), серия или фильм считается просмотренным.
3. По внешним id (tvdb/imdb) сериал из Plex маппится на сериал в MyShows через `shows.GetByExternalId`; маппинг кэшируется в SQLite.
4. Эпизод отмечается в MyShows через `manage.CheckEpisode` (v2 JSON-RPC API).
5. Фильм ищется по названию через `movies.GetCatalog`, проверяется по IMDb id и отмечается через `manage.SetMovieStatus`. `MARK_MOVIES=false` оставляет только сериалы.

Параллельно при старте и раз в сутки делается catch-up по `Plex.history()` — серии, досмотренные пока контейнер лежал, отметятся при ближайшем запуске. Применяется тот же порог, что и в реалтайме, поэтому частично проигранные серии из истории пропускаются. Для всех, кроме владельца сервера, состояние просмотра читается с их собственным токеном, который берётся на plex.tv.

Серии, которые отметить не удалось (MyShows недоступен или эпизода там ещё нет), повторяются при каждом catch-up в течение 30 дней.

**Существующие отметки не трогаются.** Сервис только ставит «просмотрено», снимать не умеет.

## Конфигурация

Скопируй `.env.example` в `.env` и заполни:

```
PLEX_URL=http://<ip-плекса>:32400
PLEX_TOKEN=<Plex-токен>
PLEX_USERNAME=                # пусто = реагируем на все события

MYSHOWS_LOGIN=<логин на myshows.me>
MYSHOWS_PASSWORD=<пароль>

DRY_RUN=false                 # true = только логи о том, что было бы отмечено
MARK_MOVIES=true              # false = только сериалы
```

Plex-токен — см. [официальную инструкцию](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/).

Опциональные переменные (с дефолтами):

```
WATCHED_THRESHOLD_PERCENT=90
CATCHUP_ON_START=true
CATCHUP_INTERVAL_HOURS=24
CATCHUP_LOOKBACK_HOURS=24
```

## Запуск

Контейнер работает от uid 1000, поэтому на Linux `./data` должна принадлежать ему.

```sh
mkdir -p data && sudo chown 1000:1000 data
docker compose up --build -d
docker compose logs -f
```

`./data` — volume для SQLite (маппинг сериалов, список отмеченных эпизодов, last-run для catch-up) и OAuth refresh-токена. Переживает пересоздание контейнера.

Маппинг сериалов хранится постоянно. Если сериал сопоставился неверно, исправь соответствие в Plex или удали `data/plex-auto-myshows.db`.

## Тесты

```sh
docker build -t plex-auto-myshows:test .
docker run --rm -v "$PWD":/src:ro -w /src --entrypoint python plex-auto-myshows:test -B -m unittest discover -s tests -v
```
