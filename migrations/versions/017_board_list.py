"""Постійне повідомлення-список на дошці.

Замовник хоче, щоб дошка була одним списком, а не стрічкою карток: нова
заявка оновлює список і прибирає попереднє повідомлення. Щоб оновлювати
той самий список, а не плодити копії, його id треба десь тримати.

Поле на чаті, а не окрема таблиця: список рівно один на дошку, і зв'язок
тут «один до одного» за визначенням.
"""

from alembic import op
import sqlalchemy as sa

revision = "017"
down_revision = "016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tg_chats", sa.Column("list_msg_id", sa.BigInteger, nullable=True))
    # Коли список востаннє перевидавали — щоб не смикати чат на кожну
    # дрібницю, якщо він і так стоїть унизу.
    op.add_column("tg_chats", sa.Column("list_sent_at", sa.DateTime(timezone=True),
                                        nullable=True))


def downgrade() -> None:
    op.drop_column("tg_chats", "list_sent_at")
    op.drop_column("tg_chats", "list_msg_id")
