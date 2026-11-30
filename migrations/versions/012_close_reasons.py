"""Два нові способи закрити угоду: клієнт відмовився та екстрений скид.

Раніше закрити можна було лише двома шляхами: «виконано» або «скасовано».
Обидва не описують того, що трапляється насправді: клієнта не влаштували
умови (це не наша провина й не помилка) або ми самі зупинили операцію через
підозру (це взагалі інша історія й інші наслідки).

Одна кнопка «Отменить» на всі три випадки означала б, що через місяць
ніхто не скаже, чому саме половина угод закрита.

Revision ID: 012
Revises: 011
"""

from collections.abc import Sequence

from alembic import op

revision: str = "012"
down_revision: str | None = "011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_STATUSES = ("CLIENT_REFUSED", "EMERGENCY")

# Усі термінальні етапи. Констрейнт ck_closed_consistency вимагає, щоб у
# закритої задачі стояв closed_at, а у відкритої — не стояв. Нові значення
# треба внести туди явно, інакше вставка впаде.
TERMINAL = ("DONE", "CANCELLED", "SPAM", "CLIENT_REFUSED", "EMERGENCY")
TERMINAL_SQL = ", ".join(f"'{s}'" for s in TERMINAL)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for value in NEW_STATUSES:
            op.execute(f"ALTER TYPE deal_status ADD VALUE IF NOT EXISTS '{value}'")

    op.execute("ALTER TABLE deals DROP CONSTRAINT IF EXISTS ck_closed_consistency")
    op.execute(
        f"""
        ALTER TABLE deals ADD CONSTRAINT ck_closed_consistency CHECK (
            (status IN ({TERMINAL_SQL}) AND closed_at IS NOT NULL)
            OR (status NOT IN ({TERMINAL_SQL}) AND closed_at IS NULL)
        )
        """
    )

    # Причину пишемо в close_note — колонка є з першої міграції й досі
    # не використовувалась. Заводити другу під те саме не треба.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_deals_closed_kind ON deals (status, closed_at) "
        f"WHERE status IN ({TERMINAL_SQL})"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_deals_closed_kind")

    # Рядки з новими статусами переводимо в CANCELLED — інакше після відкату
    # констрейнт не встановиться, а код їх усе одно не зрозуміє.
    for value in NEW_STATUSES:
        op.execute(f"UPDATE deals SET status = 'CANCELLED' WHERE status = '{value}'")

    op.execute("ALTER TABLE deals DROP CONSTRAINT IF EXISTS ck_closed_consistency")
    op.execute(
        """
        ALTER TABLE deals ADD CONSTRAINT ck_closed_consistency CHECK (
            (status IN ('DONE','CANCELLED','SPAM') AND closed_at IS NOT NULL)
            OR (status NOT IN ('DONE','CANCELLED','SPAM') AND closed_at IS NULL)
        )
        """
    )
