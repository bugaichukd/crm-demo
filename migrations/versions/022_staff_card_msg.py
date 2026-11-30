"""Відкрита картка запам'ятовується окремо від питання.

Стан діалогу — один рядок на людину: два питання одночасно бот не ставить.
Але «яка картка зараз відкрита» — не питання, а фон: він живе, поки людина
з нею працює, і питання всередині цієї роботи виникають і зникають.

Тримати обидві речі в одному рядку не вийшло: перше ж уточнення затирало
посилання на картку, і після відповіді бот уже не знав, що перемальовувати.
"""

from alembic import op
import sqlalchemy as sa

revision = "022"
down_revision = "021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tg_staff", sa.Column("card_msg_id", sa.BigInteger, nullable=True))
    op.add_column("tg_staff", sa.Column("card_deal_id", sa.BigInteger,
                                        sa.ForeignKey("deals.id", ondelete="SET NULL"),
                                        nullable=True))


def downgrade() -> None:
    op.drop_column("tg_staff", "card_deal_id")
    op.drop_column("tg_staff", "card_msg_id")
