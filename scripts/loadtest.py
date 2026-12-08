#!/usr/bin/env python3
"""Нагрузочный тест DataTap: авторизация по initData + пакеты тапов.

Прогоняет реальный HTTP-контракт Mini App:
  1) N пользователей входят через /api/v1/auth/telegram (валидная подпись
     initData — HMAC как у Telegram);
  2) конкурентные воркеры шлют /api/v1/game/tap пакетами и читают
     /api/v1/game/state до истечения --duration;
  3) печатает p50/p95/p99, RPS и разбивку ответов (2xx/4xx/5xx).

Использование (backend должен быть запущен):
  ./.venv/bin/python scripts/loadtest.py --base-url http://127.0.0.1:8000 \
      --users 20 --concurrency 40 --duration 15 --taps 5

Для чистых замеров поднимайте сервер с повышенными лимитами, например:
  RATE_LIMIT_API_PER_MINUTE=100000 RATE_LIMIT_TAPS_PER_MINUTE=100000 \
  RATE_LIMIT_AUTH_PER_MINUTE=100000 MAX_ENERGY=1000000 START_ENERGY=1000000

Код возврата: 0 — нет ошибок сервера (5xx) и неожиданных отказов, 1 есть.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import statistics
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from urllib.parse import urlencode

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))


def build_init_data(tg_id: int, bot_token: str, auth_date: int | None = None) -> str:
    """Собирает валидный initData ровно так, как это делает Telegram."""
    user = {"id": tg_id, "username": f"load_{tg_id}", "first_name": "Load"}
    data: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "user": json.dumps(user, ensure_ascii=False, separators=(",", ":")),
    }
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(list(data.items()))


async def login(client: httpx.AsyncClient, tg_id: int, bot_token: str) -> dict:
    response = await client.post(
        "/api/v1/auth/telegram",
        json={"initData": build_init_data(tg_id, bot_token)},
        headers={"user-agent": "loadtest"},
    )
    response.raise_for_status()
    payload = response.json()
    return {
        "headers": {"Authorization": f"Bearer {payload['tokens']['access_token']}"},
        "user_id": payload["user"]["id"],
    }


async def worker(
    name: str,
    client: httpx.AsyncClient,
    session: dict,
    args: argparse.Namespace,
    stop_at: float,
    latencies: list[float],
    statuses: Counter,
    errors: list[str],
) -> None:
    """Воркер: пакет тапов → (периодически) чтение состояния, пока время есть."""
    while time.monotonic() < stop_at:
        batch_id = uuid.uuid4().hex
        started = time.perf_counter()
        try:
            response = await client.post(
                "/api/v1/game/tap",
                json={"batchId": batch_id, "taps": args.taps},
                headers=session["headers"],
            )
            latencies.append((time.perf_counter() - started) * 1000)
            statuses[response.status_code] += 1
            if response.status_code >= 500:
                errors.append(f"{name}: tap {response.status_code} {response.text[:120]}")
        except httpx.HTTPError as exc:
            errors.append(f"{name}: tap exception {exc!r}")

        if time.monotonic() < stop_at:
            started = time.perf_counter()
            try:
                response = await client.get(
                    "/api/v1/game/state", headers=session["headers"]
                )
                latencies.append((time.perf_counter() - started) * 1000)
                statuses[response.status_code] += 1
                if response.status_code >= 500:
                    errors.append(
                        f"{name}: state {response.status_code} {response.text[:120]}"
                    )
            except httpx.HTTPError as exc:
                errors.append(f"{name}: state exception {exc!r}")


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(pct / 100 * (len(ordered) - 1))))
    return ordered[index]


async def main() -> int:
    parser = argparse.ArgumentParser(description="Нагрузочный тест DataTap")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--users", type=int, default=10)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--duration", type=float, default=10.0, help="секунд")
    parser.add_argument("--taps", type=int, default=5, help="тапов в пакете")
    parser.add_argument("--tg-id-base", type=int, default=900_000_000)
    args = parser.parse_args()

    from app.core.config import get_settings  # noqa: PLC0415 - путь добавлен выше

    bot_token = get_settings().BOT_TOKEN

    latencies: list[float] = []
    statuses: Counter = Counter()
    errors: list[str] = []

    async with httpx.AsyncClient(
        base_url=args.base_url, timeout=httpx.Timeout(30.0)
    ) as client:
        health = await client.get("/health")
        if health.status_code != 200:
            print(f"ОШИБКА: /health -> {health.status_code}", file=sys.stderr)
            return 1

        print(
            f"== Вход {args.users} пользователей через initData =="
        )
        sessions: list[dict] = []
        for index in range(args.users):
            tg_id = args.tg_id_base + index
            try:
                sessions.append(await login(client, tg_id, bot_token))
            except httpx.HTTPError as exc:
                errors.append(f"login tg_id={tg_id}: {exc!r}")
        print(f"вошли: {len(sessions)}/{args.users}")
        if not sessions:
            print("ОШИБКА: ни один пользователь не вошёл", file=sys.stderr)
            for line in errors[:5]:
                print(" ", line, file=sys.stderr)
            return 1

        print(
            f"== Нагрузка: {args.concurrency} воркеров, {args.duration} c, "
            f"пакет по {args.taps} тапов =="
        )
        stop_at = time.monotonic() + args.duration
        started = time.perf_counter()
        tasks = []
        for index in range(args.concurrency):
            session = sessions[index % len(sessions)]
            tasks.append(
                asyncio.create_task(
                    worker(
                        f"w{index}",
                        client,
                        session,
                        args,
                        stop_at,
                        latencies,
                        statuses,
                        errors,
                    )
                )
            )
        await asyncio.gather(*tasks)
        elapsed = time.perf_counter() - started

    requests_total = sum(statuses.values())
    print(f"\n== Итог ({elapsed:.1f} c) ==")
    print(f"запросов:        {requests_total} ({requests_total / elapsed:.0f}/с)")
    print(f"статусы:         {dict(sorted(statuses.items()))}")
    if latencies:
        print(
            "латентность мс:  "
            f"p50={percentile(latencies, 50):.1f} "
            f"p95={percentile(latencies, 95):.1f} "
            f"p99={percentile(latencies, 99):.1f} "
            f"max={max(latencies):.1f} "
            f"mean={statistics.fmean(latencies):.1f}"
        )
    server_errors = sum(count for status, count in statuses.items() if status >= 500)
    print(f"ошибок сервера:  {server_errors}")
    if errors:
        print("\n-- первые ошибки --")
        for line in errors[:10]:
            print(" ", line)

    # 4xx здесь — бизнес-отказы (энергия/лимиты), 5xx — дефекты сервера.
    return 1 if server_errors or any("exception" in e for e in errors) else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
