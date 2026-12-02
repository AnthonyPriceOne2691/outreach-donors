"""Проход писем лиду рекламодателя без человека — проводка (`workers/lead_letter_jobs.py`, 02.12.2026).

Проверяется: оба рубильника выключены — ни базы, ни почты, и цикл разбора не грузит даже модуль
прохода; строк, которые ведут лида, нет — почты проход не собирает; строки есть — проход идёт своей
сессией, итог — строкой журнала, движок закрывается. Проход работает в транзакции теста, минута
прохода — понедельник, день; правила прохода — в `tests/test_lead_letter_send.py`.
"""

from __future__ import annotations

import logging
from datetime import datetime, tzinfo

import pytest
from backend.config import lead_letters as lead_letters_cfg
from backend.features.replies.lead_park import Kind
from backend.workers import lead_letter_jobs, reaper
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.test_lead_letter_send import LATER, legal, parked
from tests.test_lead_redirect import Recording

__all__ = ["legal"]  # фикстура письма — отсюда её видит pytest


class _Engine:
    """Движок прохода: в тесте его заменяет соединение теста, проверяется только закрытие."""

    def __init__(self) -> None:
        self.disposed = False

    async def dispose(self) -> None:
        self.disposed = True


class _Frozen(datetime):
    """Минута прохода — понедельник, день: окно получателя открыто."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
        return LATER


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch, session: AsyncSession) -> _Engine:
    """Своя сессия прохода — на соединении теста; минута прохода — `LATER`."""
    stub = _Engine()
    monkeypatch.setattr(lead_letter_jobs, "create_async_engine", lambda _dsn: stub)
    monkeypatch.setattr(
        lead_letter_jobs,
        "async_sessionmaker",
        lambda _engine, **_kw: async_sessionmaker(bind=session.bind, expire_on_commit=False),
    )
    monkeypatch.setattr(lead_letter_jobs, "datetime", _Frozen)
    return stub


def _mail(monkeypatch: pytest.MonkeyPatch) -> list[Recording]:
    """Почта прохода — с записью; в списке — каждая собранная."""
    built: list[Recording] = []

    def build() -> Recording:
        transport = Recording()
        built.append(transport)
        return transport

    monkeypatch.setattr(lead_letter_jobs, "Transports", build)
    return built


async def test_switched_off_passes_touch_neither_the_base_nor_the_mail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lead_letters_cfg, "CLARIFY_ENABLED", False)
    monkeypatch.setattr(lead_letters_cfg, "REMINDER_ENABLED", False)

    def no_base(_dsn: str) -> None:
        raise AssertionError("проход при выключенных рубильниках пошёл в базу")

    def no_pass() -> None:
        raise AssertionError("цикл разбора пошёл в проход при выключенных рубильниках")

    monkeypatch.setattr(lead_letter_jobs, "create_async_engine", no_base)
    built = _mail(monkeypatch)

    await lead_letter_jobs.run_pass()
    monkeypatch.setattr(lead_letter_jobs, "run_pass", no_pass)
    await reaper.lead_letters()

    assert built == []


async def test_without_rows_no_mail_is_built(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lead_letters_cfg, "CLARIFY_ENABLED", True)
    built = _mail(monkeypatch)

    await lead_letter_jobs.run_pass()

    assert built == []
    assert engine.disposed is True


@pytest.mark.usefixtures("legal")
async def test_rows_go_through_the_pass_and_the_result_is_logged(
    engine: _Engine,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await parked(session, Kind.CLARIFY)
    built = _mail(monkeypatch)

    with caplog.at_level(logging.INFO, logger=lead_letter_jobs.__name__):
        await lead_letter_jobs.run_pass()

    [mail] = built
    assert len(mail.seen) == 1
    said = "письма лиду: заведено 1, ушло 1, снято 0, остановлено 0, истекло 0"
    assert said in caplog.text
    assert engine.disposed is True
