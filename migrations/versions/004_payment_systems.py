"""Платіжні системи як окремі методи оплати + оновлення словника.

Виявлено на живому тесті: фраза «закинуть на пионера» не розпізнавалась —
Payoneer у словнику не було взагалі, як і Wise, Revolut, PayPal, бірж.

Revision ID: 004
Revises: 003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "004"
down_revision: str | None = "003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_METHODS = ("PAYONEER", "WISE", "REVOLUT", "PAYPAL", "EXCHANGE_ACC")


def upgrade() -> None:
    # ALTER TYPE ... ADD VALUE не працює всередині транзакції в старих PG,
    # тому виконуємо кожне значення окремою командою з IF NOT EXISTS
    for value in NEW_METHODS:
        op.execute(f"ALTER TYPE payment_method ADD VALUE IF NOT EXISTS '{value}'")

    # оновлюємо словник: доливаємо тільки те, чого ще немає
    from fxcore.extraction.seed import as_rows

    seen: set[tuple[str, str]] = set()
    rows = []
    for r in as_rows():
        key = (r["term_norm"], r["category"])
        if key in seen:
            continue
        seen.add(key)
        rows.append(r)

    conn = op.get_bind()
    for r in rows:
        conn.execute(
            sa.text(
                "INSERT INTO lexicon_terms (term, term_norm, category, maps_to, "
                "bank_hint, weight) VALUES (:term, :term_norm, :category, :maps_to, "
                ":bank_hint, :weight) ON CONFLICT (term_norm, category) DO NOTHING"
            ),
            r,
        )


def downgrade() -> None:
    # значення enum у PostgreSQL не видаляються без перестворення типу.
    # Словникові терміни лишаємо — вони нешкідливі.
    pass
