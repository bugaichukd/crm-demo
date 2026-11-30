"""Історія тарифів клієнта.

Команда попросила (23.10): кожен тариф, який ставили клієнту, має
лишатись в історії клієнта — звідки він узявся, у якій заявці, хто
записав і яким текстом домовились. Тариф на самій заявці цього не дає:
заявку закрили, видалили чи переписали тариф — і сліду немає.

Окремо від заявок навмисно: deal_id тут SET NULL, і обнулення заявок
(scripts/reset_deals.py) історію домовленостей не стирає.

Фіксований тариф на тип живе в tg_chats.settings["fixed_tariffs"] —
таблиця для нього не потрібна.
"""

from alembic import op
import sqlalchemy as sa

revision = "039"
down_revision = "038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "client_tariffs",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("chat_id", sa.BigInteger,
                  sa.ForeignKey("tg_chats.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("deal_id", sa.BigInteger,
                  sa.ForeignKey("deals.id", ondelete="SET NULL"),
                  nullable=True),
        # Номер заявки окремо від deal_id: заявку можуть видалити, а
        # «231026-03» в історії має лишитись.
        sa.Column("deal_no", sa.String(32), nullable=True),
        sa.Column("operation_type", sa.String(32), nullable=True),
        sa.Column("tariff", sa.Numeric(6, 3), nullable=False),
        # Фіксована плата «за пп», якщо була: «0,75%+80 евро пп».
        sa.Column("fee", sa.Numeric(14, 2), nullable=True),
        sa.Column("fee_currency", sa.String(8), nullable=True),
        # Звідки: chat — написали клієнту, card — у картці, paypal,
        # fixed — зафіксували тариф клієнта.
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("text", sa.Text, nullable=True),
        sa.Column("author_name", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_client_tariffs_chat", "client_tariffs",
                    ["chat_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_client_tariffs_chat", table_name="client_tariffs")
    op.drop_table("client_tariffs")
