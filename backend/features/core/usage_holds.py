"""Учёт резервов вызовов модели (`shared/llm_spend.py`, 28.11.2026) — строками расхода.

Вызов модели — как авторизация платежа: до HTTP-вызова строка `reserved` худшего случая со сроком,
после — снять или оставить оценкой (`estimated`); незакрытый к сроку резерв переводит в оценку
сторож разбора мёртвых (`expire`, `workers/reaper.py`). Потолки модели (`usage.py`) считают все
строки — счёт, резервы и оценки — одной суммой; остаток полем по-прежнему не хранится.

Подключается сам (`llm_spend.attach`), когда процесс импортирует расход (`usage.py`, в конце).

Платный вызов данных без ответа (выдача, Hunter; 30.11.2026) резерва не держит — у него нет худшего
случая до вызова, зато цена запроса известна по смете: после потери вызывающий пишет её строкой
`estimated` той же своей фиксацией (`estimate`).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.features.core import usage
from backend.features.core.domain import Stage, UsageProvider
from backend.features.core.models.ops import USAGE_ESTIMATED, USAGE_RESERVED, UsageRecordModel
from backend.shared import llm_spend
from backend.shared.database.base import SessionFactory
from backend.shared.numbers import spaced

logger = logging.getLogger(__name__)


class _Ledger:
    """Учёт резервов вызовов модели (`shared/llm_spend.py`, 28.11.2026) — строками расхода.

    Резерв — строка `reserved` худшего случая со сроком, своей сессией и своей фиксацией до
    HTTP-вызова: падение вызывающего её не откатит, и потолки видят вызов «в пути». Расчёт:
    ответ пришёл или отказ заведомо бесплатен — резерв удаляется, а счёт пишет вызывающий, как
    прежде, со своим прогоном и этапом (`record`); иначе резерв становится оценкой (`estimated`).
    Резерв закрывается только из состояния `reserved`: оценку сторожа (`expire`) поздний расчёт
    не тронет. Операция — только модели (`_LLM`): иначе резерв ушёл бы в чужой счёт."""

    async def reserve(self, hold: llm_spend.Hold) -> int:
        if usage.OPERATION_PROVIDERS.get(hold.operation) is not UsageProvider.LLM:
            raise usage.UnknownOperationError(
                f"Операция «{hold.operation}» — не операция модели: резерв вызова ушёл бы "
                f"в чужой счёт. Назовите операцию модели из OPERATION_PROVIDERS."
            )
        async with SessionFactory() as session:
            entry = usage.record(session, operation=hold.operation, units=hold.tokens)
            entry.state, entry.call_id = USAGE_RESERVED, hold.call_id
            entry.deadline = datetime.now(UTC) + timedelta(seconds=hold.deadline_sec)
            await session.commit()
            return entry.id

    async def release(self, hold_id: int) -> None:
        async with SessionFactory() as session:
            await session.execute(
                delete(UsageRecordModel).where(
                    UsageRecordModel.id == hold_id, UsageRecordModel.state == USAGE_RESERVED
                )
            )
            await session.commit()

    async def keep(self, hold_id: int) -> None:
        async with SessionFactory() as session:
            await session.execute(
                update(UsageRecordModel)
                .where(UsageRecordModel.id == hold_id, UsageRecordModel.state == USAGE_RESERVED)
                .values(state=USAGE_ESTIMATED, deadline=None)
            )
            await session.commit()


#: Учёт резервов этого процесса (подключается при импорте — конец модуля).
LEDGER = _Ledger()


async def expire(session: AsyncSession, *, now: datetime) -> int:
    """Резервы, не закрытые к сроку, — в оценку (разбор мёртвых, `workers/reaper.py`): процесс
    упал посреди вызова или не записал расчёт. Провайдер мог взять деньги, и цифра остаётся в
    расходе. Сколько переведено; фиксирует вызывающий."""
    rows = (
        await session.execute(
            update(UsageRecordModel)
            .where(UsageRecordModel.state == USAGE_RESERVED, UsageRecordModel.deadline < now)
            .values(state=USAGE_ESTIMATED, deadline=None)
            .returning(
                UsageRecordModel.id,
                UsageRecordModel.operation,
                UsageRecordModel.units,
                UsageRecordModel.call_id,
            )
        )
    ).all()
    for hold_id, operation, units, call_id in rows:
        logger.warning(
            "резерв вызова модели №%s не закрыт к сроку — оставлен оценкой: %s токенов (%s)",
            hold_id,
            spaced(units or 0),
            operation,
            extra={"call_id": call_id, "operation": operation, "tokens": units},
        )
    return len(rows)


async def estimate(
    *,
    operation: str,
    topic: str,
    units: int | None = None,
    amount_usd: float | None = None,
    stage: Stage | None = None,
) -> None:
    """Платный вызов данных без ответа — строка оценкой (`estimated`) своей фиксацией.

    Запрос мог дойти, и провайдер мог взять деньги, а счёта в ответе нет: цену называет
    вызывающий по смете. Своя сессия — как у резерва модели: откат вызывающего строку не снимет,
    и потолки её увидят. Не записалась — строка журнала, без исключения: вызов уже сделан,
    а сбой учёта не должен отменять полученное."""
    where = {"operation": operation, "units": units, "amount_usd": amount_usd}
    try:
        async with SessionFactory() as session:
            entry = usage.record(
                session, operation=operation, units=units, amount_usd=amount_usd, stage=stage
            )
            entry.state = USAGE_ESTIMATED
            await session.commit()
    except Exception:  # вызов уже сделан: о трате остаётся сказать журналу
        logger.exception("%s: оценка потерянного платного вызова не записана", topic, extra=where)
        return
    logger.warning("%s: ответ потерян — в расход оценкой", topic, extra=where)


llm_spend.attach(LEDGER)
