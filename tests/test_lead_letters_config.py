"""Настройки писем лиду рекламодателя без человека (`config/lead_letters.py`, 02.12.2026).

Оба рубильника выключены по умолчанию — их включают после согласования текстов писем, — и образец
`.env.example`, из которого собирают `.env` развёртывания, даёт те же значения. Опечатка в значении
не роняет процессы, которые грузят настройку (`_base.spared`): рубильник — «выключен», число —
умолчание, имя переменной — в непрочитанных, и при старте — громкая строка журнала.

Импорт — в подпроцессе и в каталоге без `.env`: в этом процессе конфиг уже загружен с настройками
теста.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from backend.config import lead_letters

ROOT = Path(__file__).resolve().parents[1]

#: Переменная окружения → имя значения в модуле и его умолчание.
SETTINGS: dict[str, tuple[str, Any]] = {
    "OUTREACH_ADVERTISER_CLARIFY": ("CLARIFY_ENABLED", False),
    "OUTREACH_ADVERTISER_REMINDER": ("REMINDER_ENABLED", False),
    "OUTREACH_LEAD_TIMER_DAYS": ("TIMER_DAYS", 7),
    "OUTREACH_LEAD_REMINDER_WAIT_DAYS": ("REMINDER_WAIT_DAYS", 7),
    "OUTREACH_LEAD_LETTER_FRESH_HOURS": ("FRESH_HOURS", 48),
    "OUTREACH_LEAD_LETTER_PASS_SEC": ("PASS_SEC", 60),
    "OUTREACH_LEAD_LETTER_BATCH": ("BATCH", 20),
}
DEFAULTS = dict(SETTINGS.values())

PROBE = """
import json, sys
from backend.config import lead_letters as c
names = json.loads(sys.argv[1])
print(json.dumps({"values": {n: getattr(c, n) for n in names}, "unread": sorted(c._unread)}))
"""


def _read(settings: dict[str, str], where: Path) -> tuple[dict[str, Any], str]:
    """Что модуль прочёл при этих переменных — значения и непрочитанные — и журнал старта."""
    env = {name: value for name, value in os.environ.items() if name not in SETTINGS}
    done = subprocess.run(
        [sys.executable, "-c", PROBE, json.dumps(sorted(DEFAULTS))],
        cwd=where,
        env={**env, **settings, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    found: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return found, done.stderr


def _sample() -> dict[str, str]:
    """Эти настройки в образце `.env.example`."""
    found = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name in SETTINGS:
            found[name] = value
    return found


def test_both_switches_are_off_by_default_and_the_sample_says_the_same(tmp_path: Path) -> None:
    sample = _sample()

    assert set(sample) == set(SETTINGS), "образец называет не все настройки"
    for settings in ({}, sample):
        found, _ = _read(settings, tmp_path)
        assert found == {"values": DEFAULTS, "unread": []}


def test_the_switches_are_off_in_the_settings_themselves() -> None:
    """Выключены умолчанием поля, а не только образцом: без строки в `.env` письма не идут."""
    fields = lead_letters._LeadLetters.model_fields

    assert (fields["clarify_enabled"].default, fields["reminder_enabled"].default) == (False, False)


def test_set_values_are_read(tmp_path: Path) -> None:
    settings = {
        "OUTREACH_ADVERTISER_CLARIFY": "true",
        "OUTREACH_ADVERTISER_REMINDER": "true",
        "OUTREACH_LEAD_TIMER_DAYS": "10",
        "OUTREACH_LEAD_REMINDER_WAIT_DAYS": "3",
        "OUTREACH_LEAD_LETTER_FRESH_HOURS": "24",
        "OUTREACH_LEAD_LETTER_PASS_SEC": "300",
        "OUTREACH_LEAD_LETTER_BATCH": "5",
    }

    found, _ = _read(settings, tmp_path)

    assert found["unread"] == []
    assert found["values"] == {
        "CLARIFY_ENABLED": True,
        "REMINDER_ENABLED": True,
        "TIMER_DAYS": 10,
        "REMINDER_WAIT_DAYS": 3,
        "FRESH_HOURS": 24,
        "PASS_SEC": 300,
        "BATCH": 5,
    }


@pytest.mark.parametrize(
    "settings",
    [
        {"OUTREACH_ADVERTISER_CLARIFY": "да", "OUTREACH_ADVERTISER_REMINDER": "вкл"},
        {"OUTREACH_LEAD_TIMER_DAYS": "0", "OUTREACH_LEAD_REMINDER_WAIT_DAYS": "61"},
        {
            "OUTREACH_LEAD_LETTER_FRESH_HOURS": "721",
            "OUTREACH_LEAD_LETTER_PASS_SEC": "5",
            "OUTREACH_LEAD_LETTER_BATCH": "много",
        },
    ],
    ids=["опечатка в рубильниках", "сроки вне границ", "свежесть и проход"],
)
def test_a_typo_takes_the_safe_value_and_is_named_at_start(
    settings: dict[str, str], tmp_path: Path
) -> None:
    """С опечаткой в рубильнике письмо выключено, а не включено: включение — решение, а не
    случайность значения."""
    on = dict.fromkeys(("OUTREACH_ADVERTISER_CLARIFY", "OUTREACH_ADVERTISER_REMINDER"), "true")

    found, said = _read(on | settings, tmp_path)

    assert found["unread"] == sorted(settings)
    for name, typo in settings.items():
        const, default = SETTINGS[name]
        assert found["values"][const] == default
        assert f"НАСТРОЙКА НЕ ПРОЧИТАНА — {name}: в ней «{typo}»" in said
