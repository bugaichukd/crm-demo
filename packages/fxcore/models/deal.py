"""Угоди — ядро системи. Кожна зміна версіонується."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, ENUM, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fxcore.enums import DealStatus, FieldSource, OperationType, PaymentMethod, ReviewReason
from fxcore.models.base import Base, IdMixin, TimestampMixin

deal_status_enum = ENUM(DealStatus, name="deal_status", create_type=False)
operation_type_enum = ENUM(OperationType, name="operation_type", create_type=False)
payment_method_enum = ENUM(PaymentMethod, name="payment_method", create_type=False)
review_reason_enum = ENUM(ReviewReason, name="review_reason", create_type=False)
field_source_enum = ENUM(FieldSource, name="field_source", create_type=False)


class Deal(Base, IdMixin, TimestampMixin):
    __tablename__ = "deals"
    __table_args__ = (
        CheckConstraint("confidence_score BETWEEN 0 AND 1", name="ck_confidence"),
        CheckConstraint("from_amount IS NULL OR from_amount > 0", name="ck_from_amount"),
        CheckConstraint("to_amount IS NULL OR to_amount > 0", name="ck_to_amount"),
        CheckConstraint("rate IS NULL OR rate > 0", name="ck_rate"),
        CheckConstraint(
            "(status IN ('DONE','CANCELLED','SPAM') AND closed_at IS NOT NULL) "
            "OR (status NOT IN ('DONE','CANCELLED','SPAM') AND closed_at IS NULL)",
            name="ck_closed_consistency",
        ),
    )

    public_no: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)  # '250826-01' (старі — 'A-1042')
    chat_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tg_chats.id", ondelete="RESTRICT"), nullable=False
    )
    thread_key: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("'main'")
    )

    status: Mapped[DealStatus] = mapped_column(
        deal_status_enum, nullable=False, server_default=DealStatus.NEW.value
    )
    review_reasons: Mapped[list[str]] = mapped_column(
        ARRAY(review_reason_enum), nullable=False, server_default=text("'{}'")
    )

    # ── Параметри угоди (структурований вихід AI) ──
    operation_type: Mapped[OperationType] = mapped_column(
        operation_type_enum, nullable=False, server_default=OperationType.UNKNOWN.value
    )

    # 12 символів, а не 3: USDT, USDC, MATIC — крипта не вкладається в ISO 4217
    from_currency: Mapped[str | None] = mapped_column(String(12))
    from_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    from_method: Mapped[PaymentMethod] = mapped_column(
        payment_method_enum, nullable=False, server_default=PaymentMethod.UNKNOWN.value
    )
    from_bank_hint: Mapped[str | None] = mapped_column(String(64))

    to_currency: Mapped[str | None] = mapped_column(String(12))
    to_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    to_method: Mapped[PaymentMethod] = mapped_column(
        payment_method_enum, nullable=False, server_default=PaymentMethod.UNKNOWN.value
    )
    to_bank_hint: Mapped[str | None] = mapped_column(String(64))

    rate: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    rate_direction: Mapped[str | None] = mapped_column(String(16))
    commission: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    # Домовлений відсоток. commission — про фактично утримане, tariff —
    # про те, на чому зійшлись; це різні числа й розходяться вони часто.
    tariff: Mapped[Decimal | None] = mapped_column(Numeric(6, 3))

    city: Mapped[str | None] = mapped_column(String(64))
    city_from: Mapped[str | None] = mapped_column(String(64))
    city_to: Mapped[str | None] = mapped_column(String(64))

    # повних номерів карт тут немає — тільки маска + HMAC
    requisites: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    counterparty_name: Mapped[str | None] = mapped_column(String(255))
    counterparty_tg_id: Mapped[int | None] = mapped_column(BigInteger)

    confidence_score: Mapped[Decimal] = mapped_column(
        Numeric(4, 3), nullable=False, server_default=text("0")
    )
    ai_summary: Mapped[str | None] = mapped_column(Text)
    raw_extraction: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    # ── CRM ──
    assignee_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("0"))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default=text("'{}'"))

    # ── Аудит ──
    created_by_ai: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    first_message_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tg_messages.id", ondelete="SET NULL")
    )
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_note: Mapped[str | None] = mapped_column(Text)

    # Коли по задачі покликали старших. Скидається при кожній зміні
    # стану, тому «Проблема» після «Паузи» покличе знову — це той самий
    # виклик по допомогу, просто вдруге.
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # ── Двоетапний конвеєр (docs/09_TASK_PIPELINE.md) ──
    support_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    operator_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )

    # Задачу оператору формулює сапорт вручну — бот її не генерує й не править
    operator_task_text: Mapped[str | None] = mapped_column(Text)
    # Хеш переказу, код видачі або інше підтвердження від оператора
    operator_proof: Mapped[str | None] = mapped_column(Text)
    # Файл підтвердження. Зберігаємо не сам файл, а file_id — посилання
    # на нього у сховищі Telegram. Система файлів не зберігає принципово.
    proof_file_id: Mapped[str | None] = mapped_column(String(256))
    proof_kind: Mapped[str | None] = mapped_column(String(16))  # photo | document
    # Слід того, що саме й коли пішло клієнту — доказ при суперечці
    sent_to_client_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_to_client_msg_id: Mapped[int | None] = mapped_column(BigInteger)
    hold_reason: Mapped[str | None] = mapped_column(Text)
    # None — ще не питали; True — відгук є; False — треба попросити.
    review_left: Mapped[bool | None] = mapped_column(Boolean)

    # Два ключі: закрити задачу поодинці не може ні оператор, ні сапорт.
    # Захисту на рівні БД більше немає: закрити може будь-хто з двох.
    # Поля лишились як слід — хто саме закрив і чи був другий підпис.
    operator_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    support_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # ── Прив'язка до повідомлень Telegram ──
    # tg_message_id вихідного повідомлення в клієнтському чаті — потрібен
    # для посилання t.me/c/<chat>/<msg> під кнопкою «В чат»
    source_msg_tg_id: Mapped[int | None] = mapped_column(BigInteger)
    # Де лежить картка на кожній дошці: редагуємо на місці, а не шлемо нову
    support_card_msg_id: Mapped[int | None] = mapped_column(BigInteger)
    operator_card_msg_id: Mapped[int | None] = mapped_column(BigInteger)
    # Версія угоди, яку показує картка. card_rev < revision означає, що
    # доставка не вдалась і оператор бачить старі цифри.
    card_rev: Mapped[int | None] = mapped_column(Integer)

    collapsed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bumped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Коли задача востаннє змінила етап. Нагадування рахують від цього, а не
    # від updated_at: останній зсувається від будь-якої правки, і задача, що
    # тиждень стоїть на «чекаємо платіж», виглядала б свіжою лише тому,
    # що бот уточнив у ній валюту.
    stage_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Коли оператор віддав заявку назад сапорту. Див. міграцію 029:
    # доручення при цьому лишається на місці, бо воно потрібне й після.
    back_to_support_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))

    @property
    def at_operator(self) -> bool:
        """Чи задача зараз в оператора.

        До згортання етапів це читалось зі статусу: AWAIT_CREDIT і далі
        означали «оператор». Тепер статус один на всю роботу, тому ознака
        інша — оператор або взяв задачу сам, або отримав її від сапорта
        разом із текстом завдання.

        Повернення перевіряємо першим. Ознаки вище незворотні за своєю
        природою — доручення написане, підтвердження надіслане, — тому
        без цього рядка заявка лишалась би за оператором назавжди.
        """
        if self.back_to_support_at is not None:
            return False
        return bool(self.operator_user_id or self.operator_task_text
                    or self.operator_confirmed_at)

    def __repr__(self) -> str:
        return f"<Deal {self.public_no} {self.status} {self.operation_type}>"


class DealFieldSource(Base):
    """Захист правок людини від перезапису з боку AI."""

    __tablename__ = "deal_field_sources"
    __table_args__ = (PrimaryKeyConstraint("deal_id", "field_name"),)

    deal_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("deals.id", ondelete="CASCADE"), nullable=False
    )
    field_name: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[FieldSource] = mapped_column(field_source_enum, nullable=False)
    # TRUE → AI не має права перезаписати це поле
    locked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # Внутрішній id людини з таблиці users, а НЕ Telegram-id.
    #
    # Різниця коштує дорого: телеграмний id у це поле проходить перевірку
    # типів і падає вже в базі, на зовнішньому ключі, — тобто ламається
    # не рядок, а вся дія, яка його писала. Зараз сюди ніхто нічого не
    # передає: хто саме правив, видно в ревізії поруч, там імʼя.
    actor_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    set_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class DealRevision(Base, IdMixin):
    """Повна історія змін угоди."""

    __tablename__ = "deal_revisions"
    __table_args__ = (UniqueConstraint("deal_id", "revision_no", name="uq_deal_revision"),)

    deal_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("deals.id", ondelete="CASCADE"), nullable=False
    )
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    diff: Mapped[dict] = mapped_column(JSONB, nullable=False)
    source: Mapped[FieldSource] = mapped_column(field_source_enum, nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    inference_id: Mapped[int | None] = mapped_column(BigInteger)
    trigger_msg_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tg_messages.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class DealMessage(Base):
    """Які повідомлення сформували угоду."""

    __tablename__ = "deal_messages"
    __table_args__ = (PrimaryKeyConstraint("deal_id", "message_id"),)

    deal_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("deals.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tg_messages.id", ondelete="CASCADE"), nullable=False
    )
    contribution: Mapped[str | None] = mapped_column(String(16))  # CREATED|UPDATED|CONTEXT|RECEIPT
    linked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class DealComment(Base, IdMixin):
    """Коментарі співробітників до задачі.

    Окрема таблиця, а не поле в deals: коментар — це подія, а не стан.
    Затирати попередній новим означало б втратити рівно те, заради чого
    їх пишуть: хто що вирішив і коли.
    """

    __tablename__ = "deal_comments"

    deal_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("deals.id", ondelete="CASCADE"), nullable=False
    )
    author_name: Mapped[str] = mapped_column(String(128), nullable=False)
    author_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    board: Mapped[str] = mapped_column(String(16), nullable=False,
                                       server_default="SUPPORT")
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
