"""Тексты писем лиду рекламодателя без человека: уточнение предложения и напоминание по таймеру.

Оба письма — без модели, неизменяемым текстом, как добивки (`template.FOLLOWUP`): переписывать в
них нечего, а уходят они в начатый разговор, где первое письмо процитировано целиком. Файлы — рядом
с остальными шаблонами (`templates/advertiser_clarify.txt`, `advertiser_reminder.txt`) и проходят
ревью кодом; разбор и проверки — те же (`template.load`): набор зон, подпись с именем и почтовым
адресом отправителя. Свой модуль, а не строки в `template.py`: тот у своего потолка длины.

**Тексты утверждены 02.12.2026** (`APPROVED`). Флаг — ворота: пока текст письма не утверждён,
лид его вида не паркуется — ждёт человека, как ждал (`replies/lead_park.py`); проверяет это тот,
кто паркует, до строки `lead_letters`, а не отправка у готового письма. Правка текста — снова на
согласование: флаг закрывается тем же ревью.
"""

from __future__ import annotations

from backend.features.letters.template import TEMPLATES, Spec, Template, ZoneKind, load

#: Утверждён ли текст письма: `clarify` — уточнение предложения, `reminder` — напоминание по
#: таймеру. `False` — текст не утверждён: лид с таким видом ответа не паркуется. Открывается правкой этой
#: строки вместе с утверждённым текстом — одним ревью.
APPROVED: dict[str, bool] = {"clarify": True, "reminder": True}

CLARIFY_PATH = TEMPLATES / "advertiser_clarify.txt"
REMINDER_PATH = TEMPLATES / "advertiser_reminder.txt"

#: Уточнение: приветствие, «первое письмо было неясным», как устроено предложение, просьба
#: с условиями, подпись. Все зоны неизменяемые — модель сюда не зовут.
CLARIFY = Spec(
    zones=dict.fromkeys(("greeting", "clarify", "offer", "ask", "signature"), ZoneKind.FIXED),
    corridor=False,
)

#: Напоминание: приветствие, «проверяю, как дела», просьба, подпись — как у добивки, и тоже
#: целиком неизменяемое.
REMINDER = Spec(
    zones=dict.fromkeys(("greeting", "reminder", "ask", "signature"), ZoneKind.FIXED),
    corridor=False,
)


def clarify() -> Template:
    """Текст уточнения предложения — файлом, а не у рассылки: письмо одно на всех лидов."""
    return load(CLARIFY_PATH, CLARIFY)


def reminder() -> Template:
    """Текст напоминания по таймеру — файлом, как и уточнение."""
    return load(REMINDER_PATH, REMINDER)
