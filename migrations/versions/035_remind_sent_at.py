"""Коли людині востаннє надсилали нагадування.

Сторож робить обхід і аж потім засинає — отже, кожен перезапуск бота
починає з повного обходу. У день, коли оновлення виходять десятками,
людина отримує нагадування щопівгодини за розкладом і ще стільки ж
разів — просто тому, що ми щось задеплоїли.

Знати час останнього надсилання треба саме в базі: у пам'яті він гине
разом із процесом, тобто рівно тоді, коли він потрібен.
"""

from alembic import op
import sqlalchemy as sa

revision = "035"
down_revision = "034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tg_staff",
                  sa.Column("remind_sent_at", sa.DateTime(timezone=True),
                            nullable=True))


def downgrade() -> None:
    op.drop_column("tg_staff", "remind_sent_at")
