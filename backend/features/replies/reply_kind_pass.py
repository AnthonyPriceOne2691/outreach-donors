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

**Их прайс и «позже» паркуют лид** (`_park`, 02.12.2026): уточнение предложения или таймер — ему пишет
система (`lead_park.park`: строка `lead_letters` и метка модели вида), тем же коммитом, что снимок.
Паркуется, только если всё сразу: рубильник письма включён, текст утверждён, вид уверенный
(`Read.sure`), ответ свежий (`FRESH_HOURS`: хвост, ждавший человека до включения, сам проход не
паркует), в переписке ещё не было уточнения (после него — человек; отказ — в отказ, как всегда) и
такого же письма (второго таймера нет; после таймера уточнение — можно), раньше в переписке никто
не ждёт человека (`lead_park.earlier_waiting`: метка письма спрятала бы ранний вопрос на свой срок), и
правило снятия письма молчит (`lead_letter_held.held`: с сайта позже не отвечали — так ответ и
последний в переписке, — в диалоге не решали, переписку не ведут). Иначе ответ ждёт человека, как
ждал, а в снимке — почему (`letter_held`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import lead_letters as lead_letters_cfg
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
from backend.features.letters import lead_letter, lead_letter_held, lead_letter_send
from backend.features.letters.chain import ANSWER_STEP, REDIRECT_STEP
from backend.features.letters.redirect_letter import NOT_ADVERTISER, talk_of
from backend.features.replies import advertiser_reply, lead_decision, lead_park, lead_refusal
from backend.features.replies.advertiser_reply import REFUSE_CONFIDENCE, Read, ReplyKindClient
from backend.features.replies.html_text import readable
from backend.features.replies.lead_redirect import State
from backend.features.replies.quoting import written_by_hand
from backend.features.replies.repository import LeadError, ReplyRepository
from backend.shared import llm_spend

logger = logging.getLogger(__name__)

#: Ключ этапа в снимке — как у продаж (`sales/replies.py`): по нему видно, чей это снимок.
SNAPSHOT_STAGE = Stage.ADVERTISERS.value

#: Вид ответа → письмо лиду без человека (`lead_park.py`): их прайс — уточнение, «позже» — таймер.
PARKS: dict[advertiser_reply.Kind, lead_park.Kind] = {
    advertiser_reply.Kind.THEIR_PRICE: lead_park.Kind.CLARIFY,
    advertiser_reply.Kind.LATER: lead_park.Kind.TIMER,
}

#: Почему лид не припаркован, хотя вид ответа ведёт к письму, — словами для снимка.
SWITCHED_OFF = "письмо вида выключено рубильником"
NOT_APPROVED = "текст письма не утверждён"
UNSURE = (
    "вид ответа не уверенный: нет дословных слов ответа или уверенность ниже "
    f"{round(REFUSE_CONFIDENCE * 100)}%"
)
STALE = "ответ старше {hours} ч: сам проход такой не паркует"
CLARIFIED = "в переписке уже уточняли предложение: дальше решает человек"
TIMED = "в переписке уже был таймер: второго нет"
EARLIER = "раньше в переписке ждёт человека другой ответ: диалог решает человек"


@dataclass
class Passed:
    """Итог прохода — для строки журнала."""

    read: int = 0
    refused: int = 0
    held: int = 0
    parked: int = 0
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


def _gate(
    kind: lead_park.Kind, read: Read, reply: ReplyModel, now: datetime, *, tail: bool
) -> str | None:
    """Почему письмо вида `kind` не ставится по самому ответу и настройкам. `None` — ставится.
    Хвост (`tail`, команда `outreach lead-letters`) свежесть не спрашивает: его берёт человек."""
    if not lead_letter_send.enabled(kind):
        return SWITCHED_OFF
    if not lead_letter.approved(kind):
        return NOT_APPROVED
    if not read.sure:
        return UNSURE
    hours = lead_letters_cfg.FRESH_HOURS
    if not tail and reply.created_at < now - timedelta(hours=hours):
        return STALE.format(hours=hours)
    return None


async def _thread_held(
    session: AsyncSession, reply: ReplyModel, kind: lead_park.Kind
) -> str | None:
    """Почему письмо вида `kind` не ставится по переписке. `None` — ставится. После уточнения —
    ничего: следующий ответ — человеку. Письмо вида одно на переписку: снятый таймер заново не
    ставится, а после таймера уточнение — можно. Раньше ждёт человека другой ответ — тоже ничего:
    диалог решает человек."""
    had = await lead_park.had(session, reply.thread_id)
    if lead_park.Kind.CLARIFY in had:
        return CLARIFIED
    if kind in had:
        return TIMED
    if await lead_park.earlier_waiting(session, reply):
        return EARLIER
    talk = await talk_of(session, reply.id)
    if talk is None:
        return NOT_ADVERTISER
    return await lead_letter_held.held(session, talk)


async def letter_for(
    session: AsyncSession, reply: ReplyModel, read: Read, now: datetime, *, tail: bool = False
) -> tuple[lead_park.Kind | None, str | None]:
    """Какое письмо встанет по ответу — или почему нет (`None`, `None` — вид к письму не ведёт).
    Только чтение: ставит `_park`, а хвост — команда `outreach lead-letters`."""
    kind = PARKS.get(read.kind) if read.kind is not None else None
    if kind is None:
        return None, None
    why = _gate(kind, read, reply, now, tail=tail) or await _thread_held(session, reply, kind)
    return (None, why) if why is not None else (kind, None)


async def _park(
    session: AsyncSession, reply: ReplyModel, read: Read, now: datetime
) -> tuple[str | None, str | None]:
    """Лид — письму системы, если вид ответа к нему ведёт: вид письма словом строки — или почему не
    припаркован (`None`, `None` — вид к письму не ведёт)."""
    kind, why = await letter_for(session, reply, read, now)
    if kind is not None:
        why = await _parked(session, reply, kind, now)
    if why is not None:
        wanted = PARKS.get(read.kind) if read.kind is not None else None
        logger.info("вид ответа: ответ №%s — лид не паркую (%s): %s", reply.id, wanted, why)
        return None, why
    if kind is None:
        return None, None
    logger.info("вид ответа: ответ №%s — лид припаркован: %s", reply.id, kind.value)
    return kind.value, None


async def _parked(
    session: AsyncSession, reply: ReplyModel, kind: lead_park.Kind, now: datetime
) -> str | None:
    """Припарковать (`lead_park.park`). `None` — припаркован; ответ успели решить — почему."""
    try:
        await lead_park.park(session, reply, kind, now=now)
    except LeadError as exc:
        logger.info("вид ответа: ответ №%s — решили, пока модель читала: %s", reply.id, exc)
        return str(exc)
    return None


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
    letter, letter_held = await _park(session, reply, read, now)
    passed.held += int(held is not None)
    passed.refused += int(refused)
    passed.parked += int(letter is not None)
    reply.model_parse = {
        "stage": SNAPSHOT_STAGE,
        **read.snapshot,
        "trouble": read.trouble,
        "refused": refused,
        "held": held,
        "letter": letter,
        "letter_held": letter_held,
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
            # Откатывать нечего: отказ и парковка — до записи снимка, резерв пишет свой сеанс учёта.
            passed.stopped = str(exc)
            logger.warning("вид ответа: стоп на потолке расхода модели — %s", exc)
            break
    return passed
