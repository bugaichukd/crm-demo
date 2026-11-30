"""Повідомлення з чатів. Зберігаємо все — фільтрація відбувається прапорцями."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
# аліас: нижче є колонка з іменем `text`, яка перекрила б функцію sqlalchemy.text
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fxcore.models.base import Base, IdMixin


class TgMessage(Base, IdMixin):
    __tablename__ = "tg_messages"
    __table_args__ = (
        # ідемпотентність: одне повідомлення не обробиться двічі
        UniqueConstraint("chat_id", "tg_message_id", name="uq_tg_message"),
    )

    chat_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tg_chats.id", ondelete="CASCADE"), nullable=False
    )
    tg_message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tg_user_id: Mapped[int | None] = mapped_column(BigInteger)
    sender_name: Mapped[str | None] = mapped_column(String(255))
    sender_username: Mapped[str | None] = mapped_column(String(64))

    text: Mapped[str | None] = mapped_column(Text)
    text_normalized: Mapped[str | None] = mapped_column(Text)  # lower + unaccent

    reply_to_tg_id: Mapped[int | None] = mapped_column(BigInteger)
    # корінь reply-гілки або 'main' — дозволяє вести дві угоди в одному чаті
    thread_key: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=sql_text("'main'")
    )
    media_group_id: Mapped[str | None] = mapped_column(String(64))  # альбоми

    has_media: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=sql_text("false"))
    media_type: Mapped[str | None] = mapped_column(String(32))
    is_edited: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=sql_text("false"))

    # вердикт noise gate; NULL = ще не оброблено
    is_noise: Mapped[bool | None] = mapped_column(Boolean)
    signal_score: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    gate_reasons: Mapped[list[str] | None] = mapped_column(ARRAY(Text))

    raw: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=sql_text("'{}'::jsonb"))

    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sql_text("now()"), nullable=False
    )

    def __repr__(self) -> str:
        preview = (self.text or "")[:40]
        return f"<TgMessage {self.id} chat={self.chat_id} {preview!r}>"
