# syntax=docker/dockerfile:1
# Образ backend: FastAPI + aiogram-бот + воркеры (один процесс).
FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY backend/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Структура /app: app/, alembic/, alembic.ini, tests/ (tests не копируются —
# см. .dockerignore): точка входа — uvicorn app.main:app.
COPY backend/ ./

RUN useradd --create-home --uid 10001 datatap \
    && mkdir -p /app/logs \
    && chown -R datatap:datatap /app
USER datatap

EXPOSE 8000

# /health проверяет БД: unhealthy = не принимать трафик.
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

# Воркеры стартуют в lifespan приложения; миграции — отдельным шагом
# (scripts/migrate.sh или сервис migrate в docker-compose.prod.yml).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
