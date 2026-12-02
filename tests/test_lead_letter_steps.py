"""Шаги писем лиду рекламодателя без человека: уточнение предложения и напоминание по таймеру.

Оба вне цепочки, как письмо на адрес из ответа (`chain.REDIRECT_STEP`): добивок после них нет,
уходят они только своим проходом, с ящика переписки, и первыми письмами дня не считаются. Номера —
от диапазона нашего ответа, поэтому каждое место, где шаг назван словами, обязано назвать их тем,
что они есть, а не «ответом в переписке»: вид письма (`chain.kind_of`), отказ общей очереди
(`mailbox`), исход зависшего письма (`unknown_outcome`) и лента переписки на экране — номер шага у
экрана тот же, что у сервера.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from backend.features.core.domain import MessageStatus
from backend.features.core.models.outreach import MessageModel
from backend.features.letters import mailbox, unknown_outcome
from backend.features.letters.chain import (
    ANSWER_STEP,
    CLARIFY_STEP,
    FIRST_STEP,
    MAX_STEPS,
    RECHECK_STEP,
    REDIRECT_STEP,
    REMINDER_STEP,
    due_after,
    kind_of,
)
from backend.features.outreach.repository import DAILY_STEPS

FRONT = Path(__file__).resolve().parent.parent / "frontend" / "src" / "api" / "leadLetterTypes.ts"
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
#: Шаг письма лиду → как оно названо.
LEAD_LETTERS = [(CLARIFY_STEP, "уточнение предложения"), (REMINDER_STEP, "напоминание по таймеру")]


@pytest.mark.parametrize(
    ("step", "words"),
    [
        (FIRST_STEP, "первое письмо"),
        (1, "добивка 1"),
        (MAX_STEPS - 1, f"добивка {MAX_STEPS - 1}"),
        (ANSWER_STEP, "ответ в переписке"),
        (RECHECK_STEP, "перезапрос цены"),
        (REDIRECT_STEP, "письмо на адрес из ответа"),
        *LEAD_LETTERS,
        (REMINDER_STEP + 1, "ответ в переписке"),
    ],
)
def test_every_step_is_named_by_what_the_letter_is(step: int, words: str) -> None:
    """Названный шаг сильнее диапазона ответа: письма лиду — от `ANSWER_STEP`, а ответом не
    названы."""
    assert kind_of(step) == words


def test_the_steps_are_out_of_the_chain_and_all_different() -> None:
    steps = [FIRST_STEP, ANSWER_STEP, RECHECK_STEP, REDIRECT_STEP, CLARIFY_STEP, REMINDER_STEP]

    assert len(set(steps)) == len(steps)
    assert min(CLARIFY_STEP, REMINDER_STEP) >= ANSWER_STEP


@pytest.mark.parametrize(("step", "_words"), LEAD_LETTERS)
def test_no_followup_comes_after_a_lead_letter(step: int, _words: str) -> None:
    assert due_after(NOW, step=step, days=[3, 7]) is None


def test_a_lead_letter_is_not_a_first_letter_of_the_day() -> None:
    """Дневной лимит первых писем ящика считает первое письмо, перезапрос и письмо на адрес из
    ответа — новому адресату они холодные. Письма лиду идут собеседнику, который уже ответил."""
    assert not {CLARIFY_STEP, REMINDER_STEP} & set(DAILY_STEPS)


@pytest.mark.parametrize(("step", "words"), LEAD_LETTERS)
def test_the_general_queue_names_the_own_pass_of_a_lead_letter(step: int, words: str) -> None:
    """Письмо лиду, вернувшееся в общую очередь, не уходит с любого ящика: отказ называет его путь,
    а не путь ответа из карточки."""
    said = mailbox._own_path_only(MessageModel(id=7, step=step))

    assert said.startswith(
        f"Письмо №7 — {words}: оно уходит только своим путём, проходом писем лиду"
    )
    assert "из карточки переписки" not in said


@pytest.mark.parametrize(("step", "words"), LEAD_LETTERS)
def test_a_stuck_lead_letter_returned_to_the_queue_waits_for_its_pass(
    step: int, words: str
) -> None:
    letter = unknown_outcome.StuckLetter(
        message=MessageModel(id=7, step=step),
        host="lead.example.test",
        email="team@lead.example.test",
        sender_email="outreach1@mail.example.test",
        campaign="Рекламодатели",
        since=NOW,
    )

    said = unknown_outcome._said(letter, MessageStatus.QUEUED)

    assert (letter.what, said) == (
        words,
        f"{words} не ушло и ждёт: его снова отправит проход писем лиду",
    )


@pytest.mark.parametrize(
    ("name", "step"), [("CLARIFY_STEP", CLARIFY_STEP), ("REMINDER_STEP", REMINDER_STEP)]
)
def test_the_screen_knows_the_lead_letter_steps(name: str, step: int) -> None:
    """Лента переписки называет письмо по шагу (`ThreadFeed.letterTitle`): номер у экрана — тот
    же, что у сервера."""
    found = re.search(rf"export const {name} = (\d+);", FRONT.read_text(encoding="utf-8"))

    assert found is not None
    assert int(found.group(1)) == step
