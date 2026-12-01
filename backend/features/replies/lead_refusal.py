"""«В отказ» — решение человека по лиду рекламодателя, который ждёт человека.

Слово владельца 25.11.2026: ответ рекламодателя «спасибо, нам это не интересно» висел
в «Диалогах с рекламодателями» как «лид — ждёт человека», а снять его можно было только «Взять в
работу» — и лид уходил в CRM. Отказ снимает ответ с ожидания теми же `reviewed_by`/`reviewed_at`, что
«взять» (по ним «ждёт человека» считают все этапы), и ставит `decision = refused`: так переписка
показывает «лид в отказе», а передача в CRM и выгрузка лидов его не берут (`lead_handoff._leads`).

Проверки — те же, что у «взять» (`ReplyRepository.open_lead`): не лид, уже в работе или уже в
отказе — отказ словами до записи. Журнал пишет маршрут (`AuditAction.LEAD_REFUSED`).

**Решение по ответу закрывает и ранние ждущие ответы того же диалога** (`cover_earlier`, лог
проверок 01.12.2026): у собеседника, писавшего не раз, «В отказ» по последнему ответу оставлял
ранние ждать человека, и диалог оставался «лид — ждёт человека». Решают переписку, а не письмо:
ранние получают то же решение, тот же «кто и когда». Ответ, пришедший позже решения, ждёт, как и ждал.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.features.core.domain import ReplyDecision, ReplyKind
from backend.features.core.models.outreach import ReplyModel
from backend.features.replies.repository import ReplyRepository

#: Кто решил отказ, поставленный моделью (`reply_kind_pass.py`): такой отказ снимает «Взять в работу».
MODEL_BY = "модель"


async def refuse(
    repository: ReplyRepository, reply: ReplyModel, *, by: str, now: datetime | None = None
) -> datetime:
    """Лид — в отказ: кто и когда, и слово решения. Возвращает время решения."""
    await repository.open_lead(reply)
    moment = now or datetime.now(UTC)
    reply.reviewed_by = by[:128]
    reply.reviewed_at = moment
    reply.decision = ReplyDecision.REFUSED
    return moment


async def cover_earlier(session: AsyncSession, reply: ReplyModel) -> int:
    """Ранние ждущие ответы человека того же диалога — тем же решением, что у `reply` (взят или в
    отказе): «кто и когда» и слово решения. Сколько закрыто. Передачу в CRM это не ставит: её
    ставит кнопка только по своему ответу, а в отказе ответ в CRM и не уходит."""
    if reply.thread_id is None or reply.reviewed_at is None:
        return 0
    covered = await session.execute(
        update(ReplyModel)
        .where(
            ReplyModel.thread_id == reply.thread_id,
            ReplyModel.id != reply.id,
            ReplyModel.kind == ReplyKind.HUMAN,
            ReplyModel.reviewed_at.is_(None),
            ReplyModel.created_at <= reply.created_at,
        )
        .values(
            reviewed_by=reply.reviewed_by, reviewed_at=reply.reviewed_at, decision=reply.decision
        )
        .execution_options(synchronize_session=False)
    )
    return int(getattr(covered, "rowcount", 0) or 0)


async def lift_model_refusal(session: AsyncSession, reply: ReplyModel) -> int:
    """Снять отказ, поставленный моделью, со всего диалога — человек берёт лид в работу.

    Ошибся не человек, а модель: решение человека сильнее, и «Взять в работу» его ставит. Снимаются
    только отказы модели (`MODEL_BY`) — отказ человека снимать нечем, как и прежде. Сколько снято."""
    if reply.thread_id is None or reply.reviewed_by != MODEL_BY:
        return 0
    lifted = await session.execute(
        update(ReplyModel)
        .where(ReplyModel.thread_id == reply.thread_id, ReplyModel.reviewed_by == MODEL_BY)
        .values(reviewed_by=None, reviewed_at=None, decision=None)
        .execution_options(synchronize_session=False)
    )
    await session.refresh(reply)
    return int(getattr(lifted, "rowcount", 0) or 0)
