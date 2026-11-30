"""Чого бот чекає від людини наступним повідомленням.

У приватному діалозі «відповідайте на це повідомлення» зайве — бот і так
знає, з ким говорить, і будь-яке наступне повідомлення адресоване саме
йому. Але сам факт очікування має пережити перезапуск: інакше людина
лишиться з питанням, на яке ніхто не реагує, і не зрозуміє чому.

Один рядок на людину: два питання одночасно бот не ставить.
"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, text
from sqlalchemy.orm import Mapped, mapped_column

from fxcore.models.base import Base


class StaffState(Base):
    __tablename__ = "staff_state"

    tg_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # що саме чекаємо: task | comment | field | reason | kind
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    deal_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("deals.id", ondelete="CASCADE")
    )
    # для kind=field — яке поле правимо; для kind=reason — цільовий статус
    field: Mapped[str | None] = mapped_column(String(32))
    # повідомлення з питанням — прибираємо його разом із відповіддю
    prompt_msg_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
