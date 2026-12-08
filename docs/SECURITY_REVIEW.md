# Обзор безопасности DataTap 2.0

Дата обзора: 07.12.2026 (Этап 7). Охват: backend, Mini App, админ-панель,
инфраструктурные файлы. Для каждого угрозы — реализованная мера и её место
в коде.

## Модель угроз

| # | Угроза | Мера | Место |
|---|---|---|---|
| 1 | Подделка `initData` (вход «от имени» чужого пользователя) | HMAC-SHA256 с ключом `WebAppData` от `BOT_TOKEN`, сверка `auth_date` (`TELEGRAM_AUTH_MAX_AGE_SECONDS`), отказ при ненастроенном токене | `app/core/security.py` |
| 2 | Накрутка тапов (боты, эмуляторы, реплей пакетов) | Идемпотентный `batchId` (повтор не начисляет), сервер сам считает награду и расход энергии, `TAP_MAX_PER_SECOND`/`TAP_COOLDOWN_MS`, уровень подозрений с затуханием | `services/tap_service.py`, `services/anti_cheat_service.py` |
| 3 | Двойное списание/начисление при ретраях (клиент или сеть) | Ключ идемпотентности в ledger: повтор возвращает исходную операцию, конфликт ключа с другой суммой → 409; тап-батчер клиента переиспользует `batchId` при сетевой ошибке | `services/economy_service.py`, `services/admin_service.py`, `frontend/src/lib/tapBuffer.ts` |
| 4 | Изменение баланса мимо движка экономики | Баланс меняется только через `EconomyService` (ledger-запись обязателен, `balance >= 0` на уровне БД и в сервисе); админ-корректировки идут тем же путём | `services/economy_service.py`, модели `users`/`economy_transactions` |
| 5 | Злоупотребление админ-доступом | Два пути входа: Bearer с `tg_id ∈ ADMIN_IDS` и `X-Admin-Token` (в prod ≥32 символов); при пустом `ADMIN_IDS` вход по токену запрещён; каждое действие пишет `AdminAuditLog` с обязательной причиной (≥5 символов) | `app/api/deps.py`, `services/admin_service.py` |
| 6 | Перебор/brute force админ-токена и auth | Глобальный rate limit на весь `/api` (`RATE_LIMIT_API_PER_MINUTE`), отдельный лимит auth (`RATE_LIMIT_AUTH_PER_MINUTE`) и тапов | `app/core/ratelimit.py`, middleware в `app/main.py` |
| 7 | DoS через огромные тела запросов | `BodyLimitMiddleware` (`MAX_REQUEST_BODY_BYTES=65536`) + `client_max_body_size 1m` в nginx | `app/main.py`, `nginx.conf` |
| 8 | Утечка секретов в репозиторий | `.env`/`.env.*` в `.gitignore` (кроме `.env.example`), секреты не в коде, `.dockerignore` не пропускает `.env` и ключи, Dockerfile копирует только `backend/` | `.gitignore`, `.dockerignore` |
| 9 | Перехват трафика | TLS 1.2/1.3 на edge-nginx, HTTP → 301 HTTPS; security-заголовки (`X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`) | `nginx.conf` |
| 10 | Некорректный webhook от третьих лиц | Секрет `X-Telegram-Bot-Api-Secret-Token` (`BOT_WEBHOOK_SECRET` или случайный на старте), сверяется до обработки обновления | `app/main.py`, `tests/test_bot.py` |
| 11 | Манипуляция сессиями | Refresh-токены хэшируются с отдельной солью (`REFRESH_TOKEN_SALT` ≠ `SECRET_KEY`), жизненный цикл: access 15 мин / refresh 30 дней, повторный вход по `initData` идемпотентен | `app/core/security.py`, `services/auth_service.py` |
| 12 | XSS в клиентах | React экранирует по умолчанию; `dangerouslySetInnerHTML` не используется; `innerHTML` не встречается | `frontend/src`, `admin/src` |

## Результаты проверок (Этап 7)

- **Тесты**: 349 backend (включая финансовые, конкурентные и админ-сценарии),
  16 frontend, 17 admin; `ruff` чист; `tsc -b` и production-сборки чистые.
- **Живой smoke**: admin API (вход/отказы/действия/идемпотентность), edge-nginx
  (14 проверок: редирект HTTPS, SPA-fallback, проксирование API/webhook,
  security-заголовки, кэш).
- **Нагрузка** (`scripts/loadtest.py`, 20 пользователей, 40 конкурентных
  клиентов, 15 с): 978 запросов, все 200, **0 ошибок сервера**; в среде
  с квотой 1 CPU — ~65–75 rps, p50 128 мс (10 клиентов) / 564 мс (40).

## Остаточные риски (осознанно принятые)

1. **Скомпрометированный `BOT_TOKEN` в истории `.env.example`** — владелец
   обязан отозвать его через BotFather; до отзыва подпись initData
   теоретически воспроизводима.
2. **`ADMIN_TOKEN` в localStorage** админ-панели — уязвимость XSS-вектора
   в браузере оператора; компенсируется TLS и отсутствием рендера
   пользовательского HTML. Возможное улучшение — HttpOnly-cookie.
3. **Самоподписанный TLS при первом запуске** — браузер предупреждает;
   для боя — certbot (см. README).
4. **Нагрузочный потолок окружения** (1 CPU в песочнице) — на проде
   масштабирование вертикально; горизонтально — только с webhook-режимом
   бота (polling-режим не допускает несколько воркеров: конфликт `getUpdates`).
5. **Нет 2FA для входа по `ADMIN_TOKEN`** — приемлемо при длинном токене
   и rate limit; может быть дополнено позже.
