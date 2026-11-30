"""Telegram-чати під наглядом бота."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, SmallInteger, String, text
from sqlalchemy.dialects.postgresql import ENUM, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fxcore.enums import ChatRole
from fxcore.models.base import Base, IdMixin, TimestampMixin

chat_role_enum = ENUM(ChatRole, name="chat_role", create_type=False)


class TgChat(Base, IdMixin, TimestampMixin):
    __tablename__ = "tg_chats"

    # у супергруп id від'ємний — тому BigInteger, не Integer
    tg_chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    chat_type: Mapped[str] = mapped_column(String(32), nullable=False)

    # allowlist: бот мовчить і нічого не пише, поки чат не увімкнено вручну
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    # Що бот тут робить. За замовчуванням CLIENT — найтихіша роль.
    # Призначається командою /fx_role у самому чаті.
    role: Mapped[ChatRole] = mapped_column(
        chat_role_enum, nullable=False, server_default=ChatRole.CLIENT.value
    )

    city_hint: Mapped[str | None] = mapped_column(String(64))
    default_assignee_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    # куди слати сигнали про сумнівні задачі; NULL = у той самий чат
    alert_chat_id: Mapped[int | None] = mapped_column(BigInteger)

    window_size: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("25")
    )
    debounce_seconds: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("20")
    )

    settings: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # коли востаннє попереджали оператора про мовчання — щоб не спамити
    silence_alert_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Повідомлення-список на цій дошці. Дошка — це один список, який
    # оновлюється на місці, а не стрічка карток; id потрібен, щоб
    # оновлювати саме його.
    list_msg_id: Mapped[int | None] = mapped_column(BigInteger)
    list_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def __repr__(self) -> str:
        return f"<TgChat {self.tg_chat_id} {self.title!r} enabled={self.is_enabled}>"
