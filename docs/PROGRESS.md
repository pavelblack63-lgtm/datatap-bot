# Прогресс DataTap 2.0

Обновляется после каждого этапа. Экономические константы меняются только
записью причины в раздел «Изменения экономических параметров».

---

## Этап 1 — Аудит и исправление базы ✅

### Реализовано
- `docs/CURRENT_STATE_AUDIT.md` — аудит исходного кода: 6 блокеров,
  8 серьёзных проблем, 13 мёртвых/расхождений, 8 проблем корректности.
- `docs/PLAN.md` — план по этапам, зафиксированные экономические параметры.
- Перестройка репозитория в целевую структуру ТЗ §4: `backend/`, `frontend/`,
  `admin/`, `docs/`, `scripts/`. Старые `src/` и `tests/` удалены
  (история Git их сохраняет).
- Настроено ядро backend: `core/config.py` (Pydantic Settings),
  `core/exceptions.py`, `core/logging.py` (с редактированием секретов),
  `core/security.py` (HMAC-валидация Telegram initData, токены,
  реферальные коды, idempotency-ключи).
- 17 таблиц моделей SQLAlchemy 2 (async): users, user_sessions,
  economy_transactions, upgrade_catalog, user_upgrades,
  referral_relationships, referral_rewards, tasks, user_tasks,
  daily_rewards, combo_codes, user_combo_claims, tap_batches,
  anti_cheat_events, user_restrictions, admin_audit_logs, system_settings.
- Alembic: `alembic.ini`, async-окружение, начальная миграция
  `initial_schema` — применяется к чистой БД.
- Тестовая инфраструктура: реальный PostgreSQL (не SQLite — иначе не
  проверяются CHECK, `FOR UPDATE` и уникальные индексы), фикстуры схемы,
  очистка между тестами, `pytest.ini` с единым event loop.
- Скрипты: `scripts/migrate.sh`, `test.sh`, `backup.sh`, `restore.sh`,
  `healthcheck.sh`, `generate_secrets.py`.
- Обновлены `README.md`, `requirements.txt`, `requirements-dev.txt`,
  `pyproject.toml` под целевой стек.

### Исправлено
- Удалён скомпрометированный `BOT_TOKEN` из `.env.example`
  (токен из старого репозитория нужно отозвать через @BotFather).
- `.gitignore` переписан: игнорирует `.env`, `ssl/`, `.venv/`,
  `node_modules/`, `dist/`.
- Удалены сломанные `deploy.sh`, `install.sh`, `setup.sh`, `ssl-setup.sh`
  (ссылались на несуществующий `src.main`). Деплой-файлы — Этап 7.
- Собственные ошибки при написании кода: walrus в `__table_args__`,
  `server_default` от функции, импорт `IntegrityError` из `sqlalchemy.exc`.

### Тесты
- `tests/test_schema_constraints.py` — 12 тестов инвариантов схемы:
  отрицательный баланс, уникальность, CHECK ledger, самореферал,
  идемпотентный ключ.

---

## Этап 2 — Economy Engine ✅

### Реализовано
- **`services/economy_service.py`** — единственный путь изменения баланса:
  `SELECT ... FOR UPDATE`, запись ledger в одной транзакции,
  `idempotency_key` (повтор возвращает исходный результат),
  проверка отрицательного баланса до записи, `reverse()` для корректировок
  (исходная запись не редактируется), `verify_consistency()` — сверка
  баланса с суммой ledger.
- **Tap Engine** (`tap_service.py`) — пакетная обработка: сервер сам
  определяет допустимые нажатия (энергия, размер пакета, частота +
  burst), награда = `tap_power × accepted`, идемпотентность по `batch_id`,
  запись rejected-пакетов для анти-чита.
- **Energy Engine** (`energy_service.py`) — восстановление по серверному
  времени, остаток неполного периода не теряется, на максимуме метка
  обновляется (простой не «дозаполняет» новый максимум после покупки),
  отрицательный интервал игнорируется.
- **Passive Income** (`passive_income_service.py`) — начисление по
  фактическому времени (`rate × elapsed / 60`, округление вниз),
  сдвиг метки ровно на потреблённые секунды (дробный остаток сохраняется),
  офлайн-кап, блокировка строки игрока координирует воркеры,
  ошибка одного игрока не прерывает пакет.
- **Upgrade Engine** (`upgrade_service.py`) — покупка с блокировкой
  игрока, атомарное списание + эффект + уровень, идемпотентность по
  уровню, каталог отделён от логики (новое оборудование = запись в
  `upgrade_catalog`). Доначисление пассивного дохода по **старой** ставке
  перед покупкой PSU.
- **Referral Engine** (`referral_service.py`) — связь один раз
  (уникальный индекс), FIXED-бонус один раз за приглашённого, PERCENT —
  один раз с первой подходящей операции (`UNIQUE(referred, kind)`),
  статистика.
- **Daily Rewards** (`daily_service.py`) — одна награда в день (UTC),
  серия с потолком `DAILY_REWARD_MAX_STREAK`, сброс серии после паузы
  `DAILY_REWARD_STREAK_RESET_HOURS`, идемпотентность в пределах дня.
- **Tasks** (`task_service.py`) — условие считается сервером по БД
  (7 типов условий), прогресс монотонный, `resets_daily` со сбросом
  счётчиков и ключа периода, окна валидности, лимиты получений.
- **Combo Codes** (`combo_service.py`) — окно действия, фиксированная
  награда или `base × multiplier` (округление вниз), общий лимит через
  `FOR UPDATE` + агрегатный `UPDATE`, одна активация на игрока.
- **User Service** (`user_service.py`) — регистрация со стартовым
  балансом через ledger (`system:signup`), идемпотентность по `tg_id`,
  учёт уникальных дней входа (`login_days`).

### Изменения схемы
- Добавлена колонка `users.login_days` (+ CHECK `>= 0`) — условие
  заданий `LOGIN_DAYS`; миграция `initial_schema` перегенерирована.

### Исправлено по ходу
- Баг `reverse()`: проверялся `original.reverses_id`, который никогда не
  заполняется — добавлен частичный уникальный индекс
  `uq_economy_transactions_reverses` и проверка существующей обратной
  записи.
- Баг заданий: при сбросе `claims_count` ключ идемпотентности совпадал
  с вчерашним — в ключ добавлена дата периода для `resets_daily`.
- `settle_energy`: при достижении максимума метка обновляется иначе
  после покупки Cooling Fan простой «дозаполнял» бы новый максимум.

### Тесты
Всего **205** (`scripts/test.sh`):

| Файл | Кол-во | Покрытие |
|---|---|---|
| `test_schema_constraints` | 12 | инварианты схемы БД |
| `test_economy_service` | 21 | идемпотентность, атомарность, гонки, сверка ledger |
| `test_energy_service` | 16 | формула, остатки, максимум, рестарт |
| `test_tap_service` | 25 | серверный расчёт, лимиты, повтор пакета, гонки |
| `test_upgrade_service` | 21 | покупки, эффекты, максимум, двойной клик |
| `test_passive_income_service` | 27 | формула, кап, остаток, гонки с тапом |
| `test_referral_service` | 16 | FIXED/PERCENT, уникальность, гонки |
| `test_daily_service` | 17 | серия, потолок, уникальность дня, гонки |
| `test_task_service` | 17 | 7 условий, выдача, сбросы, гонки |
| `test_combo_service` | 18 | окна, лимиты, идемпотентность, гонки |
| `test_user_service` | 12 | регистрация, стартовый баланс, дни входа |

Ключевые сценарии ТЗ §20: двойное начисление невозможно, конкурентные
операции не теряют и не задваивают деньги, баланс не уходит в минус,
ledger всегда сходится с балансом.

### Известные проблемы
- `git push` не выполнен: в среде нет аутентификации GitHub
  (нужен `gh auth login` или токен владельца).
- Docker в среде разработки неработоспособен (нет iptables/монтирования) —
  тесты идут на локальном PostgreSQL 18.

### Изменения экономических параметров
| Параметр | Значение | Причина |
|---|---|---|
| `DAILY_REWARD_BASE` | 10 DATS | новый параметр: база ежедневной награды |
| `DAILY_REWARD_MAX_STREAK` | 7 | новый параметр: потолок роста серии |
| `DAILY_REWARD_STREAK_RESET_HOURS` | 48 | новый параметр: окно сброса серии |
| `COMBO_BASE_REWARD` | 25 DATS | новый параметр: база для множителя комбо |
| `TAP_BURST` | 60 | новый параметр: разовый запас нажатий в пакете |

## Этап 3 — Anti-Cheat ✅

### Реализовано
- **`core/ratelimit.py`** — скользящее окно с атомарным `try_hit`
  (проверка+регистрация в одной операции — иначе конкурентные запросы
  проходят сверх лимита): `MemoryStore` (один инстанс/тесты) и
  `RedisStore` (Lua-скрипт, суммарный лимит по инстансам), точный
  `Retry-After`, отклонённые запросы не продлевают окно.
- **`services/anti_cheat_service.py`**:
  - `record_event()` — событие в `anti_cheat_events` + вес по серьёзности
    (`SEVERITY_SCORE`: INFO 0, LOW 5, MEDIUM 15, HIGH 30, CRITICAL 60);
  - `users.suspicion_score` с **временным затуханием**
    (`ANTICHEAT_DECAY_PER_HOUR`, применяется при новом событии и в
    `decay_scores()` воркером); чистый игрок возвращается в NORMAL;
  - уровни по порогам: WATCH 20 / SUSPICIOUS 50 / RESTRICTED 80 /
    BANNED 120; на RESTRICTED/BANNED ставится `is_restricted`;
  - ручные ограничения `UserRestriction` (TAP_LIMIT / READ_ONLY /
    FULL_BAN) с причиной, сроком, снятием; истёкшее ограничение и
    устаревший флаг `is_restricted` снимаются автоматически;
  - `ensure_can_play()` — блокировка игры с записью события;
  - `reset_score()` — ручной сброс после разбора (MANUAL_REVIEW);
  - `audit_ledger()` — сверка баланса с ledger, рассинхрон = CRITICAL.
- **Интеграция в Tap Engine**: проверка ограничений перед обработкой
  пакета; события `TAP_RATE_EXCEEDED`, `BATCH_TOO_LARGE`,
  `SEQUENCE_OUT_OF_ORDER`, `DUPLICATE_BATCH` (INFO, без штрафа),
  `RESTRICTED_USER_ACTION`.

### Тесты (итого 254)
- `test_anti_cheat_service.py` — 34: пороги уровней, затухание,
  ограничения (срок, снятие, устаревший флаг), аудит ledger,
  конкурентные события без потери баллов, интеграция с Tap Engine.
- `test_ratelimit.py` — 15: скользящее окно, точность Retry-After,
  атомарность (50 конкурентных при лимите 10 → ровно 10), изоляция ключей.

### Следующий шаг
**Этап 4 — Backend API и Telegram Auth**: FastAPI-приложение, REST
`/api/v1`, HMAC-валидация initData, refresh/revoke сессий, Pydantic-схемы,
обработка ошибок, логирование, тесты авторизации.

---

## Этап 4 — Backend API и Telegram Auth ✅

### Реализовано
- **HTTP-слой** `app/api/`: Pydantic-схемы (`schemas.py`), зависимости
  (`deps.py`), маппинг ошибок (`errors.py`), ASGI-middleware
  (`middleware.py`), пакет маршрутов (`routers/`).
- **`app/main.py`** — фабрика `create_app()` (тесты получают свежий
  экземпляр с лимитерами), роутеры под `API_V1_PREFIX=/api/v1`,
  `/health`, CORS по `BACKEND_CORS_ORIGINS`, lifespan с закрытием
  Redis-клиента и пула PostgreSQL.
- **`services/auth_service.py`** — сессии Mini App:
  - вход по `initData`: HMAC Web App Data + ограничение возраста
    (`TELEGRAM_AUTH_MAX_AGE_SECONDS`), регистрация идемпотентна;
  - access-токен 15 мин: подпись по `SECRET_KEY`, на сервере не хранится;
  - refresh: в БД только HMAC от `jti`, **ротация при каждом обмене**
    (старый хеш → `previous_token_hash`), повтор старого токена
    трактуется как кража: сессия отзывается, пишется событие
    `AUTH_FAILURE` (коммит до проброса ошибки — иначе откат стёр бы журнал);
  - `user_sessions`: `revoked_at`, `expires_at`, `last_used_at`;
  - вход засчитывается в `login_days` один раз в сутки (UTC);
  - реферальный `start_param` привязывается в savepoint: конфликт связей
    не ломает вход и не отменяет регистрацию.
- **Маршруты `/api/v1`**:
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
- `GET /game/state` **досчитывает** энергию и пассивный доход под
  блокировкой строки: клиент видит актуальный баланс, не дожидаясь
  воркера (интерфейс «pending» показывает остаток до целой единицы).
- `POST /game/tap` принимает только намерение; при `AntiCheatBlocked`
  роутер делает `commit` перед пробросом — событие ограничения
  сохраняется, хотя транзакция запроса откатывается.
- **Единый конверт ошибок** `{"error": {code, message, details}}`:
  `AppError` → статус из иерархии, `Retry-After` из `details.retry_after`,
  422 с перечнем полей, 404/405/500 в том же формате; внутренние
  детали (SQL, трассировка) клиенту не уходят.
- **Middleware** (сырой ASGI, не `BaseHTTPMiddleware`):
  - лимит тела `MAX_REQUEST_BODY_BYTES` → 413 (по `Content-Length`
    и по факту чтения для chunked-запросов);
  - скользящее окно rate limit на IP → 429 + `Retry-After` +
    `X-RateLimit-Remaining`, **fail-open** при недоступности хранилища;
  - access log (метод, путь, статус, длительность) — `uvicorn.access`
    отключён, журнал ведёт приложение;
  - CORS добавляется внешним слоем, чтобы ответы 413/429 тоже
    получали заголовки.
- **Лимиты**: общий `RATE_LIMIT_API_PER_MINUTE` (маршрут тапа и
  `/health` исключены — у тапа свой счётчик на игрока),
  `RATE_LIMIT_AUTH_PER_MINUTE` на вход по IP,
  `RATE_LIMIT_TAPS_PER_MINUTE` на игрока (ключ `taps:{user_id}`).

### Исправлено
- `core/security.py`: битый base64 в подписи токена ронял запрос
  с `binascii.Error` (500) вместо `401` — теперь `Unauthorized`;
  добавлены `raise ... from err`.
- `get_auth_service` был async-зависимостью, но вызывался напрямую
  из роутера и возвращал корутину — сделан синхронным.
- `docs/PROGRESS.md`: заголовок Этапа 3 приведён к уровню `##`.

### Тесты (итого 295)
- `tests/api/` — **41 тест**:
  - `test_auth.py` — 14: валидный вход, идемпотентность регистрации
    и стартового баланса (ровно одна запись `system:signup` в ledger),
    подделанная подпись → 400 + событие в журнале, просроченные initData,
    чужой токен бота, отсутствуют/битый access, ротация refresh и
    обнаружение повтора (сессия отзывается, токены перестают работать),
    выход из сессии, реферальный `start_param` (включая конфликт связей),
    OpenAPI, хранение refresh только хешем;
  - `test_game_api.py` — 12: снимок состояния, награда и расход энергии,
    идемпотентность `batch_id`, отказ без энергии/пустой пакет,
    требование авторизации, лимит тапов → 429, health, конверт 404;
  - `test_economy_api.py` — 11: каталог и покупки (в т.ч.
    `insufficient_balance`), задание (условие → 400, награда → 200,
    повтор → 409), ежедневка (повтор в тот же день → `replayed`),
    комбо (одна активация, истёкший код → 409), рефералы (бонус один
    раз, неизвестный код → 404), баланс ≥ 0 и сходимость с ledger;
  - `test_middleware.py` — 8: 413 сверх лимита и приём в пределах,
    429 с заголовками, исключение `/health` и тапа из общего лимита,
    fail-open при сломанном хранилище, CORS, детали 422.
- Smoke-прогон `uvicorn app.main:app`: `/health` → 200
  (`alembic_revision=4231eabc0d38`), `/openapi.json` и `/docs` → 200,
  неавторизованный запрос → конверт 401, access log пишется.
- `ruff check` по файлам Этапа 4 — чисто.

### Известные проблемы
- Общий rate limit считает по `X-Forwarded-For`, если тот есть: при
  прямом доступе мимо nginx клиент может подставить свой заголовок.
  В проде nginx должен его перезаписывать.
- Единый rate limit и access log не пишут событий `RATE_LIMIT_HIT`
  в античит: журнал вёлся бы на каждый 429 (нагрузка на БД).

### Следующий шаг
**Этап 5 — Telegram-бот и воркеры**: aiogram 3 (меню Mini App,
`/start` с реферальным кодом, уведомления), воркеры пассивного дохода и
затухания score, штатная остановка. Затем Этап 6 — frontend и admin.

---

## Этап 5 — Telegram-бот и фоновые воркеры ✅

**Код**: `app/bot/` (notifier, handlers, bot), `app/workers/runner.py`,
интеграция в `app/main.py` (lifespan), `ReferralService.try_link`.

### Реализовано
- **Бот (aiogram 3)** запускается в том же процессе, что и API:
  - **polling** — режим по умолчанию; фоновая задача, ошибки обновления
    логируются и не роняют процесс; остановка по shutdown.
  - **webhook** — при заданном `BOT_WEBHOOK_URL`: `set_webhook` при старте,
    приём в маршруте `BOT_WEBHOOK_PATH` (`dp.feed_update`). Маршрут
    защищён заголовком `X-Telegram-Bot-Api-Secret-Token`: секрет из
    `BOT_WEBHOOK_SECRET` либо генерируется при старте (сверка —
    `hmac.compare_digest`; неверный секрет → 403, бот не запущен → 503).
  - Команды: `/start [код]` (регистрация + привязка реферала через общий
    `ReferralService.try_link` — конфликты связей не роняют вход),
    `/profile` (баланс, статистика, свой код), `/help`, подсказка на
    неизвестный текст; кнопка «Играть» (`MINI_APP_URL`) — если URL задан.
- **`Notifier`** — asyncio-очередь уведомлений: API и воркеры кладут
  сообщения, отправляет запущенный бот; история `deque(200)`, счётчики
  `sent`/`dropped`; заполненная очередь не блокирует вызывающего.
- **Уведомления**: награды за ежедневку/комбо — в роутерах при первой
  выдаче (`replayed=False`); ограничения — воркером `notice` с водяным
  знаком в `system_settings` (`bot.notice.last_restriction_id`): рестарт
  не дублирует и не теряет уведомления.
- **Воркеры (`WorkerRunner`, `WORKER_ENABLED=true`)**, каждый цикл
  независим (ошибка итерации логируется, воркер продолжает):
  | Воркер | Интервал | Действие |
  |---|---|---|
  | passive | `PASSIVE_INCOME_INTERVAL_SEC` | пассивный доход (`accrue_batch`) |
  | decay | `ANTICHEAT_DECAY_INTERVAL_SEC` | затухание счёта античита |
  | cleanup | `CLEANUP_INTERVAL_SEC` | просроченные сессии/ограничения, устаревшие флаги |
  | notice | `CLEANUP_INTERVAL_SEC` | уведомления о новых ограничениях |
- **Рефералы**: единая точка `ReferralService.try_link` (savepoint +
  перехват конфликтов `UNIQUE`) используется и auth, и ботом.

### Исправлено (попутно)
- `anti_cheat_service.record_event(now=...)`: событие не получало
  `created_at=moment` (серверный `now` по умолчанию) — учёт `now` был
  неполным; исправлено для обоих веток.
- `accrue_batch`: мёртвый аргумент `session` (функция работает через
  собственные `session_scope`) — убран, вызовы обновлены.
- `ruff` по всему `app/` и `tests/` доведён до чистоты (B904, F401,
  F841, I001, UP017 и пр. — включая код Этапов 2–3).

### Тесты (итого 325)
- `tests/test_bot.py` — **15**: регистрация/идемпотентность `/start`,
  реферал (бонус, неизвестный код, самоприглашение), профиль, кнопка
  Mini App, сборка диспетчера, e2e через `feed_update` (fake-сессия:
  обновление → БД → `SendMessage`), webhook-маршрут (секрет 403/200,
  обновление в БД), lifespan (воркеры стартуют/останавливаются).
- `tests/test_notifier.py` — 5: очередь до старта, доставка, ошибка
  отправки (dropped, не исключение), переполнение, идемпотентный stop.
- `tests/test_workers.py` — 11: пассивный доход (целочисленно, ledger),
  пропуск без ставки, затухание score→уровень, очистка сессий и
  ограничений (водяной знак не трогает действующие), уведомления
  (каждое ограничение один раз, переживают рестарт), `WorkerRunner`
  start/stop, устойчивость цикла к ошибке итерации.
- `ruff check app tests` — чисто; smoke uvicorn с воркерами:
  `/health` → 200, `SIGTERM` → graceful shutdown (воркеры остановлены,
  пул закрыт, порт освобождён).

### Следующий шаг
**Этап 7 — production**: docker-compose (dev/prod), nginx + HTTPS,
backup/restore/migrate/healthcheck, .env.example.

---

## Этап 6 — Frontend (Mini App) и админ-панель ✅

### Реализовано — backend (Admin API)

- **Доступ** (`app/api/deps.py`): два пути — `Authorization: Bearer`
  (Telegram initData, `tg_id ∈ ADMIN_IDS`) и `X-Admin-Token`
  (браузерная панель; требует и `ADMIN_TOKEN`, и непустой `ADMIN_IDS`,
  иначе 403 «вход по токену невозможен» — аудит должен знать админа).
- **10 маршрутов** `/api/v1/admin/*`: me, dashboard, players (+деталь),
  adjust, restrict, restrictions/{id}/lift, reset-score, events, audit —
  `app/api/routers/admin.py`, контракт в `docs/openapi.json` (26 путей).
- **Сервис** (`app/services/admin_service.py`): дашборд-агрегаты
  (DAU/WAU по `greatest(last_login_at, last_tap_at)`, обороты за сутки,
  подозрения), список игроков с поиском, корректировки только через
  `EconomyService`, журналы событий/аудита с пагинацией.
- **Схемы** `Admin*` в `app/api/schemas.py` (camelCase-алиасы).

### Реализовано — frontend (`frontend/`, Telegram Mini App)

- Стек: React 19 + TS strict + Vite 7 + TanStack Query 5 + Zustand 5 +
  Vitest 3, SDK `@twa-dev/sdk` инкапсулирован в `src/lib/telegram.ts`
  (вне Telegram приложение не падает — экран входа с инструкцией).
- **5 экранов**: GAME (кластер нажатий, энергия, ежедневка, комбо-код),
  UPGRADES, TASKS, FRIENDS (реферальная ссылка/код), PROFILE (сессии,
  статистика, выход).
- **Тап-батчер** `src/lib/tapBuffer.ts`: накопление тапов, отправка
  пакетами (`tap_burst`), `batchId=crypto.randomUUID()`; успешный пакет
  закрывается НОВЫМ id, при сетевой ошибке id и тапы сохраняются для
  идемпотентного повтора, отказ сервера обнуляет пакет. Баланс — только
  из ответа сервера.
- **Сессия**: вход по initData → пара токенов в localStorage; при 401 —
  однократный refresh (single-flight) и повтор запроса, иначе событие
  unauthorized → экран повторного входа. Dev-fallback `?initData=`.
- Состояния: скелетоны, ошибки с повтором, оффлайн-баннер, тосты,
  баннеры ограничений; тема Telegram пробрасывается в CSS-переменные.

### Реализовано — admin (`admin/`)

- Вход по `X-Admin-Token` (токен в localStorage), 4 раздела:
  **Дашборд** (метрики экономики/активности, авто-обновление 30 с),
  **Игроки** (поиск, пагинация, карточка), **События** (фильтр по
  важности/игроку), **Аудит** (кто/что/кому/почему).
- **Действия в карточке игрока**: корректировка (сумма со знаком),
  ограничение (TAP_LIMIT / READ_ONLY / FULL_BAN, срок), снятие
  ограничения, сброс счёта античита. Причина ≥5 символов проверяется до
  отправки; баланс в ответе — серверный.
- **Ключ идемпотентности** в корректировках: генерируется на попытку и
  переиспользуется при ретрае (до успеха или правки полей).

### Исправлено / устранено (Этап 6)

- **Дыра в защите экономики**: `adjust_balance` генерировал свежий
  `idempotency_key` на каждый вызов — повтор запроса (таймаут/ретрай)
  создавал ВТОРУЮ корректировку. Теперь клиент передаёт
  `idempotencyKey`; повтор возвращает исходную операцию
  (`replayed: true`, баланс, ledger и аудит — без дублей), а тот же
  ключ с другой суммой → 409 `conflict` с деталями. Без ключа —
  прежнее поведение (совместимость).
- Ранее в Этапе 6 (backend): `reset_score` не обнулял счёт;
  `record_event` очищал `is_restricted` при действующем ручном бане;
  `lift_restriction` не делал `flush()` при `autoflush=False` (флаг
  игрока не снимался).

### Тесты (итого 349 backend + 16 frontend + 17 admin)

- `backend`: **349 passed**, `ruff check app tests` чисто. Новые в
  `tests/api/test_admin_api.py` (24): идемпотентный повтор (баланс
  изменён ровно один раз, ledger/аудит без дублей, тот же `audit_id`),
  конфликт ключа с другой суммой, работа без ключа.
- `frontend`: **16 passed** (`npm test`, `tsc -b`, `npm run build`):
  формат DATS, тап-батчер (новый batchId / повтор после сбоя / отказ /
  конкурентный flush), API (конверт ошибок, 401→refresh→повтор,
  сеть→статус 0), экран входа, навигация из 5 вкладок.
- `admin`: **17 passed** (`npm test`, `tsc -b`, `npm run build`):
  валидация причины/суммы, заголовок `X-Admin-Token`, сценарий входа
  (верный/неверный токен), 4 раздела, блокировка короткой причины,
  тело корректировки с `idempotencyKey`, **ретрай после обрыва уходит
  с тем же ключом**.
- **Smoke вживую** (uvicorn + PostgreSQL, `ADMIN_TOKEN`/`ADMIN_IDS`):
  18 проверок — вход токеном/отказ без токена, дашборд, списки;
  короткая причина → 422; идемпотентный повтор → `replayed`,
  баланс без изменений; ключ с другой суммой → 409; списание сверх
  баланса → отказ; restrict → `is_restricted=true` → lift → `false`;
  reset-score → 0; аудит со всеми причинами и без дублей;
  `balance_total` дашборда сходится с балансом игрока.

### Известные проблемы

- Токен бота в `.env.example` скомпрометирован — отзыв через BotFather
  (для владельца), в проде — новый `BOT_TOKEN`.
- ~~Push на GitHub~~ — выполнен 08.12.2026 (см. Этап 7): коммиты
  Этапов 1–6 ушли в `origin/main` вместе с Этапом 7.

### Следующий шаг
**Этап 7 — production**: docker-compose (dev/prod), nginx + HTTPS,
backup/restore/migrate/healthcheck, .env.example.

---

## Этап 7 — Production ✅

### Реализовано

- **Docker** (старые файлы под `src/`/poetry удалены):
  - `backend/requirements.txt` (+`requirements-dev.txt`) — пины рабочего
    окружения; `Dockerfile` — python:3.14-slim, непривилегированный
    пользователь, `HEALTHCHECK` по `/health` (проверяет БД), точка входа
    `uvicorn app.main:app`.
  - `frontend/Dockerfile`, `admin/Dockerfile` — multi-stage: `deps`
    (`npm ci`) → `dev` (Vite, host 0.0.0.0) → `build` (`npm run build`,
    `VITE_BASE` для admin = `/admin/`) → `prod` (статика за nginx);
    dev-стадия ставит зависимости при первом старте (named volume
    перекрывает `node_modules`).
  - `.dockerignore` — секреты, тесты, `node_modules`, docs/scripts не
    попадают в контекст.
- **Compose**:
  - `docker-compose.yml` (dev): postgres:18 + redis (host-порты только в
    dev) + backend (`--reload`, монтирование `app/`) + Vite-серверы
    frontend (:5173)/admin (:5174) с прокси `/api` → `backend:8000`.
  - `docker-compose.prod.yml`: postgres/redis **без host-портов** (внутренняя
    сеть), одноразовый `migrate` (`alembic upgrade head`) — backend стартует
    после `service_completed_successfully`, backend без публикации портов
    (только nginx), nginx 80/443 с монтированием `./ssl`.
- **nginx**: edge-конфиг `nginx.conf` — `/` → Mini App, `/admin/` → панель
  (префикс срезается), `/api/` → backend, `/webhook/telegram` → backend,
  `/health`, HTTP → 301 HTTPS, ACME webroot, security-заголовки, gzip,
  лимит тела; статические конфиги `frontend/nginx.conf` и
  `admin/nginx.conf` — SPA-fallback, immutable-кэш ассетов, `no-cache`
  для index.html.
- **TLS**: `scripts/tls_selfsigned.sh <домен>` — самоподписанный
  сертификат в `./ssl` для первого запуска; боевой — certbot (webroot
  `./certbot`, инструкция в README).
- **Нагрузочный тест**: `scripts/loadtest.py` — вход N пользователей по
  валидному `initData` (HMAC как у Telegram), конкурентные пакеты тапов
  и чтение состояния, отчёт p50/p95/p99/RPS/статусов.
- **Обзор безопасности**: `docs/SECURITY_REVIEW.md` — модель угроз из 12
  пунктов (подделка initData, накрутка, ретраи/двойное списание, админ-
  доступ, brute force, DoS телом, утечка секретов, перехват трафика,
  webhook, сессии, XSS) с привязкой к коду + остаточные риски.
- **README**: раздел «Production (Docker)» (состав, запуск, TLS,
  эксплуатация), структура дополнена compose/Dockerfile/nginx.

### Исправлено (Этап 7)

- `scripts/backup.sh`/`restore.sh`: `get_var` для отсутствующих в `.env`
  переменных (`BACKUP_DIR`, `BACKUP_KEEP_DAYS`) возвращал код 1 — под
  `set -e` скрипт падал молча без вывода. Теперь опциональные переменные
  дают пустую строку; `healthcheck.sh` упрочнён аналогично.
- `frontend/nginx.conf`: `expires` + `add_header Cache-Control` давали
  **два** заголовка `Cache-Control` — заменено на один
  `public, max-age=2592000, immutable`.
- `frontend/Dockerfile`: сломанный перенос `COPY . . \` с комментариями
  внутри продолжения.

### Проверки (гейты Этапа 7)

- **Конфигурация**: `docker compose config` (dev и prod) — без ошибок;
  YAML валиден; `bash -n` по всем `scripts/*.sh`; `nginx -t` для
  edge-конфига и обоих статических конфигов — успешно.
- **TLS**: `tls_selfsigned.sh localhost` — сертификат с SAN
  (DNS:localhost, IP:127.0.0.1), права `600` на ключ.
- **Скрипты вживую** против локальной БД: `backup.sh` → дамп 80K,
  `restore.sh` → 18 таблиц, `migrate.sh` → head `4231eabc0d38`,
  `healthcheck.sh` — PostgreSQL/Alembic OK (HTTP-проверка — по `HEALTH_URL`).
- **Edge-роутинг вживую** (nginx поверх реального backend + статика
  dist): **14 проверок ALL PASS** — 301 на HTTPS, index/SPA-fallback
  (frontend и `/admin/`), `no-cache` индекса и один immutable-заголовок
  ассета, `/health` → backend, API без токена → 401, admin API с токеном
  → 200, webhook проксируется (JSON-ошибки backend), X-Frame-Options/
  nosniff/Referrer-Policy.
- **Нагрузка** (`loadtest.py`, 20 пользователей, 15 с):
  | Конкурентность | Запросов | RPS | p50 | p95 | 5xx |
  |---|---|---|---|---|---|
  | 10 | 605 | 75 | 128 мс | 215 мс | 0 |
  | 40 | 978 (15 с) | 63–65 | 564–590 мс | 878–938 мс | 0 |
  Все ответы 200, отказов сервера нет. Потолок ~65–75 rps и рост
  латентности пропорционально конкурентности объясняются квотой
  окружения в **1 CPU** (`cpu.max=100000/100000`) при ~23% загрузки
  процесса и простое соединений БД (`ClientRead`) — не кодом: базовая
  последовательная латентность тапа 25 мс, состояния 12 мс.
- **Инварианты этапа не нарушены**: `pytest` 349 passed, `ruff` чист,
  `tsc -b`/сборки/тесты клиентов (16 + 17) чистые.

### Известные проблемы

- **Docker-сборка в этой среде недоступна**: демон есть, но `docker
  build`/`pull` падают с `operation not permitted` (mount/unshare
  запрещены песочницей) — валидация только синтаксическая
  (`compose config`, `nginx -t`, ручной обзор Dockerfile). Первая
  сборка — на машине с рабочим Docker.
- Токен бота в истории `.env.example` скомпрометирован — отзыв через
  BotFather (для владельца).

### Следующий шаг
**Push выполнен** (08.12.2026): 8 коммитов (Этапы 1–7) в `origin/main`.
Осталось владельцу: первый запуск на целевой машине с рабочим Docker
(`docker compose -f docker-compose.prod.yml up -d --build`), отзыв
скомпрометированного `BOT_TOKEN` и запуск боевого TLS через certbot.
