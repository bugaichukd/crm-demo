"""Доступ до чатів. Уся робота з SQL по tg_chats — тільки тут."""

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import ChatRole
from fxcore.models.chat import TgChat


async def get_by_tg_id(session: AsyncSession, tg_chat_id: int) -> TgChat | None:
    res = await session.execute(select(TgChat).where(TgChat.tg_chat_id == tg_chat_id))
    return res.scalar_one_or_none()


async def upsert(
    session: AsyncSession,
    tg_chat_id: int,
    title: str,
    chat_type: str,
) -> TgChat:
    """Реєструє чат при першій появі.

    Групи вмикаються одразу. Спершу було навпаки — новий чат лишався
    вимкненим до ручного /fx_on, як захист від випадкового додавання бота
    не туди. При двох тестових чатах це коштувало нічого; при тридцяти
    реальних це тридцять пар команд, які хтось забуде виконати, і задачі
    з того чату просто не з'являться — мовчки.

    Захист лишився, але дешевший: про появу бота в новому чаті на дошку
    сапортів приходить повідомлення (див. handlers/membership.py), тож
    зайвий чат видно одразу й вимикається одним /fx_off.

    Приватні діалоги не вмикаємо: там бот відповідає на команди, але
    заявок із особистого листування не буває.
    """
    enable = chat_type in ("group", "supergroup")

    # Група сторожа сайтів — не клієнтський чат. Без цього рядка вона
    # вмикається як усі інші, і бот починає збирати заявки з власних же
    # повідомлень про падіння: «Сайт не отвечает» цілком схоже на запит.
    from fxcore.config import settings
    if settings.sites_chat_id and tg_chat_id == settings.sites_chat_id:
        enable = False
    stmt = (
        insert(TgChat)
        .values(tg_chat_id=tg_chat_id, title=title, chat_type=chat_type,
                is_enabled=enable)
        .on_conflict_do_update(
            index_elements=[TgChat.tg_chat_id],
            # is_enabled при оновленні не чіпаємо: якщо чат вимкнули
            # руками, наступне повідомлення не має його вмикати назад.
            set_={"title": title, "chat_type": chat_type},
        )
        .returning(TgChat)
    )
    res = await session.execute(stmt)
    return res.scalar_one()


async def set_enabled(session: AsyncSession, tg_chat_id: int, enabled: bool) -> bool:
    res = await session.execute(
        update(TgChat)
        .where(TgChat.tg_chat_id == tg_chat_id)
        .values(is_enabled=enabled)
        .returning(TgChat.id)
    )
    return res.scalar_one_or_none() is not None


async def touch_last_message(session: AsyncSession, chat_id: int, when) -> None:
    await session.execute(
        update(TgChat).where(TgChat.id == chat_id).values(last_message_at=when)
    )


async def list_all(session: AsyncSession) -> list[TgChat]:
    res = await session.execute(select(TgChat).order_by(TgChat.title))
    return list(res.scalars())


async def migrate_id(session: AsyncSession, old_id: int, new_id: int) -> bool:
    """Перенести чат на новий telegram-id після перетворення в супергрупу.

    Telegram міняє ідентифікатор групи при підвищенні до супергрупи. Якщо
    цього не обробити, бот вважатиме супергрупу новим чатом: роль, дозвіл
    на збір і зв'язок із задачами лишаться на порожньому старому рядку,
    а нові повідомлення підуть у нікуди.

    Рядок із новим id міг уже з'явитись — його створює реєстрація чату при
    першому ж повідомленні. Тоді прибираємо порожній новий і переносимо
    старий: у ньому вся історія.
    """
    # Налаштування нового рядка зберігаємо, а не затираємо старими.
    #
    # Тут була гонка, яка коштувала операторській дошці ролі. Команда
    # /fx_role встигала призначити роль новому чату, а перенос, що йшов
    # окремим завданням, за мілісекунди по тому видаляв цей рядок і
    # ставив на його місце старий — уже позбавлений ролі. Ззовні це
    # виглядало так, ніби команда не спрацювала, хоча в лозі стояло
    # «роль призначена».
    #
    # Порядок двох подій ми не контролюємо, тому не покладаємось на нього:
    # переносимо історію зі старого рядка, а роль і дозвіл на збір беремо
    # звідти, де вони змістовні.
    fresh = await get_by_tg_id(session, new_id)
    carry: dict = {}
    if fresh is not None:
        if fresh.role is not ChatRole.CLIENT:
            carry["role"] = fresh.role
        if fresh.is_enabled:
            carry["is_enabled"] = True
        await session.delete(fresh)
        await session.flush()

    res = await session.execute(
        update(TgChat)
        .where(TgChat.tg_chat_id == old_id)
        .values(tg_chat_id=new_id, chat_type="supergroup", **carry)
        .returning(TgChat.id)
    )
    return res.scalar_one_or_none() is not None


async def set_role(session: AsyncSession, tg_chat_id: int, role: ChatRole) -> bool:
    res = await session.execute(
        update(TgChat)
        .where(TgChat.tg_chat_id == tg_chat_id)
        .values(role=role)
        .returning(TgChat.id)
    )
    return res.scalar_one_or_none() is not None


async def board(session: AsyncSession, role: ChatRole) -> TgChat | None:
    """Дошка вказаної ролі.

    Дошка передбачається одна на роль. Якщо їх випадково призначили дві,
    беремо найстаршу за id — детерміновано, і картки не почнуть стрибати
    між чатами від запуску до запуску.
    """
    res = await session.execute(
        select(TgChat)
        .where(TgChat.role == role)
        .order_by(TgChat.id)
        .limit(1)
    )
    return res.scalar_one_or_none()


async def clients(session: AsyncSession, limit: int = 12) -> list[TgChat]:
    """Клієнтські чати, найактивніші першими.

    Порядок за останнім повідомленням, а не за назвою: заявку заводять
    у чаті, де щойно розмовляли, і він майже завжди в перших трьох.
    """
    res = await session.execute(
        select(TgChat)
        .where(TgChat.role == ChatRole.CLIENT, TgChat.is_enabled.is_(True))
        .order_by(TgChat.last_message_at.desc().nullslast())
        .limit(limit)
    )
    return list(res.scalars())


async def boards(session: AsyncSession, role: ChatRole) -> list[TgChat]:
    """Усі чати ролі — потрібно, щоб попередити про дубль призначення."""
    res = await session.execute(
        select(TgChat).where(TgChat.role == role).order_by(TgChat.id)
    )
    return list(res.scalars())
