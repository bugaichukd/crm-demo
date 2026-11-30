"""Облік власних співробітників у клієнтських чатах.

Проблема, знайдена на реальній переписці: у клієнтському чаті пишуть не лише
клієнти. Сапорти надсилають інвойс, оператори — шаблон видачі й «12651
зайшли». Усі три повідомлення розпізнавач оцінює як заявку, причому шаблон
видачі — на максимальний бал, бо в ньому є і сума, і валюта, і реквізити.

Наслідок гірший за пропущену подію: у шаблоні видачі стоїть сума ПІСЛЯ
комісії, і вона перезаписувала б суму клієнта в картці. Помилка тиха —
нічого не падає, просто в задачі не та цифра.

Рішення: повідомлення власних співробітників не створюють і не змінюють
задачі. Хто співробітник — визначається автоматично: той, хто пише в чаті
з роллю SUPPORT або OPERATOR. Ніякої ручної реєстрації, і список сам
поповнюється, коли в команду приходить нова людина.

Revision ID: 010
Revises: 009
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "010"
down_revision: str | None = "009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tg_staff",
        sa.Column("tg_user_id", sa.BigInteger(), primary_key=True),
        sa.Column("name", sa.String(255)),
        # у якому чаті-дошці вперше побачили — для розбору, якщо когось
        # записало помилково
        sa.Column("seen_in_chat_id", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("tg_staff")
