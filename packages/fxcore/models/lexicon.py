"""Словник сленгу — редагується з інтерфейсу, без правок коду.

Це ключовий механізм адаптації системи: бізнес постійно вигадує нові слова,
і кожне з них має додаватись одним рядком у таблиці, а не релізом.
"""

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
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from fxcore.models.base import Base, IdMixin, TimestampMixin


class LexiconTerm(Base, IdMixin, TimestampMixin):
    __tablename__ = "lexicon_terms"
    __table_args__ = (UniqueConstraint("term_norm", "category", name="uq_lexicon"),)

    term: Mapped[str] = mapped_column(String(64), nullable=False)
    term_norm: Mapped[str] = mapped_column(String(64), nullable=False)  # lower + ё→е
    # CURRENCY | METHOD | OPERATION | CITY | MARKER | NOISE
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    maps_to: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    bank_hint: Mapped[str | None] = mapped_column(String(64))
    weight: Mapped[Decimal] = mapped_column(
        Numeric(3, 2), nullable=False, server_default=text("1.0")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    hit_count: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )

    def __repr__(self) -> str:
        return f"<LexiconTerm {self.term!r} {self.category}→{self.maps_to}>"


class LexiconCandidate(Base, IdMixin):
    """Слова, яких немає у словнику. Адмін бачить їх і додає одним кліком."""

    __tablename__ = "lexicon_candidates"

    term_norm: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    sample_texts: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    suggested_category: Mapped[str | None] = mapped_column(String(16))
    dismissed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    first_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    last_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
