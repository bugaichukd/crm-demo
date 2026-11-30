"""Етапи задачі за реальним процесом замість вигаданих.

Підстава — розбір 1 201 повідомлення живої переписки за 17 місяців
(docs/11_CHAT_ANALYSIS.md). Придумані етапи описували, ХТО тримає задачу;
реальні описують, ЧОГО чекають — і саме на це дивиться людина, коли
розуміє, чому справа досі не закрита.

Старі значення з типу не прибираємо: PostgreSQL не вміє видаляти елементи
enum, а перестворення типу зачепило б усі індекси на статусі. Вони просто
лишаються невикористаними, а рядки з ними переводяться нижче.

Revision ID: 009
Revises: 008
"""

from collections.abc import Sequence

from alembic import op

revision: str = "009"
down_revision: str | None = "008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_STATUSES = ("NEED_INVOICE", "AWAIT_PAYMENT", "AWAIT_CREDIT", "PREPARING", "ISSUED")

# Куди переводимо задачі, що вже живуть на старих етапах
REMAP = {
    "TALKING": "NEED_INVOICE",      # сапорт узяв → має надати реквізити
    "HANDED": "AWAIT_PAYMENT",      # передано далі → чекаємо гроші
    "IN_PROGRESS": "PREPARING",     # оператор працює → готує видачу
    "OP_DONE": "ISSUED",            # оператор виконав → видачу передано
    "EXTRA": "ON_HOLD",             # додаткові дії → та сама затримка
}

OPEN = (
    "NEW", "REQUIRES_REVIEW", "NEED_INVOICE", "AWAIT_PAYMENT",
    "AWAIT_CREDIT", "PREPARING", "ISSUED", "ON_HOLD",
)
OPEN_SQL = ", ".join(f"'{s}'" for s in OPEN)


def upgrade() -> None:
    # ADD VALUE не можна використати в тій самій транзакції, де його додано
    with op.get_context().autocommit_block():
        for value in NEW_STATUSES:
            op.execute(f"ALTER TYPE deal_status ADD VALUE IF NOT EXISTS '{value}'")

    for old, new in REMAP.items():
        op.execute(f"UPDATE deals SET status = '{new}' WHERE status = '{old}'")

    # Індекси описують, що вважається відкритою задачею, — перебудовуємо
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
    op.execute("DROP INDEX IF EXISTS idx_deals_bump")
    op.execute(
        f"CREATE INDEX idx_deals_bump ON deals (updated_at) "
        f"WHERE status IN ({OPEN_SQL})"
    )

    # Коли задача востаннє змінила етап. Нагадування рахують саме від цього:
    # updated_at зсувається від будь-якої правки, зокрема від дописування
    # суми — і задача, що тиждень стоїть на «чекаємо платіж», виглядала б
    # свіжою лише тому, що бот уточнив у ній валюту.
    op.execute(
        "ALTER TABLE deals ADD COLUMN IF NOT EXISTS stage_since TIMESTAMPTZ"
    )
    op.execute("UPDATE deals SET stage_since = COALESCE(stage_since, updated_at, created_at)")
    op.execute(
        f"CREATE INDEX idx_deals_stage_sla ON deals (status, stage_since) "
        f"WHERE status IN ({OPEN_SQL})"
    )

    # Картки треба перемалювати під нові підписи етапів
    op.execute("UPDATE deals SET card_rev = NULL WHERE support_card_msg_id IS NOT NULL")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_deals_stage_sla")
    op.execute("ALTER TABLE deals DROP COLUMN IF EXISTS stage_since")

    for old, new in REMAP.items():
        op.execute(f"UPDATE deals SET status = '{old}' WHERE status = '{new}'")

    prev = ("NEW", "REQUIRES_REVIEW", "TALKING", "HANDED",
            "IN_PROGRESS", "ON_HOLD", "EXTRA", "OP_DONE")
    prev_sql = ", ".join(f"'{s}'" for s in prev)

    op.execute("DROP INDEX IF EXISTS uq_open_deal_per_thread")
    op.execute(
        f"CREATE UNIQUE INDEX uq_open_deal_per_thread ON deals (chat_id, thread_key) "
        f"WHERE status IN ({prev_sql})"
    )
    op.execute("DROP INDEX IF EXISTS idx_deals_assignee")
    op.execute(
        f"CREATE INDEX idx_deals_assignee ON deals (assignee_id, status) "
        f"WHERE status IN ({prev_sql})"
    )
    op.execute("DROP INDEX IF EXISTS idx_deals_bump")
    op.execute(
        f"CREATE INDEX idx_deals_bump ON deals (updated_at) "
        f"WHERE status IN ({prev_sql})"
    )
