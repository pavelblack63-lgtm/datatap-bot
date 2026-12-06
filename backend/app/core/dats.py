"""Форматирование сумм DATS для человека.

Деньги в проекте хранятся в целых минимальных единицах (`DATS_SCALE`),
поэтому и строка строится целочисленной арифметикой — без float.
"""

from __future__ import annotations

from app.core.config import DATS_SCALE


def format_dats(amount: int) -> str:
    """Минимальные единицы DATS → строка вида `12.34`."""
    sign = "-" if amount < 0 else ""
    value = abs(int(amount))
    return f"{sign}{value // DATS_SCALE}.{value % DATS_SCALE:02d}"


__all__ = ["format_dats"]
