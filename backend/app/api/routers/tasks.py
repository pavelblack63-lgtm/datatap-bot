"""Маршруты заданий."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path

from app.api.deps import CurrentUser, SessionDep
from app.api.schemas import TaskClaimOut, TaskOut
from app.services.task_service import TaskService

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("", response_model=list[TaskOut], summary="Задания с прогрессом")
async def list_tasks(current: CurrentUser, session: SessionDep) -> list[TaskOut]:
    """Активные задания: прогресс, выполнение и доступность награды."""
    progress = await TaskService(session).list_for_user(current.user.id)
    return [TaskOut.model_validate(item) for item in progress]


@router.post("/{code}/claim", response_model=TaskClaimOut, summary="Забрать награду")
async def claim_task(
    current: CurrentUser,
    session: SessionDep,
    code: Annotated[str, Path(min_length=1, max_length=64)],
) -> TaskClaimOut:
    """Начисляет награду за выполненное задание (идемпотентно по счётчику)."""
    result = await TaskService(session).claim(current.user.id, code)
    return TaskClaimOut(
        task_code=result.task_code,
        reward=result.reward,
        balance=result.balance,
        claims_count=result.claims_count,
        replayed=result.replayed,
    )


__all__ = ["router"]
