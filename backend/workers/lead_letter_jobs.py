"""Проход писем лиду рекламодателя без человека — проводка (`letters/lead_letter_send.py`).

Идёт в процессе разбора (`workers/reaper.py`) своим циклом, как вид ответа. Своя у прохода только
проводка: база, почта и рубильники (`OUTREACH_ADVERTISER_CLARIFY`, `OUTREACH_ADVERTISER_REMINDER`).
Оба выключены — проход в базу не ходит; строк, которые ведут лида, нет — почты он не собирает.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.config import lead_letters as cfg
from backend.config import storage
from backend.features.letters import lead_letter_send
from backend.features.letters.transport_factory import Transports, in_use
from backend.features.replies import lead_park
from backend.features.replies.lead_park import State

logger = logging.getLogger(__name__)


async def _anything(session: AsyncSession) -> bool:
    """Есть ли проходу работа: строка ещё ведёт лида. Дешёвый вопрос до почты."""
    found = await session.scalar(select(exists().where(lead_park.active())))
    return bool(found)


async def run_pass() -> None:
    """Один проход: строки писем лиду — от срока до письма, от письма до конца."""
    if not lead_letter_send.kinds(on=True):
        return
    engine = create_async_engine(storage.DSN)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            if not await _anything(session):
                return
        async with factory() as session, in_use(Transports()) as transports:
            passed = await lead_letter_send.run(
                session, transports, now=datetime.now(UTC), limit=cfg.BATCH
            )
        moved = passed.moved
        if moved:  # строки, которые только ждут срока или окна, журнал каждую минуту не пишут
            logger.info(
                "письма лиду: заведено %s, ушло %s, снято %s, остановлено %s, истекло %s",
                moved[State.LETTER],
                moved[State.SENT],
                moved[State.CANCELLED],
                moved[State.STOPPED],
                moved[State.EXPIRED],
            )
        if passed.delivered:
            logger.debug("письма лиду: письма — %s", passed.delivered)
    finally:
        await engine.dispose()
