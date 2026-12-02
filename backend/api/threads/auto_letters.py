"""Карточки писем диалога, которые уходят без человека (02.12.2026): переадресация.

Своим модулем: `schemas.py` у потолка длины. Имя — и из `schemas.py`, как до переезда.
"""

from __future__ import annotations

from pydantic import BaseModel

from backend.features.replies.redirect_shown import Kind as RedirectKind
from backend.features.replies.redirect_shown import Shown


class RedirectCard(BaseModel):
    """Переадресация в диалоге рекламодателя (`replies/redirect_shown.py`, 16.11.2026): ответ
    назвал другой адрес — что решено и что с письмом на него. Слова — сервера, экран показывает
    их как есть: «Переслали на partners@… по ответу 16.11.2026 — ждём ответа нового адресата»."""

    #: `checking` — проверяем ответ; `waiting` — письмо ждёт отправки; `sent` — переслали;
    #: `bounced` — письмо не дошло; `stopped` — снято; `refused` — не пересылаем (почему — в словах).
    state: RedirectKind
    words: str
    #: Адрес из ответа, дословно. Пусто — ещё не выбран.
    address: str | None = None
    #: Ответ, который назвал адрес.
    reply_id: int
    #: Письмо на этот адрес — оно же в ленте переписки. Пусто — письма нет.
    letter_id: int | None = None
    #: Пометка: адрес не на домене рекламодателя (партнёрская программа на своём).
    note: str | None = None

    @classmethod
    def of(cls, shown: Shown | None) -> RedirectCard | None:
        if shown is None:
            return None
        return cls(
            state=shown.state,
            words=shown.words,
            address=shown.address,
            reply_id=shown.reply_id,
            letter_id=shown.letter_id,
            note=shown.note,
        )
