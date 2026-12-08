# DataTap 2.0

Игровая платформа в жанре tap-to-earn: **Telegram Mini App + FastAPI Backend + aiogram-бот + Admin Panel**.

Документы:

| Документ | Содержание |
|---|---|
| [`docs/CURRENT_STATE_AUDIT.md`](docs/CURRENT_STATE_AUDIT.md) | Аудит исходного состояния репозитория |
| [`docs/PLAN.md`](docs/PLAN.md) | План по этапам и зафиксированные экономические параметры |
| [`docs/PROGRESS.md`](docs/PROGRESS.md) | Ход работы: реализовано, исправлено, тесты, проблемы |
| [`docs/SECURITY_REVIEW.md`](docs/SECURITY_REVIEW.md) | Обзор безопасности: модель угроз, меры, остаточные риски |
| [`docs/DEPLOY.md`](docs/DEPLOY.md) | Деплой на сервер: TLS, запуск, бот/Mini App, бэкапы, чеклист |
| [`docs/openapi.json`](docs/openapi.json) | Контракт REST API (26 путей) |

## Структура

```
datatap-bot/
├── backend/          # FastAPI, SQLAlchemy 2 async, Alembic, игровые движки
│   ├── app/
│   │   ├── core/         # настройки, безопасность, ошибки, логирование,
│   │   │                 # rate limit, HMAC initData и токены
│   │   ├── database/     # модели (17 таблиц), сессии
│   │   ├── services/     # Economy, Tap, Energy, Passive, Upgrade,
│   │   │                 # Referral, Daily, Task, Combo, User, Auth,
│   │   │                 # Anti-Cheat
│   │   ├── api/          # Pydantic-схемы, роутеры, ошибки, middleware
│   │   ├── bot/          # aiogram 3: обработчики, webhook/polling, notifier
│   │   ├── workers/      # воркеры: пассивный доход, античит, очистка
│   │   └── main.py       # фабрика приложения (uvicorn app.main:app)
│   ├── alembic/          # миграции
│   └── tests/            # 349 теста, включая финансовые сценарии, API,
│                         # админ-действия и бота
├── frontend/         # Telegram Mini App: React 19 + TS + Vite,
│   │                 # 5 экранов, тап-батчер с идемпотентными batchId,
│   │                 # вход по initData → пара токенов, авто-refresh
│   └── src/           # lib (api, tapBuffer, telegram, dats) / screens / stores
├── admin/            # Админ-панель: вход по X-Admin-Token,
│   │                 # Dashboard / Игроки / События / Аудит,
│   │                 # adjust / restrict / lift / reset-score с аудитом
│   └── src/           # lib (api, format, keys) / pages / queries
├── scripts/          # migrate, test, backup, restore, healthcheck, secrets, tls
├── docker-compose.yml      # dev-окружение (postgres, redis, backend, Vite)
├── docker-compose.prod.yml # prod: внутренняя сеть, migrate-шаг, nginx 80/443
├── Dockerfile              # backend: uvicorn + бот + воркеры
├── nginx.conf              # edge: / → Mini App, /admin/, /api/, webhook, TLS
└── docs/             # аудит, план, прогресс, openapi.json
```

## Принципы

1. **Баланс меняется только через Economy Engine** — атомарно, с записью в
   ledger `economy_transactions`, с `idempotency_key` и `SELECT ... FOR UPDATE`.
2. **Клиент присылает намерение, сервер считает результат.** Награда,
   допустимые нажатия и лимиты определяются на сервере.
3. **Деньги — только целые минимальные единицы DATS** (`DATS_SCALE = 100`),
   без `float`.
4. **Серверное время** — клиентское время никогда не источник истины.
5. **Секреты не в Git** — `.env` в `.gitignore`, в репозитории только
   `.env.example` без реальных значений.

## Быстрый старт (локальная разработка)

### 1. PostgreSQL

Нужна БД (например, локальный PostgreSQL 14+):

```bash
createuser datatap -P          # пароль например datatap_local_pw
createdb datatap_test -O datatap
createdb datatap_dev  -O datatap
```

### 2. Настройки и секреты

```bash
cp .env.example .env
python3 scripts/generate_secrets.py   # вставьте SECRET_KEY и REFRESH_TOKEN_SALT в .env
```

> Токен бота из старого `.env.example` скомпрометирован — его нельзя
> использовать. Отзовите его через @BotFather и выпишите новый в `.env`.

### 3. Зависимости и окружение

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

### 4. Миграции и тесты

```bash
scripts/migrate.sh      # alembic upgrade head
scripts/test.sh         # pytest (требуется запущенный PostgreSQL)
scripts/healthcheck.sh  # проверка БД / Alembic / Redis / HTTP
```

### 5. Запуск backend

```bash
cd backend
../.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
# health-check:  curl -s localhost:8000/health
# OpenAPI:       http://localhost:8000/docs
```

### 6. Запуск frontend (Telegram Mini App)

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173, прокси /api → 127.0.0.1:8000
npm test           # vitest
npm run build      # production-сборка в frontend/dist
```

Открывается внутри Telegram (нужен подписанный `initData`); для отладки
вне Telegram — параметр `?initData=...` в URL.

### 7. Запуск admin-панели

```bash
cd admin
npm install
npm run dev        # http://localhost:5174, прокси /api → 127.0.0.1:8000
npm test
npm run build
```

Вход — токен `ADMIN_TOKEN` из `.env` (сервер дополнительно требует
непустой `ADMIN_IDS`); в панели: дашборд, игроки (карточка с
корректировкой/ограничением/сбросом счёта), события античита, журнал
аудита. Каждое действие требует причины от 5 символов; финансовые
корректировки уходят с ключом идемпотентности — ретрай не приводит к
двойному списанию.

## REST API

Базовый префикс — `/api/v1` (см. `API_V1_PREFIX`), полная спецификация —
`/openapi.json` и интерактивная документация `/docs`.

| Группа | Маршруты |
|---|---|
| auth | `POST /auth/telegram`, `POST /auth/refresh`, `POST /auth/revoke`, `GET /auth/me` |
| game | `GET /game/state`, `POST /game/tap` |
| shop | `GET /upgrades`, `POST /upgrades/{code}/purchase` |
| tasks | `GET /tasks`, `POST /tasks/{code}/claim` |
| daily | `GET /daily`, `POST /daily/claim` |
| combo | `POST /combo/claim` |
| referral | `GET /referral`, `POST /referral/link` |
| system | `GET /health` |

Авторизация: `Authorization: Bearer <access>`; access выдаётся на 15 минут,
обновляется через `POST /auth/refresh` (ротация refresh-токена).

Любая ошибка — единый конверт:

```json
{"error": {"code": "insufficient_balance", "message": "Недостаточно средств"}}
```

Лимиты: размер тела запроса (`MAX_REQUEST_BODY_BYTES`), скользящее окно
запросов с IP (`RATE_LIMIT_API_PER_MINUTE`), попытки входа
(`RATE_LIMIT_AUTH_PER_MINUTE`) и нажатия на игрока
(`RATE_LIMIT_TAPS_PER_MINUTE`). Превышение — `429` с `Retry-After`.

## Telegram-бот и воркеры

Бот (aiogram 3) запускается вместе с backend при `ENABLE_BOT=true`:

* **polling** — режим по умолчанию;
* **webhook** — при заданном `BOT_WEBHOOK_URL`: при старте ставится
  `set_webhook`, обновления принимает маршрут `BOT_WEBHOOK_PATH`
  (`/webhook/telegram` по умолчанию) в том же процессе. Маршрут защищён
  заголовком `X-Telegram-Bot-Api-Secret-Token` (`BOT_WEBHOOK_SECRET`;
  пусто — секрет генерируется при старте и передаётся в `set_webhook`).

Команды: `/start [реферальный код]` (регистрация + привязка пригласившего),
`/profile` (баланс, статистика, свой реферальный код), `/help`.
Кнопка «Играть» с `MINI_APP_URL` показывается, если URL настроен.

Уведомления (`Notifier`): API и воркеры кладут сообщения в очередь,
отправляет их запущенный бот — награды за ежедневку/комбо-коды и
наложенные ограничения (водяной знак в `system_settings` не даёт
дублировать уведомления после рестарта).

Фоновые воркеры (`WORKER_ENABLED=true`, `WorkerRunner`):

| Воркер | Интервал | Что делает |
|---|---|---|
| passive | `PASSIVE_INCOME_INTERVAL_SEC` | пассивный доход игроков со ставкой |
| decay | `ANTICHEAT_DECAY_INTERVAL_SEC` | затухание счёта античита |
| cleanup | `CLEANUP_INTERVAL_SEC` | просроченные сессии/ограничения, устаревшие флаги |
| notice | `CLEANUP_INTERVAL_SEC` | уведомления о новых ограничениях |

Каждый цикл независим: ошибка одной итерации логируется и не останавливает
воркер; остановка приложения штатная (graceful stop).

## Production (Docker)

Состав окружений:

| Файл | Назначение |
|---|---|
| `docker-compose.yml` | dev: postgres:18 + redis + backend (`--reload`) + Vite-серверы frontend (:5173) и admin (:5174), БД и Redis видны с хоста |
| `docker-compose.prod.yml` | prod: postgres/redis только во внутренней сети, одноразовый сервис `migrate` (`alembic upgrade head`) до старта backend, статика клиентов, nginx (80/443) как единая точка входа |
| `Dockerfile` | backend (uvicorn + бот + воркеры), healthcheck `/health` |
| `frontend/Dockerfile`, `admin/Dockerfile` | multi-stage: deps → dev (Vite) / build (`npm run build`) → prod (статика за nginx) |
| `nginx.conf` | edge-слой: `/` → Mini App, `/admin/` → панель, `/api/` → backend, `/webhook/telegram` → backend, HTTP → HTTPS, security-заголовки |

Запуск production:

```bash
cp .env.example .env && python scripts/generate_secrets.py   # заполнить!
scripts/tls_selfsigned.sh app.example.com                     # или свои сертификаты в ./ssl
docker compose -f docker-compose.prod.yml up -d --build
scripts/healthcheck.sh                                        # проверка БД/схемы/HTTP
```

Подробный пошаговый чеклист (включая настройку бота/Mini App, бэкапы
по cron и обновления) — [`docs/DEPLOY.md`](docs/DEPLOY.md).

Боевой TLS: `certbot --webroot -w ./certbot -d <домен>`, положить
`fullchain.pem`/`privkey.pem` в `./ssl/` (каталог ACME смонтирован в nginx).

Эксплуатация:

```bash
scripts/backup.sh                 # pg_dump + ретеншн BACKUP_KEEP_DAYS
scripts/restore.sh <файл.dump>    # восстановление (перезапись БД!)
scripts/migrate.sh                # миграции контролируемым процессом
```

В dev — `docker compose up` (секреты в `.env`), клиенты доступны на
`:5173`/`:5174` с прокси `/api` в backend.

## Экономические константы

Параметры экономики заданы в `backend/app/core/config.py` и зафиксированы в
[`docs/PLAN.md`](docs/PLAN.md). Их изменение допускается только с записью
причины в `docs/PROGRESS.md`.

## Статус разработки

Этапы описаны в [`docs/PLAN.md`](docs/PLAN.md); текущий прогресс — в
[`docs/PROGRESS.md`](docs/PROGRESS.md).

**Этапы 1–7 завершены**: аудит, Economy Engine, античит, Backend API с
Telegram-auth, бот с воркерами, Admin API, Mini App, админ-панель и
production-окружение (Docker Compose dev/prod, nginx + TLS, скрипты
эксплуатации).
