"""Історія тарифів клієнта (див. міграцію 039)."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, DateTime, ForeignKey, Numeric, String, Text
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column

from fxcore.models.base import Base


class ClientTariff(Base):
    """Один тариф, поставлений клієнту: де, коли, хто й яким текстом."""

    __tablename__ = "client_tariffs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tg_chats.id", ondelete="CASCADE"),
        nullable=False)
    deal_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("deals.id", ondelete="SET NULL"))
    deal_no: Mapped[str | None] = mapped_column(String(32))
    operation_type: Mapped[str | None] = mapped_column(String(32))
    tariff: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    fee: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    fee_currency: Mapped[str | None] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    # Поле зветься text, як у базі. Тому функцію sqlalchemy text тут
    # імпортовано як sql_text: інакше в тілі класу її перекривало це поле.
    text: Mapped[str | None] = mapped_column(Text)
    author_name: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sql_text("now()"))
