"""Хто це і що йому можна — незалежно від того, звідки він натиснув.

Кнопки на картці однакові в групі й у приватному діалозі, а от джерело
прав різне: у групі це роль чату, у приваті — роль людини. Без спільного
місця кожен обробник вирішував би це сам, і половина з них рано чи пізно
перевіряла б не те.

Повертаємо ту саму пару рядків, що й раніше — "SUPPORT" або "OPERATOR", —
щоб решта коду не помітила різниці.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import ChatRole, StaffRole
from fxcore.models.chat import TgChat
from fxcore.repositories import staff as staff_repo

# Адміністратор працює як сапорт: окремого набору дій у нього немає, а
# бачити дошку він має — інакше не зможе перевірити, що видав права
# правильно.
#
# Казначей і керівник теж бачать дошку сапортів. Свій інтерфейс у них
# буде окремо, а поки головне — щоб виклик «Проблема» можна було не лише
# отримати, а й відкрити задачу, про яку йдеться. Дошка операторів їм
# зараз не потрібна: там своя механіка видачі.
_STAFF_BOARD = {
    StaffRole.SUPPORT: "SUPPORT",
    StaffRole.OPERATOR: "OPERATOR",
    StaffRole.TREASURER: "SUPPORT",
    StaffRole.BOSS: "SUPPORT",
    StaffRole.ADMIN: "SUPPORT",
}


async def board_of(session: AsyncSession, chat_id: int,
                   user_id: int | None) -> str | None:
    """З якою дошкою людина зараз працює. None — прав немає.

    Спершу дивимось на чат: якщо це група-дошка, права дає присутність
    у ній. Так було з самого початку, і поки групові дошки живі, ламати
    це не можна.

    Далі — на людину. У приватному діалозі роль чату завжди CLIENT, і
    єдине джерело прав тут — те, що видав адміністратор.
    """
    chat = (await session.execute(
        select(TgChat).where(TgChat.tg_chat_id == chat_id)
    )).scalar_one_or_none()

    if chat is not None:
        if chat.role is ChatRole.SUPPORT:
            return "SUPPORT"
        if chat.role is ChatRole.OPERATOR:
            return "OPERATOR"

    if user_id is None:
        return None
    # Робоча роль, а не справжня: адміністратор, який зараз дивиться
    # очима оператора, має отримувати операторські кнопки, інакше
    # перевірити операторський шлях неможливо.
    return _STAFF_BOARD.get(await staff_repo.acting_of(session, user_id))
