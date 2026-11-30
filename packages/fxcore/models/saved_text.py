"""Збережені тексти: реквізити для зарахування й подібне."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from fxcore.models.base import Base


class SavedText(Base):
    """Набір тексту, який вписали руками й попросили запам'ятати.

    Чому в базі, а не у файлі налаштувань: ці набори заводить і править
    оператор прямо з телефона, а файл на сервері редагує людина в nano.
    Другий шлях означав би, що для нового банку треба писати мені.
    """

    __tablename__ = "saved_texts"
    __table_args__ = (
        UniqueConstraint("kind", "label", name="uq_saved_text_label"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)

    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    uses: Mapped[int] = mapped_column(Integer, nullable=False,
                                      server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()"))

    def __repr__(self) -> str:
        return f"<SavedText {self.kind}:{self.label!r}>"
