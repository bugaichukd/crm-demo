"""Етап «Оплачено» між роботою й закриттям.

Досі оператор надсилав клієнту підтвердження, і задача лишалась «в
роботі» — тобто з вигляду нерозрізненна від тієї, якої ще ніхто не
торкався. Сапорт не бачив, що гроші вже пішли, і дізнавався про це,
відкривши картку.

Тепер відправка клієнту переводить задачу в «Оплачено». Це відкритий
етап, а не закритий: гроші видані, але заявку закриває сапорт, звіривши
її з чатом. Закривати її автоматично не можна — підтвердження надіслав
оператор, а відповідає за заявку перед клієнтом сапорт.

Два місця, які доводиться правити разом із типом. Частковий індекс
«одна відкрита задача на гілку» перелічує відкриті статуси явно: без
нового значення в ньому задача в «Оплачено» перестала б бути відкритою,
і в тому самому чаті завелася б друга. Констрейнт ck_closed_consistency
перелічує закриті: він вимагає closed_at у закритої й забороняє у
відкритої, тож нове значення має лишитись поза його списком.
"""

from alembic import op

revision = "034"
down_revision = "033"
branch_labels = None
depends_on = None

# Відкриті етапи. Мають збігатися з DealStatus.open_statuses().
OPEN = ("NEW", "REQUIRES_REVIEW", "IN_PROGRESS", "PAID",
        "ON_HOLD", "PROBLEM", "CONSULTATION")

# Закриті. Мають збігатися з DealStatus.terminal().
TERMINAL = ("DONE", "CANCELLED", "SPAM", "CLIENT_REFUSED", "EMERGENCY")


def upgrade() -> None:
    # ALTER TYPE ADD VALUE не працює всередині транзакції.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE deal_status ADD VALUE IF NOT EXISTS 'PAID'")

    open_sql = ", ".join(f"'{s}'" for s in OPEN)
    op.execute("DROP INDEX IF EXISTS uq_open_deal_per_thread")
    op.execute(
        f"""
        CREATE UNIQUE INDEX uq_open_deal_per_thread
            ON deals (chat_id, thread_key)
            WHERE status IN ({open_sql})
        """
    )

    terminal_sql = ", ".join(f"'{s}'" for s in TERMINAL)
    op.execute("ALTER TABLE deals DROP CONSTRAINT IF EXISTS ck_closed_consistency")
    op.execute(
        f"""
        ALTER TABLE deals ADD CONSTRAINT ck_closed_consistency CHECK (
            (status IN ({terminal_sql}) AND closed_at IS NOT NULL)
            OR (status NOT IN ({terminal_sql}) AND closed_at IS NULL)
        )
        """
    )


def downgrade() -> None:
    # Значення типу PostgreSQL не видаляє. Повертаємо задачі в роботу й
    # перебудовуємо індекс без «Оплачено» — решта лишається як є.
    op.execute("UPDATE deals SET status = 'IN_PROGRESS' WHERE status = 'PAID'")
    open_sql = ", ".join(f"'{s}'" for s in OPEN if s != "PAID")
    op.execute("DROP INDEX IF EXISTS uq_open_deal_per_thread")
    op.execute(
        f"""
        CREATE UNIQUE INDEX uq_open_deal_per_thread
            ON deals (chat_id, thread_key)
            WHERE status IN ({open_sql})
        """
    )
