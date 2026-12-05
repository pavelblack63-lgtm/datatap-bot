"""Задания: серверная проверка условий и выдача наград.

Принципы (ТЗ):

* условие выполняется **только на сервере** по данным из БД — клиент не
  передаёт «я выполнил»;
* прогресс хранится в `user_tasks`, полученные награды — в `claims_count`;
* выдача награды идемпотентна: ключ привязан к номеру получения, повтор
  не начисляет дважды;
* уникальность `(user_id, task_id)` исключает параллельные строки прогресса;
* `resets_daily` — прогресс сбрасывается при смене UTC-даты.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import (
    ConditionType,
    OperationType,
    ReferralRelationship,
    Task,
    User,
    UserTask,
    UserUpgrade,
)
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService

logger = get_logger(__name__)


@dataclass(frozen=True)
class TaskProgress:
    code: str
    title: str
    description: str
    icon: str
    task_type: str
    condition_type: str
    progress: int
    target: int
    completed: bool
    reward_amount: int
    claims_count: int
    max_claims: int
    claimable: bool
    resets_daily: bool

    @property
    def percent(self) -> int:
        if self.target <= 0:
            return 100 if self.completed else 0
        return min(100, int(self.progress * 100 / self.target))


@dataclass(frozen=True)
class TaskClaimResult:
    task_code: str
    reward: int
    balance: int
    claims_count: int
    replayed: bool = False


class TaskService:
    def __init__(self, session: AsyncSession):
        self.session = session

    # ----------------------------------------------------------- условия
    async def _evaluate(
        self, user: User, task: Task
    ) -> int:
        """Возвращает фактический прогресс по условию из БД."""
        condition = task.condition_type
        target = task.condition_target
        value = int(task.condition_value)

        if condition == ConditionType.TAPS_TOTAL:
            return int(user.tap_count)

        if condition == ConditionType.EARNED_TOTAL:
            return int(user.total_earned)

        if condition == ConditionType.BALANCE_AT_LEAST:
            return int(user.balance)

        if condition == ConditionType.LOGIN_DAYS:
            return int(user.login_days)

        if condition == ConditionType.REFERRALS_COUNT:
            count = await self.session.scalar(
                select(func.count())
                .select_from(ReferralRelationship)
                .where(ReferralRelationship.referrer_user_id == user.id)
            )
            return int(count or 0)

        if condition == ConditionType.UPGRADE_OWNED:
            if not target:
                raise ValidationFailed("Задание без цели улучшения")
            count = await self.session.scalar(
                select(func.count())
                .select_from(UserUpgrade)
                .where(UserUpgrade.user_id == user.id, UserUpgrade.code == target)
            )
            return int(count or 0)

        if condition == ConditionType.UPGRADE_LEVEL:
            if not target:
                raise ValidationFailed("Задание без цели улучшения")
            level = await self.session.scalar(
                select(UserUpgrade.level).where(
                    UserUpgrade.user_id == user.id, UserUpgrade.code == target
                )
            )
            return int(level or 0)

        raise ValidationFailed(f"Неизвестный тип условия: {condition}")

    async def _get_or_create_progress(
        self, user_id: int, task: Task, today: date
    ) -> UserTask:
        result = await self.session.execute(
            select(UserTask)
            .where(UserTask.user_id == user_id, UserTask.task_id == task.id)
            .with_for_update()
        )
        record = result.scalar_one_or_none()

        if record is None:
            record = UserTask(
                user_id=user_id, task_id=task.id, progress=0, claims_count=0
            )
            self.session.add(record)
            try:
                await self.session.flush()
            except IntegrityError:
                raise Conflict("Прогресс задания уже создано конкурентом")

        if task.resets_daily and record.period_date != today:
            record.progress = 0
            record.claims_count = 0
            record.period_date = today
            self.session.add(record)
            await self.session.flush()

        return record

    # --------------------------------------------------------------- API
    async def list_for_user(
        self, user_id: int, *, now: datetime | None = None
    ) -> list[TaskProgress]:
        """Все активные задания с прогрессом и доступностью награды."""
        moment = now or utcnow()
        today = moment.date()

        user = (
            await self.session.execute(
                select(User).where(User.id == user_id).with_for_update()
            )
        ).scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")

        tasks = (
            await self.session.execute(
                select(Task)
                .where(Task.is_active.is_(True))
                .order_by(Task.sort_order, Task.id)
            )
        ).scalars().all()

        out: list[TaskProgress] = []
        for task in tasks:
            if task.valid_from is not None and moment < task.valid_from:
                continue
            if task.valid_until is not None and moment > task.valid_until:
                continue

            record = await self._get_or_create_progress(user_id, task, today)
            progress = await self._evaluate(user, task)
            target = int(task.condition_value)

            # Прогресс пишем только вверх (условия монотонны), чтобы
            # устаревшие данные не откатили достижение.
            if progress > int(record.progress):
                record.progress = progress
                self.session.add(record)

            effective_progress = max(progress, int(record.progress))
            completed = effective_progress >= target
            claimable = (
                completed
                and int(record.claims_count) < int(task.max_claims_per_user)
            )

            out.append(
                TaskProgress(
                    code=task.code,
                    title=task.title,
                    description=task.description,
                    icon=task.icon,
                    task_type=task.task_type,
                    condition_type=task.condition_type,
                    progress=effective_progress,
                    target=target,
                    completed=completed,
                    reward_amount=int(task.reward_amount),
                    claims_count=int(record.claims_count),
                    max_claims=int(task.max_claims_per_user),
                    claimable=claimable,
                    resets_daily=bool(task.resets_daily),
                )
            )
        await self.session.flush()
        return out

    async def claim(
        self,
        user_id: int,
        task_code: str,
        *,
        now: datetime | None = None,
        source: str = "mini_app",
    ) -> TaskClaimResult:
        """Выдаёт награду за выполненное задание."""
        moment = now or utcnow()
        today = moment.date()

        task = (
            await self.session.execute(select(Task).where(Task.code == task_code))
        ).scalar_one_or_none()
        if task is None:
            raise NotFound("Задание не найдено")
        if not task.is_active:
            raise Conflict("Задание недоступно")
        if task.valid_from is not None and moment < task.valid_from:
            raise Conflict("Задание ещё не началось")
        if task.valid_until is not None and moment > task.valid_until:
            raise Conflict("Задание завершено")

        user = (
            await self.session.execute(
                select(User).where(User.id == user_id).with_for_update()
            )
        ).scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")

        record = await self._get_or_create_progress(user_id, task, today)
        claims = int(record.claims_count)

        progress = await self._evaluate(user, task)
        if progress > int(record.progress):
            record.progress = progress
            self.session.add(record)
            await self.session.flush()

        if int(record.progress) < int(task.condition_value):
            raise ValidationFailed(
                "Условие не выполнено",
                details={
                    "progress": int(record.progress),
                    "target": int(task.condition_value),
                },
            )

        if claims >= int(task.max_claims_per_user):
            raise Conflict("Награда за это задание уже получена")

        economy = EconomyService(self.session)
        amount = int(task.reward_amount)
        if amount > 0:
            # Для заданий со сбросом `claims_count` обнуляется каждый день,
            # поэтому в ключ входит дата периода — иначе награда за сегодня
            # совпала бы с вчерашним ключом и не была бы выдана.
            period = today.isoformat() if task.resets_daily else "all"
            result = await economy.credit(
                user_id=user_id,
                amount=amount,
                operation_type=OperationType.TASK_REWARD,
                source=source,
                idempotency_key=f"task:{user_id}:{task.id}:{claims}:{period}",
                reference_id=task.code,
                metadata={"task_code": task.code, "claim_index": claims},
            )
            balance = result.balance
        else:
            balance = int(user.balance)

        record.claims_count = claims + 1
        record.last_claim_at = moment
        record.progress = int(record.progress)
        self.session.add(record)
        try:
            await self.session.flush()
        except IntegrityError:
            raise Conflict("Награда уже получена")

        logger.info(
            "Награда за задание user=%s task=%s amount=%s",
            user.tg_id,
            task.code,
            amount,
        )
        return TaskClaimResult(
            task_code=task.code,
            reward=amount,
            balance=balance,
            claims_count=claims + 1,
            replayed=False,
        )


__all__ = ["TaskService", "TaskProgress", "TaskClaimResult"]
