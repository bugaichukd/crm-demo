"""Розширити колонки валют під криптовалютні тікери.

String(3) закладався під ISO 4217 (USD, UAH, EUR), але USDT — чотири символи,
а далі будуть USDC, MATIC, BUSD. Помилка з першої міграції: USDT був у
переліках і словнику від початку, але жодного разу не доходив до запису.

Revision ID: 005
Revises: 004
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "005"
down_revision: str | None = "004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WIDTH = 12


def upgrade() -> None:
    for column in ("from_currency", "to_currency"):
        op.alter_column(
            "deals", column,
            existing_type=sa.String(3),
            type_=sa.String(WIDTH),
            existing_nullable=True,
        )

    # у reference_rates тих самих граблів немає — таблиця ще не створена,
    # але коли з'явиться, ширину брати звідси


def downgrade() -> None:
    # звужувати назад небезпечно: у базі вже можуть бути USDT і довші тікери
    pass
