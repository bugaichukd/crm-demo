"""Куди покласти нагадування, щоб воно не накопичувалось.

Нагадування приходить раз на пів години. Якщо просто надсилати його
щоразу, до вечора в діалозі буде шістнадцять однакових повідомлень, і
читати перестануть уже після третього.

Тому нагадування одне на людину: нове замінює попереднє. Для цього треба
пам'ятати, яке саме повідомлення зараз висить, — це і є ця колонка.
"""

from alembic import op
import sqlalchemy as sa

revision = "028"
down_revision = "027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tg_staff", sa.Column("remind_msg_id", sa.BigInteger, nullable=True))


def downgrade() -> None:
    op.drop_column("tg_staff", "remind_msg_id")
