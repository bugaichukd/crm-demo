"""Чеки та скріншоти оплат: OCR, розбір і форензика."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, ENUM, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fxcore.enums import OcrStatus
from fxcore.models.base import Base, IdMixin

ocr_status_enum = ENUM(OcrStatus, name="ocr_status", create_type=False)


class Attachment(Base, IdMixin):
    __tablename__ = "attachments"
    __table_args__ = (
        # одне вкладення на повідомлення. Той самий файл МОЖЕ з'являтися багато
        # разів у різних повідомленнях — саме це і є ознака повторно
        # використаного чека, її не можна втрачати.
        UniqueConstraint("message_id", "sha256", name="uq_attachment_message"),
    )

    deal_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("deals.id", ondelete="SET NULL")
    )
    message_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tg_messages.id", ondelete="SET NULL")
    )
    chat_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tg_chats.id", ondelete="CASCADE"), nullable=False
    )

    # ── Файл ──
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    thumb_key: Mapped[str | None] = mapped_column(String(512))
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)

    sha256: Mapped[str] = mapped_column(String(64), nullable=False)   # точний дубль
    phash: Mapped[str | None] = mapped_column(String(16))             # hex pHash — «схожий» дубль
    # яка це за ліком поява цього файлу в системі: 1 = вперше, 2+ = повторно
    seen_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    exif: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    # ── OCR + VLM ──
    ocr_status: Mapped[OcrStatus] = mapped_column(
        ocr_status_enum, nullable=False, server_default=OcrStatus.PENDING.value
    )
    ocr_text: Mapped[str | None] = mapped_column(Text)
    ocr_boxes: Mapped[dict | None] = mapped_column(JSONB)
    extraction: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    vlm_confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))

    # ── Форензика ──
    suspicious: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    suspicious_flags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    blur_score: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))   # variance of Laplacian
    ela_score: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    duplicate_of_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("attachments.id", ondelete="SET NULL")
    )

    error: Mapped[str | None] = mapped_column(Text)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    def __repr__(self) -> str:
        return f"<Attachment {self.id} {self.ocr_status} suspicious={self.suspicious}>"
