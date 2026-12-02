"""Проход вида ответа рекламодателя: ждущие человека ответы людей — модели, отказ ставит код (01.12.2026).

**Что берёт.** Ответы людей в диалогах рекламодателей, которые ждут человека и которые модель ещё не
читала: снимка нет (`replies.model_parse`), решения нет (`reviewed_at`). Снимок пишется каждому
прочитанному — второй раз модель тот же ответ не читает. Модель не ответила (сеть, перегрузка, ключ) —
снимка нет, следующий проход спросит снова. Потолок расхода — проход встаёт до следующего раза.

**Когда отказ не ставится, хотя модель его назвала** (`_held`): в диалоге уже решал человек, мы уже
ответили из окна диалога или ушло письмо на названный адрес, переадресация ждёт своего прохода. Тогда —
только снимок с видом: продолжение у человека. Решал человек — по `lead_decision.decided`: отказ модели
в диалоге — решение, как и было, а парковка лида (ему пишет система) — нет, и отказ нового ответа она
не держит.

**Отказ модели — как кнопка, но снимаемый.** Те же поля решения, что у «В отказ» (`lead_refusal.refuse`),
ранние ждущие ответы диалога — тем же решением (`cover_earlier`), запись в журнал действий. Кто решил —
`lead_refusal.MODEL_BY`: такой отказ человек снимает «Взять в работу» (`lead_refusal.lift_model_marks`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import outreach as outreach_cfg
from backend.features.access.repository import AccessRepository
from backend.features.core import usage
from backend.features.core.domain import AuditAction, ReplyKind, Stage
from backend.features.core.models.outreach import (
    CampaignModel,
    MessageModel,
    ReplyModel,
    ThreadModel,
)
from backend.features.core.models.redirect import LeadRedirectModel
from backend.features.letters.chain import ANSWER_STEP, REDIRECT_STEP
from backend.features.replies import lead_decision, lead_refusal
from backend.features.replies.advertiser_reply import Read, ReplyKindClient
from backend.features.replies.html_text import readable
from backend.features.replies.lead_redirect import State
from backend.features.replies.quoting import written_by_hand
from backend.features.replies.repository import LeadError, ReplyRepository
from backend.shared import llm_spend

logger = logging.getLogger(__name__)

#: Ключ этапа в снимке — как у продаж (`sales/replies.py`): по нему видно, чей это снимок.
SNAPSHOT_STAGE = Stage.ADVERTISERS.value


@dataclass
class Passed:
    """Итог прохода — для строки журнала."""

    read: int = 0
    refused: int = 0
    held: int = 0
    retry: int = 0
    stopped: str | None = None


def waiting() -> Any:
    """Ответы людей в диалогах рекламодателей: модель не читала, человек не решал — старые первыми."""
    return (
        select(ReplyModel)
        .join(ThreadModel, ThreadModel.id == ReplyModel.thread_id)
        .join(CampaignModel, CampaignModel.id == ThreadModel.campaign_id)
        .where(
            CampaignModel.stage == Stage.ADVERTISERS,
            ReplyModel.kind == ReplyKind.HUMAN,
            ReplyModel.model_parse.is_(None),
            ReplyModel.reviewed_at.is_(None),
        )
        .order_by(ReplyModel.id)
    )


async def _held(session: AsyncSession, reply: ReplyModel) -> str | None:
    """Почему отказ модели не ставится, хотя она его назвала. `None` — ставится."""
    thread = reply.thread_id
    decided = exists().where(ReplyModel.thread_id == thread, lead_decision.decided())
    if await session.scalar(select(decided)):
        return "в диалоге уже решал человек"
    answered = exists().where(
        MessageModel.thread_id == thread, MessageModel.step.in_((ANSWER_STEP, REDIRECT_STEP))
    )
    if await session.scalar(select(answered)):
        return "мы уже ответили в переписке"
    redirect = exists().where(
        LeadRedirectModel.thread_id == thread,
        LeadRedirectModel.state.in_((State.PENDING, State.LETTER)),
    )
    if await session.scalar(select(redirect)):
        return "переадресация ждёт своего прохода"
    return None


def _text(reply: ReplyModel) -> str:
    """Что видит модель — то же, что человек на экране: написанное им, без цитаты нашего письма."""
    text = readable(reply.raw_body)
    return written_by_hand(text) or text


async def _refuse(session: AsyncSession, reply: ReplyModel, read: Read, now: datetime) -> bool:
    """Отказ, как кнопка «В отказ», от имени модели. Ложь — ответ успели решить (`LeadError`)."""
    repository = ReplyRepository(session)
    try:
        await lead_refusal.refuse(repository, reply, by=lead_refusal.MODEL_BY, now=now)
    except LeadError as exc:
        logger.info("вид ответа: ответ №%s — отказ не ставлю: %s", reply.id, exc)
        return False
    await session.flush()
    await lead_refusal.cover_earlier(session, reply)
    await AccessRepository(session).record(
        AuditAction.LEAD_REFUSED,
        target=f"reply:{reply.id}",
        details={
            "действие": "лид — в отказ: решила модель",
            "слова ответа": read.quote,
            "уверенность": round(read.confidence, 2),
        },
        stage=Stage.ADVERTISERS,
    )
    return True


async def _one(
    session: AsyncSession, client: ReplyKindClient, reply: ReplyModel, now: datetime, passed: Passed
) -> None:
    names = (outreach_cfg.SENDER_NAME, reply.from_name or "")
    with llm_spend.scope(stage=SNAPSHOT_STAGE):
        read = await client.read(_text(reply), subject=reply.subject or "", names=names)
    if read.retry:
        passed.retry += 1
        logger.info(
            "вид ответа: ответ №%s — модель не ответила (%s), спрошу снова", reply.id, read.trouble
        )
        return
    passed.read += 1
    held = await _held(session, reply) if read.refuses else None
    refused = read.refuses and held is None and await _refuse(session, reply, read, now)
    passed.held += int(held is not None)
    passed.refused += int(refused)
    reply.model_parse = {
        "stage": SNAPSHOT_STAGE,
        **read.snapshot,
        "trouble": read.trouble,
        "refused": refused,
        "held": held,
    }
    await session.commit()


async def run(
    session: AsyncSession, client: ReplyKindClient, *, now: datetime, limit: int
) -> Passed:
    """Один проход: до `limit` ждущих ответов — каждый своей фиксацией."""
    passed = Passed()
    replies = list(await session.scalars(waiting().limit(limit)))
    for reply in replies:
        try:
            await usage.ensure_llm_within_cap(session)
            await _one(session, client, reply, now, passed)
        except usage.LlmCapExceededError as exc:
            # Откатывать нечего: отказ — до записи снимка, резерв пишет свой сеанс учёта.
            passed.stopped = str(exc)
            logger.warning("вид ответа: стоп на потолке расхода модели — %s", exc)
            break
    return passed
