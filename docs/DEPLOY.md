# Деплой DataTap 2.0 на сервер (production)

Пошаговый чеклист с точными командами. Все действия — на целевой машине
(этот документ и репозиторий — единственное, что нужно, кроме домена
и учётных данных Telegram).

## 0. Требования

- VPS с Docker Engine + Compose v2 (рекомендация: 2 vCPU / 2 ГБ RAM /
  20 ГБ SSD — PostgreSQL и backend в одном хосте).
- Домен: `A`-запись → IP сервера (для HTTPS и webhook Telegram).
- Порт 80 открыт (HTTP-01 certbot и редирект на HTTPS).

```bash
# Проверка на сервере
docker --version && docker compose version   # нужен compose v2
```

## 1. Клонирование и настройки

```bash
git clone https://github.com/pavelblack63-lgtm/datatap-bot.git
cd datatap-bot

cp .env.example .env
python3 scripts/generate_secrets.py          # вставить строки в .env
```

Обязательно заполнить в `.env`:

| Переменная | Значение |
|---|---|
| `ENVIRONMENT` | `production` (включает строгие проверки, напр. `ADMIN_TOKEN` ≥32) |
| `SECRET_KEY`, `REFRESH_TOKEN_SALT` | из `generate_secrets.py` (разные!) |
| `POSTGRES_PASSWORD` | сильный случайный пароль |
| `ADMIN_IDS` | ваш `tg_id` через запятую (узнать: `@userinfobot`) |
| `ADMIN_TOKEN` | ≥32 символов, `openssl rand -base64 32` |
| `BOT_TOKEN` | новый токен от `@BotFather` (шаг 4) |
| `MINI_APP_URL` | ссылка Mini App из `@BotFather` (шаг 4) |
| `BACKEND_CORS_ORIGINS` | `https://<домен>` |
| `ENABLE_BOT` | `true` |
| `BOT_WEBHOOK_URL` | `https://<домен>/webhook/telegram` (режим webhook, рекомендуется) |

Проверка конфигурации до запуска:

```bash
docker compose -f docker-compose.prod.yml config    # не должно быть ошибок
```

## 2. TLS-сертификаты

**Первый запуск / тест** — самоподписанный сертификат:

```bash
scripts/tls_selfsigned.sh <домен>
```

**Боевой сертификат** (Let's Encrypt, webroot — каталог уже смонтирован
в nginx):

```bash
mkdir -p certbot
sudo certbot certonly --webroot -w ./certbot -d <домен>
sudo cp /etc/letsencrypt/live/<домен>/fullchain.pem ssl/
sudo cp /etc/letsencrypt/live/<домен>/privkey.pem   ssl/
```

Автопродление (после выпуска боевого сертификата раскомментируйте HSTS
в `nginx.conf` — строка `Strict-Transport-Security`):

```cron
# crontab -e
0 4 1 * * certbot renew --webroot -w /path/to/datatap-bot/certbot \
  --deploy-hook "cp /etc/letsencrypt/live/<домен>/fullchain.pem /path/to/datatap-bot/ssl/ && cp /etc/letsencrypt/live/<домен>/privkey.pem /path/to/datatap-bot/ssl/ && docker compose -f /path/to/datatap-bot/docker-compose.prod.yml exec nginx nginx -s reload"
```

## 3. Запуск

```bash
docker compose -f docker-compose.prod.yml up -d --build
```

Порядок подъёма гарантируется compose: `postgres` (health) → `migrate`
(`alembic upgrade head`, одноразово) → `backend` (health `/health`) →
`frontend`/`admin` → `nginx`.

Проверки:

```bash
docker compose -f docker-compose.prod.yml ps            # все healthy
HEALTH_URL=http://127.0.0.1/health scripts/healthcheck.sh
curl -s https://<домен>/health                          # {"status":"ok"...}
curl -sI https://<домен>/                               # 200, Mini App
curl -sI https://<домен>/admin/                         # 200, панель
curl -sI http://<домен>/                                # 301 → https
```

Вход в админку: `https://<домен>/admin/` + `ADMIN_TOKEN` из `.env`.

## 4. Telegram: бот и Mini App

1. `@BotFather` → `/newbot` → получить `BOT_TOKEN` → в `.env` →
   `docker compose -f docker-compose.prod.yml up -d backend`.
2. `@BotFather` → `/newapp` (создать приложение, привязать домен
   `<домен>`) → получить ссылку → `MINI_APP_URL` в `.env` → перезапуск.
3. Если `BOT_WEBHOOK_URL` задан — webhook ставится автоматически при
   старте (секрет заголовка генерируется или задаётся
   `BOT_WEBHOOK_SECRET`); иначе бот работает в режиме polling.
4. `@BotFather` → `/mybots` → Bot Settings → Menu Button → указать
   Mini App (кнопка «Играть»).
5. Проверка: отправить боту `/start` — должен ответить профиль со
   счётом; открыть Mini App — экран игры.

## 5. Бэкапы

```cron
# crontab -e (ежедневно в 03:00, ретеншн BACKUP_KEEP_DAYS из .env)
0 3 * * * cd /path/to/datatap-bot && ./scripts/backup.sh >> logs/backup.log 2>&1
```

- Дампы лежат в `backups/` (pg_dump custom-формат).
- **Выносите дампы на другой хост** (rsync/S3) — бэкап на том же VPS
  не спасает при его потере.
- Восстановление: `scripts/restore.sh backups/<файл>.dump` (БД
  перезаписывается!).

## 6. Обновления

```bash
cd /path/to/datatap-bot
git pull
docker compose -f docker-compose.prod.yml up -d --build
# миграции применятся автоматически сервисом migrate ДО старта backend
HEALTH_URL=http://127.0.0.1/health scripts/healthcheck.sh
```

Откат схемы БД не предусмотрен — перед обновлениями делайте бэкап
(п. 5).

## 7. Мониторинг и эксплуатация

- `scripts/healthcheck.sh` — PostgreSQL, версия Alembic, HTTP backend;
  запускать по cron (например, каждые 15 минут) или из внешнего
  мониторинга по `https://<домен>/health`.
- Логи: `docker compose -f docker-compose.prod.yml logs -f backend`;
  для агрегации — `LOG_JSON=true` в `.env`.
- Остановка: `docker compose -f docker-compose.prod.yml down`
  (данные в volume `postgres_data` сохраняются).

## 8. Чеклист безопасности перед открытием игрокам

- [ ] `SECRET_KEY`/`REFRESH_TOKEN_SALT` — свежие, из `generate_secrets.py`.
- [ ] `POSTGRES_PASSWORD` и `ADMIN_TOKEN` — сильные, уникальные.
- [ ] `ADMIN_IDS` заполнен (без него вход в админку невозможен).
- [ ] Старый скомпрометированный `BOT_TOKEN` отозван (BotFather),
      в `.env` — только новый.
- [ ] Боевой TLS выпущен, HSTS раскомментирован в `nginx.conf`.
- [ ] `.env` не попадает в Git (`.gitignore`) и не читается из образа
      (`.dockerignore`).
- [ ] Бэкапы по cron и проверенное восстановление (`scripts/restore.sh`).
- [ ] `docker compose -f docker-compose.prod.yml ps` — все сервисы
      healthy, `scripts/healthcheck.sh` — без `[FAIL]`.
