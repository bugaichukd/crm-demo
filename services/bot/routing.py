"""Куди бот надсилає що.

Раніше адресат був один і жив у .env (`OPERATOR_CHAT_ID`). Тепер їх два —
дошка сапортів і дошка операторів — і задаються вони командою `/fx_role`
у самому чаті, а не редагуванням файлу на сервері.

Причина зміни: змінити .env означає зайти по SSH і перестворити контейнер.
Замовник цього робити не буде, а групи в Telegram створюються й перестворюються
регулярно. Роль у базі знімає з нього залежність від розробника.
"""

import time

from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.config import settings
from fxcore.enums import ChatRole
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.repositories import chat as chat_repo

log = get_logger("bot.routing")

# Дошки міняють рідко, а звертаємось до них на кожну картку.
CACHE_TTL = 30.0
_cache: dict[ChatRole, tuple[float, int | None]] = {}


def invalidate() -> None:
    """Скинути кеш — після /fx_role."""
    _cache.clear()


def enabled(role: ChatRole) -> bool:
    """Чи працює групова дошка цієї ролі.

    Вимикач один на всю систему й стоїть саме тут — у місці, звідки всі
    питають адресу дошки. Вимкнена дошка означає «адреси немає», а всі
    шляхи, що ведуть у групу, вже вміють обходитись без адреси: картка
    не надсилається, список не перевидається, сторож мовчить. Гасити
    кожен із них окремо означало б знайти не всі.
    """
    want = {p.strip().upper() for p in settings.group_boards.split(",") if p.strip()}
    return role.value in want


async def board_id(session: AsyncSession, role: ChatRole) -> int | None:
    """ID чату-дошки для ролі, або None, якщо дошки немає чи вона вимкнена."""
    if not enabled(role):
        return None

    hit = _cache.get(role)
    if hit and (time.monotonic() - hit[0]) < CACHE_TTL:
        return hit[1]

    chat = await chat_repo.board(session, role)
    value = chat.tg_chat_id if chat else None

    # Перехідна сумісність: поки роль SUPPORT нікому не призначена, працюємо
    # зі старим OPERATOR_CHAT_ID. Інакше після оновлення картки просто зникли б
    # до моменту, поки хтось згадає виконати /fx_role.
    if value is None and role is ChatRole.SUPPORT and settings.operator_chat_id:
        value = settings.operator_chat_id
        log.warning(
            "routing.fallback_to_env",
            role=role.value,
            hint="виконайте /fx_role support у чаті сапортів",
        )

    _cache[role] = (time.monotonic(), value)
    return value


