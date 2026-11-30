"""Зведення для звіту: обсяги, розподіл по годинах, якість фільтра.

Це те, що бачить замовник при здачі першого етапу — і цифри,
яких у нього зараз немає взагалі.
"""

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import DealStatus
from fxcore.models.attachment import Attachment
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from fxcore.models.message import TgMessage


async def overview(session: AsyncSession, days: int = 7) -> dict:
    cutoff = func.now() - func.make_interval(0, 0, 0, days)

    total = (await session.execute(
        select(func.count()).select_from(TgMessage).where(TgMessage.sent_at >= cutoff)
    )).scalar_one()

    noise = (await session.execute(
        select(func.count()).select_from(TgMessage)
        .where(TgMessage.sent_at >= cutoff, TgMessage.is_noise.is_(True))
    )).scalar_one()

    media = (await session.execute(
        select(func.count()).select_from(TgMessage)
        .where(TgMessage.sent_at >= cutoff, TgMessage.has_media.is_(True))
    )).scalar_one()

    chats = (await session.execute(
        select(func.count()).select_from(TgChat).where(TgChat.is_enabled.is_(True))
    )).scalar_one()

    receipts = (await session.execute(
        select(func.count()).select_from(Attachment).where(Attachment.created_at >= cutoff)
    )).scalar_one()

    dup = (await session.execute(
        select(func.count()).select_from(Attachment)
        .where(Attachment.created_at >= cutoff, Attachment.seen_count > 1)
    )).scalar_one()

    return {
        "days": days,
        "chats": chats,
        "messages": total,
        "noise": noise,
        "meaningful": total - noise,
        "noise_pct": round(noise / total * 100, 1) if total else 0.0,
        "with_media": media,
        "receipts": receipts,
        "duplicate_receipts": dup,
        "per_day": round(total / days, 1) if days else 0.0,
    }


async def deals_summary(session: AsyncSession, days: int = 7) -> dict:
    cutoff = func.now() - func.make_interval(0, 0, 0, days)
    res = await session.execute(
        select(Deal.status, func.count(), func.avg(Deal.confidence_score))
        .where(Deal.created_at >= cutoff)
        .group_by(Deal.status)
    )
    by_status: dict[str, dict] = {}
    total = 0
    for status, cnt, avg in res.all():
        key = status.value if hasattr(status, "value") else str(status)
        by_status[key] = {"count": cnt, "avg_confidence": round(float(avg or 0), 2)}
        total += cnt

    review = by_status.get(DealStatus.REQUIRES_REVIEW.value, {}).get("count", 0)
    return {
        "total": total,
        "by_status": by_status,
        "review_pct": round(review / total * 100, 1) if total else 0.0,
    }


async def by_chat(session: AsyncSession, days: int = 7) -> list[dict]:
    cutoff = func.now() - func.make_interval(0, 0, 0, days)
    res = await session.execute(
        select(
            TgChat.title,
            func.count(TgMessage.id).label("messages"),
            func.count(TgMessage.id).filter(TgMessage.is_noise.is_(False)).label("meaningful"),
            func.count(TgMessage.id).filter(TgMessage.has_media.is_(True)).label("media"),
        )
        .join(TgMessage, TgMessage.chat_id == TgChat.id)
        .where(TgMessage.sent_at >= cutoff)
        .group_by(TgChat.title)
        .order_by(func.count(TgMessage.id).desc())
    )
    return [dict(r._mapping) for r in res]


async def by_hour(session: AsyncSession, days: int = 7) -> list[tuple[int, int]]:
    """Розподіл по годинах — показує, коли насправді працює чат."""
    cutoff = func.now() - func.make_interval(0, 0, 0, days)
    res = await session.execute(
        select(
            cast(func.extract("hour", TgMessage.sent_at), Integer).label("h"),
            func.count(),
        )
        .where(TgMessage.sent_at >= cutoff, TgMessage.is_noise.is_(False))
        .group_by("h")
        .order_by("h")
    )
    return [(int(h), int(c)) for h, c in res.all()]
