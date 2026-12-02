"""Письмо лиду без человека словами — для «Диалогов» (02.12.2026).

Что система делает с лидом вместо человека — уточняет предложение или держит лид на таймере, — и что
с её письмом, говорит сервер одной строкой (`Shown.words`) и словами вида и состояния строки
(`Shown.kind`, `Shown.state`, `replies/lead_park.py`): экран показывает их как есть и своих правил не
держит. Слова — из строки `lead_letters` и её письма: ушло ли и когда, до какого дня таймер, а снято,
остановлено или истекло — почему (`reason` строки, слова прохода `letters/lead_letter_send.py`).

Главная строка переписки — та, что ещё ведёт лида (`lead_park.active`): ради неё лид не ждёт
человека; иначе — последняя. Уточнение и таймер у переписки — по одному, так что строк у неё не
больше двух.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.features.core.domain import MessageStatus
from backend.features.core.models.lead_letter import LeadLetterModel
from backend.features.core.models.outreach import MessageModel
from backend.features.replies.lead_park import Kind, State, active

#: Письмо вида — как его зовут, что с ним будет и что сделали, когда ушло.
_LETTER = {Kind.CLARIFY: "Уточнение предложения", Kind.TIMER: "Напоминание по таймеру"}
_WILL = {Kind.CLARIFY: "Уточним предложение", Kind.TIMER: "Напомним по таймеру"}
#: Снятая строка: у уточнения снято письмо, у таймера — сам таймер, что бы ни было с напоминанием.
_CANCELLED = {Kind.CLARIFY: "Уточнение предложения снято", Kind.TIMER: "Таймер снят"}
#: Причины у строки нет — так говорит экран, а не молчит.
_NO_REASON = "причина не записана"


@dataclass(frozen=True, slots=True)
class Shown:
    """Письмо лиду в переписке — как его видит человек."""

    kind: Kind
    state: State
    words: str
    #: Ответ, по которому лид припаркован.
    reply_id: int
    #: Письмо строки — оно же в ленте переписки. Пусто — письма ещё нет или его удалили.
    letter_id: int | None = None
    #: Срок таймера: до него ждём ответа — до напоминания, а после него ответа на напоминание.
    #: У уточнения пусто: оно уходит сразу.
    due_at: datetime | None = None


def _day(moment: datetime | None) -> str:
    return f"{moment:%d.%m}" if moment is not None else "—"


def _soon(kind: Kind, reason: str | None) -> str:
    """Письмо уйдёт ближайшим проходом — или ждёт, и чего: словами прохода (окно получателя, отдых
    ящика, молчащий DNS)."""
    return (
        f"{_WILL[kind]}: {reason}" if reason else f"{_WILL[kind]} — письмо уйдёт ближайшим проходом"
    )


def _queued(row: LeadLetterModel, letter: MessageModel | None) -> str:
    """Письмо заведено и ждёт отправки — или уже отправляется."""
    kind = Kind(row.kind)
    if letter is not None and letter.status is MessageStatus.SENDING:
        return f"{_LETTER[kind]} отправляется — почта ещё не сказала, ушло ли"
    return _soon(kind, row.reason)


def _pending(row: LeadLetterModel) -> str:
    """Письма ещё нет: таймер ждёт срока, уточнение — прохода. Письмо не завелось — почему, словами
    прохода: они сами называют письмо («Уточнение предложения в переписке №… пока не отправить: …»)."""
    if row.reason:
        return row.reason
    if row.kind == Kind.TIMER:
        return f"Лид на таймере до {_day(row.due_at)} — напоминание ждёт срока"
    return _soon(Kind.CLARIFY, None)


def _sent(row: LeadLetterModel, letter: MessageModel | None) -> str:
    """Письмо ушло: уточнение на этом кончилось, таймер ждёт ответа на напоминание до срока."""
    sent = letter.sent_at if letter is not None and letter.sent_at is not None else row.decided_at
    if row.kind == Kind.TIMER:
        return f"Напомнили по таймеру {_day(sent)} — ждём ответа лида до {_day(row.due_at)}"
    return f"Уточнили предложение — письмо ушло {_day(sent)}"


def _expired(letter: MessageModel | None) -> str:
    """Таймер истёк: и на напоминание ответа нет — лид снова ждёт человека."""
    words = "Лид не ответил на таймер — снова ждёт человека"
    if letter is None or letter.sent_at is None:
        return words
    return f"{words}: напомнили {_day(letter.sent_at)}, ответа нет"


def words_of(row: LeadLetterModel, letter: MessageModel | None) -> Shown:
    """Строка письма лиду словами для экрана — по строке и её письму."""
    kind, state = Kind(row.kind), State(row.state)
    if state is State.PENDING:
        words = _pending(row)
    elif state is State.LETTER:
        words = _queued(row, letter)
    elif state is State.SENT:
        words = _sent(row, letter)
    elif state is State.EXPIRED:
        words = _expired(letter)
    elif state is State.CANCELLED:
        words = f"{_CANCELLED[kind]}: {row.reason or _NO_REASON}"
    else:
        words = f"{_LETTER[kind]} остановлено: {row.reason or _NO_REASON}"
    return Shown(
        kind=kind,
        state=state,
        words=words,
        reply_id=row.reply_id,
        letter_id=row.message_id,
        due_at=row.due_at if kind is Kind.TIMER else None,
    )


async def shown(
    session: AsyncSession, thread_ids: Collection[int] | None = None
) -> dict[int, Shown]:
    """Письмо лиду переписок `thread_ids` (или всех, где оно есть): номер переписки → слова. Два
    запроса на любой список: строки и их письма."""
    statement = select(LeadLetterModel).order_by(
        LeadLetterModel.thread_id,
        case((active(), 0), else_=1),
        LeadLetterModel.id.desc(),
    )
    if thread_ids is not None:
        statement = statement.where(LeadLetterModel.thread_id.in_(list(thread_ids)))
    picked: dict[int, LeadLetterModel] = {}
    for row in (await session.scalars(statement)).all():
        picked.setdefault(row.thread_id, row)
    letter_ids = [row.message_id for row in picked.values() if row.message_id is not None]
    letters = (
        {
            letter.id: letter
            for letter in (
                await session.scalars(select(MessageModel).where(MessageModel.id.in_(letter_ids)))
            ).all()
        }
        if letter_ids
        else {}
    )
    return {
        thread: words_of(row, letters.get(row.message_id) if row.message_id is not None else None)
        for thread, row in picked.items()
    }
