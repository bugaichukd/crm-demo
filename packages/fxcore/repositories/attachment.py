"""Доступ до вкладень (чеків)."""

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.models.attachment import Attachment


async def count_previous(session: AsyncSession, sha256: str) -> int:
    """Скільки разів цей файл уже з'являвся в системі (по всіх чатах)."""
    res = await session.execute(
        select(func.count()).select_from(Attachment).where(Attachment.sha256 == sha256)
    )
    return int(res.scalar_one())


async def create(
    session: AsyncSession,
    *,
    chat_id: int,
    storage_key: str,
    mime_type: str,
    size_bytes: int,
    sha256: str,
    message_id: int | None = None,
    width: int | None = None,
    height: int | None = None,
    exif: dict | None = None,
) -> tuple[Attachment | None, int]:
    """Створює вкладення. Повертає (запис, seen_count).

    seen_count == 1 — файл бачимо вперше.
    seen_count >= 2 — той самий чек уже надсилали раніше. Байти в MinIO
    не дублюються (ключ будується з sha), але рядок потрібен: він фіксує
    ФАКТ повторного надсилання, і саме на цьому будується детект шахрайства.

    None у першому елементі — повторна доставка того самого апдейту Telegram.
    """
    seen = await count_previous(session, sha256) + 1

    stmt = (
        insert(Attachment)
        .values(
            chat_id=chat_id,
            message_id=message_id,
            storage_key=storage_key,
            mime_type=mime_type,
            size_bytes=size_bytes,
            sha256=sha256,
            width=width,
            height=height,
            exif=exif or {},
            seen_count=seen,
        )
        .on_conflict_do_nothing(constraint="uq_attachment_message")
        .returning(Attachment)
    )
    res = await session.execute(stmt)
    return res.scalar_one_or_none(), seen


async def find_by_sha(
    session: AsyncSession, sha256: str, exclude_id: int | None = None
) -> list[Attachment]:
    """Усі попередні появи цього файлу — з якими угодами й чатами пов'язані."""
    q = select(Attachment).where(Attachment.sha256 == sha256)
    if exclude_id is not None:
        q = q.where(Attachment.id != exclude_id)
    res = await session.execute(q.order_by(Attachment.created_at))
    return list(res.scalars())


async def duplicates_report(session: AsyncSession) -> list[dict]:
    """Зведення повторів для звіту етапу 1."""
    res = await session.execute(
        select(
            Attachment.sha256,
            func.count().label("times"),
            func.array_agg(Attachment.id).label("ids"),
            func.min(Attachment.created_at).label("first_at"),
            func.max(Attachment.created_at).label("last_at"),
        )
        .group_by(Attachment.sha256)
        .having(func.count() > 1)
    )
    return [dict(r._mapping) for r in res]
