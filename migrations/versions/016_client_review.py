"""Чи лишив клієнт відгук про виконану заявку.

Три стани, тому не булеве поле: NULL — ще не питали, TRUE — відгук є,
FALSE — відгуку немає й треба попросити. Булеве поле злило б перший
і третій випадки, а вони протилежні за змістом: «не питали» нічого не
вимагає, «немає» вимагає дії.
"""

from alembic import op
import sqlalchemy as sa

revision = "016"
down_revision = "015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("deals", sa.Column("review_left", sa.Boolean, nullable=True))

    # Часткові індекси, бо шукати ми будемо рівно одне: «у кого треба
    # попросити відгук». Повний індекс на полі з трьома значеннями тут
    # марний — майже всі рядки або NULL, або TRUE.
    op.create_index(
        "ix_deals_review_pending", "deals", ["closed_at"],
        postgresql_where=sa.text("review_left IS FALSE"),
    )


def downgrade() -> None:
    op.drop_index("ix_deals_review_pending", table_name="deals")
    op.drop_column("deals", "review_left")
