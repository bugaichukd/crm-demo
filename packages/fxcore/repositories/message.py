"""Доступ до повідомлень."""

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select  # noqa: F401
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.models.message import TgMessage

_WS = re.compile(r"\s+")


def normalize(text: str | None) -> str | None:
    """Нижній регістр + згортання пробілів — для пошуку та словника сленгу."""
    if not text:
        return None
    return _WS.sub(" ", text.lower()).strip() or None


async def insert_ignore_duplicate(
    session: AsyncSession,
    *,
    chat_id: int,
    tg_message_id: int,
    sent_at: datetime,
    tg_user_id: int | None = None,
    sender_name: str | None = None,
    sender_username: str | None = None,
    text: str | None = None,
    reply_to_tg_id: int | None = None,
    thread_key: str = "main",
    media_group_id: str | None = None,
    has_media: bool = False,
    media_type: str | None = None,
    raw: dict | None = None,
) -> TgMessage | None:
    """Вставляє повідомлення. Повертає None, якщо воно вже було (ідемпотентність).

    Telegram інколи повторно доставляє апдейти — покладатися на це не можна,
    тому дедуплікація на рівні констрейнта (chat_id, tg_message_id).
    """
    stmt = (
        insert(TgMessage)
        .values(
            chat_id=chat_id,
            tg_message_id=tg_message_id,
            tg_user_id=tg_user_id,
            sender_name=sender_name,
            sender_username=sender_username,
            text=text,
            text_normalized=normalize(text),
            reply_to_tg_id=reply_to_tg_id,
            thread_key=thread_key,
            media_group_id=media_group_id,
            has_media=has_media,
            media_type=media_type,
            raw=raw or {},
            sent_at=sent_at,
        )
        .on_conflict_do_nothing(constraint="uq_tg_message")
        .returning(TgMessage)
    )
    res = await session.execute(stmt)
    return res.scalar_one_or_none()


async def resolve_thread_key(session: AsyncSession, chat_id: int,
                             reply_to_tg_id: int | None) -> str:
    """Яка гілка розмови в цього повідомлення.

    Реплай УСПАДКОВУЄ гілку того, на що відповідає, а не створює власну.
    Людина відповідає реплаєм, щоб уточнити суму чи курс — це продовження
    тієї самої угоди. Нова гілка з'являється лише тоді, коли відповідають
    на повідомлення, якого ми не бачили (наприклад, до підключення бота).
    """
    if reply_to_tg_id is None:
        return "main"

    res = await session.execute(
        select(TgMessage.thread_key).where(
            TgMessage.chat_id == chat_id,
            TgMessage.tg_message_id == reply_to_tg_id,
        )
    )
    parent = res.scalar_one_or_none()
    return parent or "main"


async def recent(session: AsyncSession, chat_id: int, limit: int = 25,
                 exclude_consumed: bool = True,
                 max_age_minutes: int | None = None) -> list[TgMessage]:
    """Останні повідомлення чату в хронологічному порядку.

    exclude_consumed — не брати ті, що вже пішли в ЗАКРИТУ угоду. Без цього
    після закриття угоди її повідомлення продовжують жити у вікні й
    підмішуються в наступну: свіжа фраза про 2000 отримує суму 12000
    зі старої розмови.

    max_age_minutes — і не брати надто старі. Той самий сюжет, але для
    угоди, яка ще відкрита: обмеження лише за кількістю не рятує, бо в
    тихому чаті двадцять п'ять реплік — це доба.
    """
    from fxcore.models.deal import Deal, DealMessage

    q = select(TgMessage).where(TgMessage.chat_id == chat_id)

    if max_age_minutes:
        edge = datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)
        q = q.where(TgMessage.sent_at >= edge)

    if exclude_consumed:
        consumed = (
            select(DealMessage.message_id)
            .join(Deal, Deal.id == DealMessage.deal_id)
            .where(Deal.status.in_(("DONE", "CANCELLED", "SPAM")))
        )
        q = q.where(TgMessage.id.notin_(consumed))

    res = await session.execute(q.order_by(TgMessage.sent_at.desc()).limit(limit))
    return list(reversed(list(res.scalars())))


async def stats_by_chat(session: AsyncSession) -> list[dict]:
    """Зведення для звіту етапу 1."""
    res = await session.execute(
        select(
            TgMessage.chat_id,
            func.count().label("total"),
            func.count().filter(TgMessage.has_media).label("with_media"),
            func.min(TgMessage.sent_at).label("first_at"),
            func.max(TgMessage.sent_at).label("last_at"),
        ).group_by(TgMessage.chat_id)
    )
    return [dict(r._mapping) for r in res]


async def set_gate(session: AsyncSession, message_id: int,
                   reasons: list[str]) -> None:
    """Позначити повідомлення як не-заявку з причиною.

    Запитом за id, а не через об'єкт: після відкату сесії об'єкт
    прострочений, і звернення до його полів саме по собі падає.
    """
    from sqlalchemy import update

    await session.execute(
        update(TgMessage).where(TgMessage.id == message_id)
        .values(is_noise=True, gate_reasons=reasons))
