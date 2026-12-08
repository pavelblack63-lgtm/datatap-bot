# Аудит исходного состояния `datatap-bot`

> Документ фиксирует **фактическое** состояние репозитория до начала изменений.
> Все выводы ниже проверены на реальном коде и на реальном поведении зависимостей.
> База сравнения: коммит `a915a75` (ветка `main`).

---

## 1. Что это за проект

Telegram-бот-кликер (tap-to-earn) с тематикой дата-центра, аналог Hamster Kombat.
Стек: Python 3.11+, aiogram 3.x, SQLAlchemy 2.x async, PostgreSQL, Redis, Docker, Nginx.

Объём кодовой базы: 20 файлов Python в `src/`, 4 теста-заглушки, 8 инфраструктурных файлов.

### Реальная структура

```
src/
├── config.py                 (47 строк)   — pydantic-settings
├── main.py                   (89 строк)   — точка входа, polling/webhook
├── database/
│   ├── models.py             — User, Upgrade, ComboCode
│   ├── repository.py         — функции доступа
│   ├── session.py            — engine, async_session_factory, init_db
│   └── simple_cache.py       — SimpleCache (не используется)
├── handlers/                 — start, tap, profile, upgrades
├── keyboards/inline.py       — 3 клавиатуры
├── middlewares/              — throttling, user_middleware
├── services/                 — energy, tap, upgrade, passive_income
└── utils/                    — logger, security
```

---

## 2. Критические ошибки — бот нерабочий

### 2.1. `AttributeError` на каждом апдейте (блокер №1)

`src/middlewares/throttling.py:24`

```python
async def __call__(self, handler, event: Update, data):
    if not event.from_user:        # ← event это Update
        return await handler(event, data)
```

У объекта `aiogram.types.Update` **нет** атрибута `from_user`.

Проверено:
* `hasattr(Update, 'from_user')` → `False` (aiogram 3.34.0);
* `Update(update_id=1).from_user` → `AttributeError: 'Update' object has no attribute 'from_user'`;
* исходник тега `v3.4.1`, `aiogram/types/update.py` — определены только поля апдейтов, `event_type` и `event`; свойства `from_user` нет.

Middleware зарегистрирован как `dp.update.middleware(...)` (`src/main.py:40`), то есть выполняется **до** любого хендлера для **каждого** апдейта. Исключение пробрасывается дальше — ни одно сообщение и ни один callback не обрабатываются.

**Вывод: в текущем виде бот не обрабатывает ни одного входящего апдейта.**

### 2.2. Корутина вместо значения энергии

`src/handlers/profile.py:18`

```python
energy = calculate_current_energy(user)   # async def, await отсутствует
```

`calculate_current_energy` объявлена как `async def` (`src/services/energy_service.py:9`). Без `await` в `energy` оказывается объект корутины, и в сообщении профиля выводится `<coroutine object calculate_current_energy at 0x...>` вместо числа.

### 2.3. `Decimal + float` → `TypeError` при покупке Backup PSU

`src/services/upgrade_service.py:60`

```python
user.passive_income += cfg["passive"]   # cfg["passive"] = 0.1 (float)
```

Колонка `passive_income` — `Numeric` → SQLAlchemy возвращает `Decimal`.
Проверено: `Decimal('0.1') + 0.1` → `TypeError: unsupported operand type(s) for +: 'decimal.Decimal' and 'float'`.

**Покупка Backup PSU падает с исключением.**

### 2.4. Пассивный доход никогда не начисляется

`src/services/passive_income.py:28-31`

```python
income = float(passive)                       # float
await session.execute(update(User).values(balance=balance + income))  # balance: Decimal
```

`Decimal + float` → тот же `TypeError`. При наличии **хотя бы одного** пользователя с `passive_income > 0` воркер падает каждый цикл. Блок `except` (`строки 36-38`) ловит ошибку, ждёт 5 секунд и повторяет — получается бесконечный цикл ошибок, начислений нет.

Дополнительно, даже после исправления типов, схема read-modify-write (`SELECT` баланса → сложение в Python → `UPDATE`) **теряет начисления** при конкурентном тапе (lost update).

### 2.5. Утечка BOT_TOKEN в публичный репозиторий

`.env.example:2`

```
BOT_TOKEN=8737063762:AAHi9p_… (ПОЛНЫЙ ТОКЕН БЫЛ ЗДЕСЬ — отозван 08.12.2026)
ADMIN_IDS=446706923,446706923
```

Это действующий формат токена, опубликованный открыто, вместе с реальными
`ADMIN_IDS`. Токен отозван через BotFather 08.12.2026; полная запись
остаётся только в истории Git (переписывать историю не потребовалось).

Проверено: сам файл `.env` в историю Git **не попадал** (`git log --all -- .env` пуст), но `.env.example` присутствует во всех коммитах.

**Требуется немедленный отзыв токена через @BotFather.** В новую кодовую базу токен не переносится.

### 2.6. Webhook-режим не инициализирует БД

`src/main.py:52-77`: при заданном `WEBHOOK_URL` бот поднимает `SimpleRequestHandler` и уходит в `while True: sleep(3600)`, **не вызывая** `dp.start_polling()`.

Проверено по исходникам aiogram:
* `Dispatcher.start_polling` содержит эмиссию `startup` → подтверждено;
* `SimpleRequestHandler` упоминаний `startup` не содержит → подтверждено.

Следствие: `on_startup` не выполняется → `init_db()` не вызывается → таблицы не созданы, воркер пассивного дохода не запущен. Webhook-режим нерабочий целиком.

---

## 3. Серьёзные ошибки

### 3.1. Разбор Markdown ломается на именах пользователей

`src/main.py:35` задаёт `ParseMode.MARKDOWN` по умолчанию для всего бота.

`src/handlers/start.py:29` подставляет `message.from_user.first_name` в текст **без экранирования**:

```python
f"👋 Добро пожаловать в DataTap, {message.from_user.first_name}!\n\n"
```

Имя вида `_Ivan_`, `*Test*`, `` `x` `` или `[link]` вызывает `TelegramBadRequest: Can't parse entities`, и `/start` падает у части пользователей. То же касается `tap.py` и `upgrades.py` (явный `parse_mode="Markdown"` в `edit_text`).

### 3.2. Нет системы миграций

`alembic` объявлен в `requirements.txt`, но каталога `alembic/` и `alembic.ini` нет. Инициализация — `Base.metadata.create_all` (`src/database/session.py:29-35`).

Любое изменение схемы неуправляемо: `create_all` не меняет существующие таблицы и колонки.

### 3.3. Порты БД и Redis открыты наружу

`docker-compose.yml:16,27` и `docker-compose.prod.yml`:

```yaml
ports:
  - "5432:5432"   # PostgreSQL
  - "6379:6379"   # Redis
```

Проброшены на хост. В prod-конфигурации это прямой доступ к данным извне.

### 3.4. Фоновые задачи и соединения не закрываются

* `src/main.py:25` — `asyncio.create_task(passive_income_worker(...))`, результат не сохраняется в переменную. Такая задача может быть собрана сборщиком мусора и молча остановлена.
* `on_shutdown` (`строки 29-31`) закрывает только `bot.session`: воркер не останавливается штатно, Redis-клиент не закрывается, engine не dispose-ится.

### 3.5. Тесты отсутствуют

`tests/test_tap_service.py` — 4 функции с телом `pass`. Ни одна не проверяет ничего. Инфраструктуры тестовой БД нет.

### 3.6. `deploy.sh` генерирует чужой и невалидный код

`deploy.sh` — 541 строка, внутри `cat > ... << 'EOF'` записывает **полную альтернативную реализацию** всего бота, не совпадающую с `src/`:

| В `src/` | В `deploy.sh` |
|---|---|
| `async_session_factory` | `async_session_maker` |
| функции `repository.py` | классы `UserRepository`, `UpgradeService` |
| таблица `upgrade` | таблицы `upgrade` + `user_upgrade` |
| `UPGRADES_CONFIG` в коде | сидирование в БД |

При этом сгенерированный код содержит синтаксические ошибки:

* строка 254: `self._d[k] = str(int(self._d.get(k,"0"))+1; return int(self._d[k])` — невалидный Python (точка с запятой внутри выражения, незакрытая скобка);
* строка 390: вложенные кавычки внутри f-string — невалидно для Python < 3.12;
* строка 482: `from .models import UserUpgrade` — модуля `src.services.models` не существует.

**`deploy.sh` в текущем виде выполнить невозможно.**

### 3.7. Три конфликтующих деплой-скрипта

`deploy.sh`, `install.sh`, `setup.sh` делают разные и частично противоречивые вещи, используют устаревший `docker-compose` (v1, EOL) вместо `docker compose`, ставят Docker из репозиториев Debian, а `deploy.sh` пишет файлы в `/root/datatap-bot`.

### 3.8. Сломанный `.gitignore`

```
```
__pycache__/
*.pyc
...
```
```

Файл содержит литеральные markdown-фенсы (```), а список игнорируемых путей не включает `.env`, `logs/`, `ssl/`, `.venv/`, `node_modules/`, `*.log`. Риск повторного коммита секретов сохраняется.

---

## 4. Мёртвый код и расхождения

| # | Что | Факт |
|---|---|---|
| 1 | `REFERRAL_BONUS_PERCENT` | объявлен в `config.py:31`, **нигде не используется** |
| 2 | `generate_tap_hash` / `verify_tap_hash` | экспортируются из `utils/__init__.py`, **не вызываются** ни в одном хендлере. HMAC-защита тапов декоративная |
| 3 | `ComboCode` | таблица создана (`models.py:86`), логики нет вообще |
| 4 | `SimpleCache` | `simple_cache.py` не импортируется ниоткуда; `main.py` берёт настоящий Redis |
| 5 | `structlog` | в `requirements.txt`, но логирование построено на stdlib `logging` |
| 6 | `aioredis>=2.0.1` | проект заброшен с 2022, конфликтует с `redis[hiredis]` в том же файле |
| 7 | `requirements.txt` vs `pyproject.toml` | два источника правды: structlog/aioredis/python-dotenv против bcrypt/aiosqlite, разные версии. Docker ставит из `requirements.txt`, `pyproject.toml` не участвует |
| 8 | `Dockerfile:10` | `COPY pyproject.toml poetry.lock* ./` — `poetry.lock` не существует; `gcc`/`libpq-dev` не нужны (asyncpg имеет готовые wheels) |
| 9 | `config.py:12-14` | `DB_USER`, `DB_PASS`, `DB_NAME` не используются — берётся `DATABASE_URL` |
| 10 | `config.py:35` | `LOG_FILE="/app/logs/bot.log"` захардкожен → локальный запуск без Docker падает с `PermissionError` на создании `/app/logs` |
| 11 | `session.py:17` | `get_session()` не используется нигде |
| 12 | `handlers/__init__.py` | дублирует импорты, уже выполненные в `main.py` |
| 13 | `passive_income.py:2,6` | двойной `import logging` |

---

## 5. Расхождения README с реальностью

README декларирует:

```
/profile — профиль игрока
/upgrades — магазин улучшений
/referrals — реферальная программа
💻 Тап — клик для заработка
```

Фактически:

* единственная команда — `/start` (`CommandStart` в `start.py:11`); `/profile`, `/upgrades`, `/referrals` **не существуют**;
* кнопка называется `💻 ТАП!`, а не `💻 Тап`;
* **реферальная ссылка не показывается нигде** — ни в `/start`, ни в профиле. Реферальная механика формально реализована (`create_user` ищет пригласившего по коду), но недостижима для пользователя;
* `/referrals` (список приглашённых, статистика) не реализован вовсе.

---

## 6. Прочие замечания по корректности

1. **Смешение часовых поясов.** `datetime.utcnow()` (naive UTC) используется в `tap_service.py`, `energy_service.py`, а `created_at`/`last_energy_update` по умолчанию — `func.now()` (локальное время сервера БД). Расчёт восстановления энергии (`elapsed_sec`) может считаться от несравнимых отметок. `datetime.utcnow()` к тому же объявлен устаревшим в Python 3.12+.
2. **Остаток времени восстановления теряется.** `restore_energy` при обновлении ставит `last_energy_update = now`, отбрасывая неиспользованную долю секунд — при частых тапах энергия восстанавливается медленнее расчётного.
3. **Нет глобального обработчика ошибок.** Исключение в хендлере не отвечает пользователю; callback-запрос остаётся без `answer()` — кнопка «зависает».
4. **Rate limit молча проглатывает апдейты.** `throttling.py:41` при превышении возвращает `None` без какой-либо обратной связи.
5. **`user_middleware`** выполняет SELECT (+ возможный UPDATE) на каждый апдейт — на каждый тап приходится два round-trip в БД.
6. **Нет healthcheck-маршрута.** `nginx.conf` проксирует `/` на бота, у которого нет HTTP-роутов → 404.
7. **Нет глобальной валидации `referral_code`.** Любая строка из `/start <args>` передаётся в поиск; несуществующий код молча игнорируется (корректно, но без обратной связи).
8. **Реферальный бонус** начисляется только пригласившему, приглашённый ничего не получает; `REFERRAL_BONUS_PERCENT` не применяется вовсе.

---

## 7. Сводная таблица

| Уровень | Кол-во | Ключевые |
|---|---|---|
| Блокеры (бот не работает) | 6 | `Update.from_user`, корутина в профиле, `Decimal+float` ×2, утечка токена, webhook без `startup` |
| Серьёзные | 8 | Markdown на именах, нет миграций, открытые порты БД, утечка фоновых задач, пустые тесты, сломанный `deploy.sh` |
| Мёртвый код / расхождения | 13 | неиспользуемый процент реферала, декоративный HMAC, `ComboCode` без логики |
| Корректность и UX | 8 | часовые пояса, нет обработчика ошибок, README не соответствует коду |

---

## 8. Вывод

Исходная база содержит **сохраняемую бизнес-логику**: модель пользователя, три улучшения с формулами стоимости, механику энергии с восстановлением по времени, реферальные коды, структуру обработчиков и сервисов.

Однако проект в текущем виде **не запускается в работоспособное состояние**: первый же апдейт вызывает `AttributeError`, а два ключевых финансовых сценария (покупка Backup PSU и начисление пассивного дохода) падают на несовместимости `Decimal` и `float`.

Дальнейшая работа должна начаться с этапа «Аудит и исправление базы», после чего выстраивается новый слой поверх исправленного ядра. Детали целевой архитектуры и порядок работ — в `docs/PLAN.md`.
