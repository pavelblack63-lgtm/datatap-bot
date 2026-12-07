"""Маршруты REST API DataTap 2.0 (`/api/v1`)."""

from app.api.routers import (
    admin,
    auth,
    combo,
    daily,
    game,
    health,
    referral,
    tasks,
    upgrades,
)

__all__ = [
    "admin",
    "auth",
    "combo",
    "daily",
    "game",
    "health",
    "referral",
    "tasks",
    "upgrades",
]
