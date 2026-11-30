"""Резерв расхода на вызов модели — до вызова, с расчётом после (слово владельца 28.11.2026).

Токены считаются только по телу удачного ответа (`llm.tokens_of`), и до этого модуля вызов без
такого тела не оставлял в расходе ничего: ответ потерян после отправки (таймаут чтения, обрыв),
провайдер ответил 5xx посреди работы, процесс упал посреди вызова. Провайдер мог взять за них
деньги, а дневные потолки модели (`core/llm_caps.py`) видели меньше, чем потрачено.

Теперь каждый вызов, как авторизация платежа:

- **резерв** — до HTTP-вызова строка худшего случая (`llm.worst_tokens`) своей короткой
  транзакцией: падение вызывающего её не откатит, и потолки видят вызов «в пути»;
- **расчёт** — ответ пришёл или отказ заведомо бесплатен (`llm_refusal.paid`): резерв снимается
  (`release`), счёт пишет вызывающий, как прежде, со своим прогоном и этапом; иначе резерв
  остаётся оценкой (`keep`);
- **сторож** — резерв, не закрытый к сроку (процесс упал посреди вызова, расчёт не записался),
  переводит в оценку разбор мёртвых (`core/usage_holds.expire`, `workers/reaper.py`).

Записывает ядро расхода (`core/usage.py`): общий слой ядра не знает, поэтому ядро подключается
само, когда процесс его импортирует (`attach`), — модель зовут только те, кто пишет расход.
**Нет учёта — нет вызова:** не подключено или резерв не записан — вызов не делается, и вызывающий
получает отказ словами (`Ticket.why`), а не трату мимо потолка. Сбой расчёта после вызова — строка
журнала: резерв остаётся, сторож переведёт его в оценку — ошибка в безопасную сторону.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

logger = logging.getLogger(__name__)

#: Почему вызова не будет — словами отказа (`Ticket.why`).
NO_LEDGER = "учёт расхода модели не подключён — вызов не сделан"
NOT_RESERVED = "резерв расхода модели не записан ({why}) — вызов не сделан"


@dataclass(frozen=True, slots=True)
class Hold:
    """Резерв одного вызова: метка вызова (`X-Client-Request-Id`), модель, операция расхода,
    оценка худшего случая в токенах, тема журнала и срок, после которого незакрытый резерв —
    оценка (секунд от записи)."""

    call_id: str
    model: str
    operation: str
    tokens: int
    topic: str
    deadline_sec: float


@dataclass(frozen=True, slots=True)
class Ticket:
    """Резерв записан (`hold_id`) — или почему вызова не будет (`why`, `permanent`)."""

    hold_id: int | None
    why: str = ""
    permanent: bool = False


class Ledger(Protocol):
    """Учёт резервов: ядро расхода (`core/usage_holds.LEDGER`), тест — свой, в памяти."""

    async def reserve(self, hold: Hold) -> int: ...

    async def release(self, hold_id: int) -> None: ...

    async def keep(self, hold_id: int) -> None: ...


#: Чей учёт: один на процесс (`attach`).
_ledger: list[Ledger] = []


def attach(ledger: Ledger) -> None:
    """Подключить учёт резервов: ядро расхода при импорте, тест — свой."""
    _ledger[:] = [ledger]


def detach() -> None:
    """Отключить учёт — для тестов: память процесса живёт дольше теста."""
    _ledger.clear()


def attached() -> bool:
    """Подключён ли учёт резервов."""
    return bool(_ledger)


async def reserve(hold: Hold) -> Ticket:
    """Записать резерв до вызова. Не подключено или не записалось — `Ticket` без резерва,
    и вызова не будет: трата мимо учёта хуже несделанного вызова."""
    where = {"call_id": hold.call_id, "operation": hold.operation, "tokens": hold.tokens}
    if not _ledger:
        logger.error("%s: %s", hold.topic, NO_LEDGER, extra=where)
        return Ticket(None, NO_LEDGER, permanent=True)
    try:
        return Ticket(await _ledger[0].reserve(hold))
    except Exception as exc:  # любой сбой учёта: вызова не будет, причина — словами отказа
        logger.exception("%s: резерв расхода модели не записан", hold.topic, extra=where)
        return Ticket(None, NOT_RESERVED.format(why=type(exc).__name__))


async def release(ticket: Ticket) -> None:
    """Снять резерв: ответ пришёл, и счёт пишет вызывающий, — или отказ заведомо бесплатен."""
    await _settle(ticket, keep=False)


async def keep(ticket: Ticket) -> None:
    """Оставить резерв оценкой: провайдер мог взять деньги, а счёта нет."""
    await _settle(ticket, keep=True)


async def _settle(ticket: Ticket, *, keep: bool) -> None:
    """Расчёт после вызова. Не записался — строка журнала: резерв остался, и сторож переведёт его
    в оценку (`core/usage_holds.expire`) — ошибка в безопасную сторону, а не трата мимо потолка."""
    if ticket.hold_id is None or not _ledger:
        return
    try:
        if keep:
            await _ledger[0].keep(ticket.hold_id)
        else:
            await _ledger[0].release(ticket.hold_id)
    except Exception:  # вызов модели уже кончился: резерв остался, его закроет сторож
        logger.exception(
            "резерв расхода модели №%s не закрыт (%s) — сторож переведёт его в оценку",
            ticket.hold_id,
            "оценка" if keep else "снять",
        )
