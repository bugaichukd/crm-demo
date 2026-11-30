"""Двоетапний конвеєр: ролі чатів, етапи задачі, два ключі на закриття.

Див. docs/09_TASK_PIPELINE.md.

Ключове рішення: не заводимо окрему таблицю `tasks`, а розширюємо `deals`.
Задача і угода — це одна сутність, просто раніше ми дивились на неї з боку
«що обмінюють», а тепер ще й з боку «на кому вона зараз стоїть». Окрема
таблиця означала б синхронізацію двох джерел правди про один об'єкт.

Revision ID: 007
Revises: 006
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "007"
down_revision: str | None = "006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Нові етапи. IN_PROGRESS свідомо не дублюємо новим іменем — це і є
# «оператор узяв у роботу», значення вже існує й на нього є індекси.
NEW_STATUSES = ("TALKING", "HANDED", "ON_HOLD", "EXTRA", "OP_DONE")

# Задача вважається відкритою, поки її не закрив сапорт. OP_DONE теж тут:
# оператор своє зробив, але клієнт ще не підтвердив — заводити в цій гілці
# другу задачу не можна.
OPEN = (
    "NEW", "REQUIRES_REVIEW", "TALKING", "HANDED",
    "IN_PROGRESS", "ON_HOLD", "EXTRA", "OP_DONE",
)
OPEN_SQL = ", ".join(f"'{s}'" for s in OPEN)


def upgrade() -> None:
    # ── Ролі чатів ──────────────────────────────────────────────────────────
    chat_role = sa.Enum("CLIENT", "SUPPORT", "OPERATOR", name="chat_role")
    chat_role.create(op.get_bind(), checkfirst=True)

    op.add_column(
        "tg_chats",
        sa.Column("role", chat_role, nullable=False, server_default="CLIENT"),
    )
    # Роль призначається командою /fx_role у самому чаті. За замовчуванням
    # CLIENT — найбезпечніше: у клієнтський чат бот майже нічого не пише.

    # ── Нові етапи задачі ───────────────────────────────────────────────────
    # ALTER TYPE ... ADD VALUE не можна використати в тій самій транзакції,
    # де значення додано: PostgreSQL відхилить це як "unsafe use of new value".
    # autocommit_block закриває транзакцію, тож нижче значення вже придатні.
    with op.get_context().autocommit_block():
        for value in NEW_STATUSES:
            op.execute(f"ALTER TYPE deal_status ADD VALUE IF NOT EXISTS '{value}'")

    # ── Поля конвеєра ───────────────────────────────────────────────────────
    op.add_column("deals", sa.Column("support_user_id", sa.BigInteger(), nullable=True))
    op.add_column("deals", sa.Column("operator_user_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_deals_support_user", "deals", "users",
        ["support_user_id"], ["id"], ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_deals_operator_user", "deals", "users",
        ["operator_user_id"], ["id"], ondelete="SET NULL",
    )

    # Текст задачі пише сапорт вручну. Бот його не розпізнає й не редагує.
    op.add_column("deals", sa.Column("operator_task_text", sa.Text(), nullable=True))
    # Хеш переказу або інше підтвердження від оператора
    op.add_column("deals", sa.Column("operator_proof", sa.Text(), nullable=True))
    op.add_column("deals", sa.Column("hold_reason", sa.Text(), nullable=True))

    op.add_column("deals", sa.Column("operator_confirmed_at", sa.DateTime(timezone=True)))
    op.add_column("deals", sa.Column("support_confirmed_at", sa.DateTime(timezone=True)))

    # ── Прив'язка до повідомлень Telegram ───────────────────────────────────
    # tg_message_id (а не наш внутрішній id) — саме він потрібен для посилання
    # t.me/c/<chat>/<msg>, яким кнопка «В чат» перекидає в потрібне місце.
    op.add_column("deals", sa.Column("source_msg_tg_id", sa.BigInteger(), nullable=True))
    # де лежить картка в кожній з двох дошок — щоб редагувати її на місці,
    # а не плодити нові повідомлення на кожну зміну статусу
    op.add_column("deals", sa.Column("support_card_msg_id", sa.BigInteger(), nullable=True))
    op.add_column("deals", sa.Column("operator_card_msg_id", sa.BigInteger(), nullable=True))
    # Яку версію угоди зараз показує картка. Порівняння з `revision` — єдиний
    # надійний спосіб помітити, що доставка колись не вдалась і оператор
    # дивиться на застарілі цифри. Раніше це жило в requisites._notify і
    # дало три помилки поспіль; тепер це звичайна колонка.
    op.add_column("deals", sa.Column("card_rev", sa.Integer(), nullable=True))

    op.add_column("deals", sa.Column("collapsed_at", sa.DateTime(timezone=True)))
    op.add_column("deals", sa.Column("bumped_at", sa.DateTime(timezone=True)))

    # ── Два ключі на закриття ───────────────────────────────────────────────
    # Спершу добиваємо історичні DONE, інакше констрейнт не встановиться.
    op.execute(
        """
        UPDATE deals
           SET operator_confirmed_at = COALESCE(operator_confirmed_at, closed_at),
               support_confirmed_at  = COALESCE(support_confirmed_at,  closed_at)
         WHERE status = 'DONE'
        """
    )
    # Правило «закрито тільки за згодою обох» тримаємо в БД, а не в коді:
    # обійти його випадковим UPDATE не вийде.
    op.execute(
        """
        ALTER TABLE deals ADD CONSTRAINT ck_two_key_close CHECK (
            status <> 'DONE'
            OR (operator_confirmed_at IS NOT NULL AND support_confirmed_at IS NOT NULL)
        )
        """
    )

    # ── Індекси під нові статуси ────────────────────────────────────────────
    op.execute("DROP INDEX IF EXISTS uq_open_deal_per_thread")
    op.execute(
        f"""
        CREATE UNIQUE INDEX uq_open_deal_per_thread
            ON deals (chat_id, thread_key)
            WHERE status IN ({OPEN_SQL})
        """
    )
    op.execute("DROP INDEX IF EXISTS idx_deals_assignee")
    op.execute(
        f"CREATE INDEX idx_deals_assignee ON deals (assignee_id, status) "
        f"WHERE status IN ({OPEN_SQL})"
    )

    # Щоденне підняття шукає задачі без руху з учора — індекс саме під це.
    op.execute(
        f"CREATE INDEX idx_deals_bump ON deals (updated_at) "
        f"WHERE status IN ({OPEN_SQL})"
    )
    # Прибирання згорнутих карток через тиждень
    op.execute(
        "CREATE INDEX idx_deals_cleanup ON deals (closed_at) "
        "WHERE status = 'DONE' AND support_card_msg_id IS NOT NULL"
    )
    op.create_index("idx_chats_role", "tg_chats", ["role"])


def downgrade() -> None:
    op.drop_index("idx_chats_role", table_name="tg_chats")
    op.execute("DROP INDEX IF EXISTS idx_deals_cleanup")
    op.execute("DROP INDEX IF EXISTS idx_deals_bump")

    op.execute("ALTER TABLE deals DROP CONSTRAINT IF EXISTS ck_two_key_close")

    # Повертаємо задачі з нових етапів у найближчі старі, інакше рядки
    # лишаться зі статусами, яких код після відкату не розуміє.
    op.execute("UPDATE deals SET status = 'NEW'         WHERE status IN ('TALKING', 'EXTRA')")
    op.execute("UPDATE deals SET status = 'IN_PROGRESS' WHERE status IN ('HANDED', 'ON_HOLD', 'OP_DONE')")

    op.execute("DROP INDEX IF EXISTS uq_open_deal_per_thread")
    op.execute(
        """
        CREATE UNIQUE INDEX uq_open_deal_per_thread
            ON deals (chat_id, thread_key)
            WHERE status IN ('NEW', 'REQUIRES_REVIEW', 'IN_PROGRESS')
        """
    )
    op.execute("DROP INDEX IF EXISTS idx_deals_assignee")
    op.execute(
        "CREATE INDEX idx_deals_assignee ON deals (assignee_id, status) "
        "WHERE status IN ('NEW','REQUIRES_REVIEW','IN_PROGRESS')"
    )

    for col in (
        "bumped_at", "collapsed_at", "card_rev",
        "operator_card_msg_id", "support_card_msg_id", "source_msg_tg_id",
        "support_confirmed_at", "operator_confirmed_at",
        "hold_reason", "operator_proof", "operator_task_text",
    ):
        op.drop_column("deals", col)

    op.drop_constraint("fk_deals_operator_user", "deals", type_="foreignkey")
    op.drop_constraint("fk_deals_support_user", "deals", type_="foreignkey")
    op.drop_column("deals", "operator_user_id")
    op.drop_column("deals", "support_user_id")

    op.drop_column("tg_chats", "role")
    sa.Enum(name="chat_role").drop(op.get_bind(), checkfirst=True)

    # Значення з deal_status не прибираємо: PostgreSQL не вміє видаляти
    # елементи enum, а перестворення типу зачепило б усі індекси на статусі.
