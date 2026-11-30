"""Співробітники: хто вони й що їм можна.

Дві різні речі в одній таблиці, і це навмисно.

**Хто свій.** Потрібно фільтру розпізнавання: у клієнтському чаті пишуть
не тільки клієнти, і повідомлення сапорта не має ставати заявкою. Тут
список поповнюється сам — написав на дошці, значить свій.

**Що можна.** Відколи робота переїхала в приватні діалоги, роль стала
властивістю людини. Тут навпаки: за замовчуванням не можна нічого, і
доступ видає адміністратор. Приватний діалог відкриває будь-хто, і сам
факт того, що людина знайшла бота, прав їй не дає.
"""

import time

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.logging import get_logger
from fxcore.enums import StaffRole
from fxcore.models.staff import TgStaff
from fxcore.models.state import StaffState

log = get_logger("staff")

CACHE_TTL = 60.0
_cache: set[int] | None = None
_cached_at: float = 0.0


def invalidate() -> None:
    global _cache, _cached_at
    _cache, _cached_at = None, 0.0


async def remember(session: AsyncSession, tg_user_id: int,
                   name: str | None, chat_id: int) -> bool:
    """Записати людину як свою. True — якщо побачили вперше."""
    stmt = (
        insert(TgStaff)
        .values(tg_user_id=tg_user_id, name=name, seen_in_chat_id=chat_id)
        .on_conflict_do_nothing(index_elements=[TgStaff.tg_user_id])
        .returning(TgStaff.tg_user_id)
    )
    added = (await session.execute(stmt)).scalar_one_or_none() is not None
    if added:
        invalidate()
        log.info("staff.registered", tg_user_id=tg_user_id, name=name, chat=chat_id)
    return added


async def act_as_client(session: AsyncSession, tg_user_id: int,
                        value: bool) -> TgStaff | None:
    """Увімкнути або вимкнути режим перевірки.

    Раніше тут було видалення рядка. Поки роль була властивістю чату,
    воно нічого не коштувало; відколи роль у людини — те саме видалення
    забирало доступ назавжди, причому в команди, зробленої для тесту.
    """
    row = await session.get(TgStaff, tg_user_id)
    if row is None:
        return None
    row.acts_as_client = value
    invalidate()
    log.info("staff.act_as_client", tg_user_id=tg_user_id, value=value)
    return row


async def ids(session: AsyncSession) -> set[int]:
    """Множина tg_user_id співробітників. Читається на кожне вікно, тому кеш."""
    global _cache, _cached_at
    if _cache is not None and (time.monotonic() - _cached_at) < CACHE_TTL:
        return _cache
    # Хто зараз рахується своїм. Той, хто ввімкнув режим перевірки,
    # тимчасово випадає: його повідомлення мають ставати заявками, інакше
    # перевірити розпізнавання від імені клієнта нічим.
    res = await session.execute(
        select(TgStaff.tg_user_id).where(TgStaff.acts_as_client.is_(False))
    )
    _cache = set(res.scalars())
    _cached_at = time.monotonic()
    return _cache


async def all_rows(session: AsyncSession) -> list[TgStaff]:
    res = await session.execute(select(TgStaff).order_by(TgStaff.created_at))
    return list(res.scalars())


# ── Ролі ─────────────────────────────────────────────────────────────────

async def get(session: AsyncSession, tg_user_id: int) -> TgStaff | None:
    return await session.get(TgStaff, tg_user_id)


async def ensure(session: AsyncSession, tg_user_id: int,
                 name: str | None) -> TgStaff:
    """Рядок людини, створюючи за потреби. Роль лишається NONE."""
    row = await session.get(TgStaff, tg_user_id)
    if row is None:
        row = TgStaff(tg_user_id=tg_user_id, name=name)
        session.add(row)
        await session.flush()
        invalidate()
        log.info("staff.seen_first_time", tg_user_id=tg_user_id, name=name)
    elif name and row.name != name:
        row.name = name
    return row


async def role_of(session: AsyncSession, tg_user_id: int) -> StaffRole:
    """Справжня роль. Нею вирішуються права — і тільки вони."""
    row = await session.get(TgStaff, tg_user_id)
    return row.role if row else StaffRole.NONE


async def acting_of(session: AsyncSession, tg_user_id: int) -> StaffRole:
    """Роль, у якій людина зараз працює. Нею вирішується, що показати."""
    row = await session.get(TgStaff, tg_user_id)
    return row.acting if row else StaffRole.NONE


async def set_role(session: AsyncSession, tg_user_id: int, role: StaffRole,
                   *, by: int | None = None) -> TgStaff | None:
    row = await session.get(TgStaff, tg_user_id)
    if row is None:
        return None
    row.role = role
    row.approved_by = by
    # Нова роль скасовує режим перегляду: інакше людина отримала б права
    # оператора й далі бачила б дошку сапорта, бо колись натиснула /fx_as.
    row.view_as = None
    log.warning("staff.role_set", tg_user_id=tg_user_id, role=role.value, by=by)
    return row


async def set_view_as(session: AsyncSession, tg_user_id: int,
                      role: StaffRole | None) -> TgStaff | None:
    """Подивитись очима іншої ролі. None — повернутись до своєї."""
    row = await session.get(TgStaff, tg_user_id)
    if row is None:
        return None
    row.view_as = role
    log.warning("staff.view_as", tg_user_id=tg_user_id,
                role=role.value if role else None, real=row.role.value)
    return row


async def admins(session: AsyncSession) -> list[TgStaff]:
    res = await session.execute(
        select(TgStaff).where(TgStaff.role == StaffRole.ADMIN)
    )
    return list(res.scalars())


async def with_role(session: AsyncSession, role: StaffRole) -> list[TgStaff]:
    res = await session.execute(
        select(TgStaff).where(TgStaff.role == role).order_by(TgStaff.created_at)
    )
    return list(res.scalars())


async def acting_as(session: AsyncSession, role: StaffRole) -> list[TgStaff]:
    """Усі, хто зараз працює в цій ролі — разом із тими, хто дивиться
    її очима (view_as).

    Кликати по ходу операції треба саме їх. Адміністратор, який увімкнув
    собі вигляд сапорта, працює як сапорт, але за with_role його не
    видно — і передача ходу йому не приходила взагалі.
    """
    return [s for s in await all_rows(session) if s.acting is role]


async def watching_deal(session: AsyncSession, deal_id: int) -> list[TgStaff]:
    """У кого зараз відкрита картка цієї заявки.

    Потрібно, коли заявка зникає: картка в чаті лишилась би з кнопками,
    які ведуть у порожнечу, і людина дізналась би про видалення лише
    натиснувши одну з них.
    """
    res = await session.execute(
        select(TgStaff).where(TgStaff.card_deal_id == deal_id)
    )
    return list(res.scalars())


async def has_admin(session: AsyncSession) -> bool:
    res = await session.execute(
        select(TgStaff.tg_user_id).where(TgStaff.role == StaffRole.ADMIN).limit(1)
    )
    return res.scalar_one_or_none() is not None


# ── Стан діалогу ─────────────────────────────────────────────────────────

async def set_state(session: AsyncSession, tg_user_id: int, kind: str, *,
                    deal_id: int | None = None, field: str | None = None,
                    prompt_msg_id: int | None = None) -> None:
    """Запам'ятати, чого чекаємо. Одне питання на людину — попереднє
    затирається: два відкритих питання людина все одно не втримає в голові."""
    row = await session.get(StaffState, tg_user_id)
    if row is None:
        row = StaffState(tg_user_id=tg_user_id, kind=kind)
        session.add(row)
    row.kind = kind
    row.deal_id = deal_id
    row.field = field
    row.prompt_msg_id = prompt_msg_id


async def get_state(session: AsyncSession, tg_user_id: int) -> StaffState | None:
    return await session.get(StaffState, tg_user_id)


async def clear_state(session: AsyncSession, tg_user_id: int) -> None:
    row = await session.get(StaffState, tg_user_id)
    if row is not None:
        await session.delete(row)
