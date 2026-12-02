"""Лид рекламодателя без человека: письмо-уточнение или таймер вместо «ждёт человека».

Вид ответа (`replies/advertiser_reply.py`) называет, что человек ответил на наше первое письмо. Два
вида продолжаются без человека — неизменяемым письмом в ту же переписку, с её ящика
(`letters/lead_letter_texts.py`):

- **их прайс** (`their_price`) — прислали цену размещения у себя или не поняли, что мы предлагаем:
  уходит уточнение предложения, и лид ждёт ответа на него. Второго уточнения нет;
- **«позже»** (`later`) — «передали команде, вернёмся»: лид на таймере. Срок без ответа с того же
  сайта — одно напоминание; ещё срок без ответа — лид снова ждёт человека.

Строка `lead_letters` — на ответ, по которому лид припаркован: вид, состояние, срок, письмо и почему
снято. Одно уточнение и один таймер на переписку: снятый таймер заново не ставится. Ведёт строку
проход писем лиду (`letters/lead_letter_send.py`).

**Парковка — метка модели на ответах диалога** (`lead_decision.parked`): «кто и когда» модели и
слово вида (`DECISIONS`). Строка кончилась, а лид не ответил — метки вида снимаются (`lift`), и лид
снова ждёт человека.

Здесь — словарь строки и снятие меток. Строк пока не заводит ни один путь: рубильники писем
выключены (`config/lead_letters.py`), а запуска в проходе вида ответа ещё нет.
"""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import ColumnElement, and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.features.core.domain import ReplyDecision, ReplyKind
from backend.features.core.models.lead_letter import LeadLetterModel
from backend.features.core.models.outreach import ReplyModel
from backend.features.replies.lead_decision import MODEL_BY
from backend.features.replies.lead_refusal import cover_earlier


class Kind(StrEnum):
    """Какое письмо ведёт лид (`lead_letters.kind`)."""

    #: Уточнение предложения: ответ — их прайс или непонимание; письмо уходит сразу.
    CLARIFY = "clarify"
    #: Таймер «свяжемся позже»: напоминание — к сроку, если ответа с того же сайта нет.
    TIMER = "timer"


class State(StrEnum):
    """Где строка в жизни лида (`lead_letters.state`)."""

    #: Ждёт срока (`due_at`): у уточнения — сразу, у таймера — срок после ответа. Письма нет.
    PENDING = "pending"
    #: Письмо заведено (`message_id`) и ждёт отправки: окна получателя и лимитов ящика.
    LETTER = "letter"
    #: Письмо ушло. Уточнение на этом кончается; таймер ждёт ответа ещё срок (`due_at`).
    SENT = "sent"
    #: Таймер: напоминание ушло, а срок после него прошёл без ответа — лид снова ждёт человека.
    EXPIRED = "expired"
    #: Снято: пришёл ответ с того же сайта, лид решил человек или рубильник выключили — почему,
    #: словами в `reason`.
    CANCELLED = "cancelled"
    #: Письмо не ушло или не дошло: остановлено, отказ доставки — почему, словами в `reason`.
    STOPPED = "stopped"


#: Слово решения у ответов, по которым лид припаркован (`replies.decision`), — у каждого вида своё.
DECISIONS: dict[Kind, ReplyDecision] = {
    Kind.CLARIFY: ReplyDecision.CLARIFIED,
    Kind.TIMER: ReplyDecision.TIMER,
}


def active() -> ColumnElement[bool]:
    """Строка ещё ведёт лида: ждёт срока, её письмо ждёт отправки — или напоминание ушло, и таймер
    ждёт ответа на него. Ушедшее уточнение строку кончает: следующий ответ лида идёт обычным путём."""
    return or_(
        LeadLetterModel.state.in_((State.PENDING, State.LETTER)),
        and_(LeadLetterModel.kind == Kind.TIMER, LeadLetterModel.state == State.SENT),
    )


async def lift(session: AsyncSession, row: LeadLetterModel) -> int:
    """Снять метки вида строки `row` с ответов её переписки: лид снова ждёт человека. Сколько снято.

    Снимаются только наши — «кто» модели и слово вида строки: решение человека, отказ модели и
    метка другого вида остаются. **Последний ответ диалога уже решён** (взят, в отказе, у письма
    системы) — ранние ждущие получают его решение (`cover_earlier`): иначе снятые метки оставили бы
    диалог «ждёт человека» под решённым ответом. Без фиксации — её делает вызывающий."""
    lifted = await session.execute(
        update(ReplyModel)
        .where(
            ReplyModel.thread_id == row.thread_id,
            ReplyModel.reviewed_by == MODEL_BY,
            ReplyModel.decision == DECISIONS[Kind(row.kind)],
        )
        .values(reviewed_by=None, reviewed_at=None, decision=None)
    )
    newest = await session.scalar(
        select(ReplyModel)
        .where(ReplyModel.thread_id == row.thread_id, ReplyModel.kind == ReplyKind.HUMAN)
        .order_by(ReplyModel.created_at.desc(), ReplyModel.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if newest is not None and newest.reviewed_at is not None:
        await cover_earlier(session, newest)
    return int(getattr(lifted, "rowcount", 0) or 0)
