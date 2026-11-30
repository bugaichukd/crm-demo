"""Збережені тексти: реквізити для зарахування й подібне.

Порядок у списку — за частотою, а не за датою. Наборів у банку
півдесятка, двома користуються щодня, рештою раз на місяць; якби меню
шикувалось за часом, щоденний опинявся б щоразу в новому місці, і рука
перестала б його знаходити. Те саме правило вже діє в реквізитах
рахунків і в платниках.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.keys import pair, who  # noqa: F401  (реекспорт)
from fxcore.models.saved_text import SavedText

PAYIN = "payin"

# Рядок під таблицею рахунка: «Payment according Sales and Purchase
# Agreement No. … dated …».
#
# Свій у КОЖНОГО платника, а не один на всіх. Це посилання на конкретний
# договір із конкретним контрагентом: номер і дата в нього свої. Спершу
# я зробив його спільним — і номер чужого договору підставлявся новому
# платникові. У документі, який читає бухгалтерія, це посилання на
# договір, якого з ним ніколи не було.
#
# У `label` — пара «наша компанія + платник», сам рядок у `body`.
# Договір підписують двоє, і той самий платник працює з кількома нашими
# компаніями: договір у кожної з ним свій. Унікальність (kind, label)
# тоді означає рівно те, що треба: один рядок на пару, а повторне
# збереження його оновлює.
INVOICE_NOTE = "inv_note"


async def for_label(session: AsyncSession, kind: str,
                    label: str) -> SavedText | None:
    """Збережений текст конкретного власника. Немає — None."""
    if not label:
        return None
    rows = await session.execute(
        select(SavedText)
        .where(SavedText.kind == kind, SavedText.label == label)
        .limit(1))
    return rows.scalar_one_or_none()


async def all_of(session: AsyncSession, kind: str,
                 limit: int = 12) -> list[SavedText]:
    rows = await session.execute(
        select(SavedText)
        .where(SavedText.kind == kind)
        .order_by(SavedText.uses.desc(), SavedText.id.desc())
        .limit(limit))
    return list(rows.scalars())


async def get(session: AsyncSession, saved_id: int) -> SavedText | None:
    return await session.get(SavedText, saved_id)


async def save(session: AsyncSession, kind: str, label: str,
               body: str) -> SavedText:
    """Запам'ятати набір. Та сама назва оновлює вміст, а не плодить двійника.

    Саме так виправляють описку: людина зберігає під тією ж назвою з
    правильною цифрою, і стара зникає. Якби тут з'являвся другий рядок,
    у меню стояли б дві однакові кнопки, і котра з них правильна — не
    видно нізвідки.
    """
    stmt = (pg_insert(SavedText)
            .values(kind=kind, label=label[:120], body=body)
            .on_conflict_do_update(
                constraint="uq_saved_text_label",
                set_={"body": body})
            .returning(SavedText))
    return (await session.execute(stmt)).scalar_one()


async def touch(session: AsyncSession, saved_id: int) -> None:
    """Відзначити використання — від цього залежить порядок у меню."""
    row = await session.get(SavedText, saved_id)
    if row is not None:
        row.uses += 1
        row.used_at = datetime.now(timezone.utc)


async def forget(session: AsyncSession, saved_id: int) -> SavedText | None:
    row = await session.get(SavedText, saved_id)
    if row is not None:
        await session.delete(row)
    return row
