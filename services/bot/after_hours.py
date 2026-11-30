"""Відповідь клієнту в неробочий час (26.11).

Будні з 21:00 до 09:00 і вихідні (з п'ятниці 21:00 до понеділка 09:00),
час за поясом BUSINESS_TZ (за замовчуванням Київ). Клієнт, який пише в цей час у свою групу, один раз
отримує коротку відповідь, коли ми відповімо. Один раз на неробочий
проміжок і на чат: на кожне повідомлення відповідати означало б спам.

Мова відповіді береться з повідомлення: є українські літери, значить
українською, інакше російською.

Заявки при цьому створюються як завжди: команда побачить їх зранку.
"""

from __future__ import annotations

import os
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from fxcore.logging import get_logger

log = get_logger("bot.after_hours")

TZ = ZoneInfo(os.environ.get("BUSINESS_TZ") or "Europe/Kyiv")
OPEN = time(9, 0)
CLOSE = time(21, 0)
SENT = "_after_hours_sent"

_UA = set("іїєґІЇЄҐ")


def is_open(now: datetime) -> bool:
    """Робочий час: будні 09:00–21:00 у поясі BUSINESS_TZ."""
    now = now.astimezone(TZ)
    return now.weekday() < 5 and OPEN <= now.time() < CLOSE


def next_open(now: datetime) -> datetime:
    """Коли починається найближчий робочий час."""
    now = now.astimezone(TZ)
    day = now.date()
    if now.time() >= OPEN:
        day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return datetime.combine(day, OPEN, tzinfo=TZ)


def language(text: str | None) -> str:
    return "uk" if any(ch in _UA for ch in (text or "")) else "ru"


def reply_text(now: datetime, lang: str) -> str:
    now = now.astimezone(TZ)
    opens = next_open(now)
    if opens.weekday() == 0 and now.weekday() >= 4 and opens.date() != now.date():
        when = {"ru": "в понедельник", "uk": "в понеділок"}[lang]
    elif opens.date() == now.date():
        when = {"ru": "сегодня", "uk": "сьогодні"}[lang]
    elif opens.date() == now.date() + timedelta(days=1):
        when = {"ru": "завтра", "uk": "завтра"}[lang]
    else:
        when = {"ru": "в понедельник", "uk": "в понеділок"}[lang]
    if lang == "uk":
        return (f"Дякуємо, повідомлення отримали. Зараз неробочий час, "
                f"відповімо {when} з 9:00.")
    return (f"Спасибо, сообщение получили. Сейчас нерабочее время, "
            f"ответим {when} с 9:00.")


async def maybe_reply(message, session, db_chat, *, from_staff: bool) -> bool:
    """Відповісти клієнту, якщо зараз неробочий час і в цьому проміжку
    ще не відповідали. Повертає True, якщо відповідь пішла."""
    from fxcore.enums import ChatRole

    if from_staff or db_chat.role is not ChatRole.CLIENT or not db_chat.is_enabled:
        return False
    now = message.date or datetime.now(TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("UTC"))
    if is_open(now):
        return False

    key = next_open(now).isoformat()
    data = dict(db_chat.settings or {})
    if data.get(SENT) == key:
        return False

    lang = language(message.text or message.caption)
    try:
        await message.reply(reply_text(now, lang))
    except Exception as exc:  # noqa: BLE001
        log.warning("after_hours.send_failed", chat=db_chat.tg_chat_id,
                    error=f"{type(exc).__name__}: {exc}")
        return False
    data[SENT] = key
    db_chat.settings = data
    await session.commit()
    log.info("after_hours.replied", chat=db_chat.tg_chat_id, lang=lang,
             until=key)
    return True
