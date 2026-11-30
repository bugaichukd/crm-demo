"""Партія 3: коментарі, тариф, типи операцій 1С.

Три речі однією міграцією, бо всі три потрібні одному екрану — картці
задачі, і розгортати їх окремо означало б тричі перезапускати бота.

Коди типів операцій узяті з «Тип операций.xlsx» замовника (docs/12).
Витратні статті (ФОТ, оренда, комісія банку) сюди НЕ входять: вони не
виникають із клієнтського чату, а вибір із 30 позицій замість 16 зробив
би поле незручним настільки, що ним просто не користувалися б.
"""

from alembic import op
import sqlalchemy as sa

revision = "013"
down_revision = "012"
branch_labels = None
depends_on = None


# Прийом (гроші заходять до нас) і продаж (гроші виходять).
OPERATION_TYPES = (
    "IN_BANK", "IN_BANK_CASH", "IN_PAYONEER", "IN_PAYONEER_CASH",
    "IN_PAYPAL", "IN_UAH", "IN_USDT_CASH", "IN_CASH_CASH",
    "IN_GOSHIK", "IN_OTHER",
    "OUT_BANK", "OUT_PAYONEER", "OUT_CASH_USDT", "OUT_UAH",
    "OUT_CNY", "OUT_ZL",
)


def upgrade() -> None:
    # ── Типи операцій ───────────────────────────────────────────────────
    # ALTER TYPE ... ADD VALUE не працює всередині транзакції, тому
    # autocommit_block. Старі значення (EXCHANGE, CASHOUT…) лишаються:
    # видалити значення з enum PostgreSQL не вміє, та й угоди з ними вже
    # існують. Вони просто зникнуть зі списку вибору.
    with op.get_context().autocommit_block():
        for value in OPERATION_TYPES:
            op.execute(f"ALTER TYPE operation_type ADD VALUE IF NOT EXISTS '{value}'")

    # ── Тариф ───────────────────────────────────────────────────────────
    # Відсоток, а не сума: замовник рахує саме у відсотках, а сума комісії
    # виводиться з нього й суми угоди. Поле commission лишаємо як є — воно
    # про фактично утримане, а тариф про домовлене.
    op.add_column("deals", sa.Column("tariff", sa.Numeric(6, 3), nullable=True))

    # ── Коментарі ───────────────────────────────────────────────────────
    # Окрема таблиця, а не текстове поле: коментарів на задачу буває
    # кілька, і затирати попередній новим означало б втрачати те, заради
    # чого їх і пишуть — хто що вирішив і коли.
    op.create_table(
        "deal_comments",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("deal_id", sa.BigInteger,
                  sa.ForeignKey("deals.id", ondelete="CASCADE"), nullable=False),
        sa.Column("author_name", sa.String(128), nullable=False),
        sa.Column("author_user_id", sa.BigInteger,
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("board", sa.String(16), nullable=False, server_default="SUPPORT"),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
    )
    # читаємо їх завжди в одному порядку й завжди по одній задачі
    op.create_index("ix_deal_comments_deal", "deal_comments",
                    ["deal_id", "created_at"])

    # Пріоритет уже був у схемі, але без індексу. Він стане ключем
    # сортування у списку активних задач — партія 4.
    op.create_index("ix_deals_priority_open", "deals", ["priority", "created_at"],
                    postgresql_where=sa.text(
                        "closed_at IS NULL"))


def downgrade() -> None:
    op.drop_index("ix_deals_priority_open", table_name="deals")
    op.drop_index("ix_deal_comments_deal", table_name="deal_comments")
    op.drop_table("deal_comments")
    op.drop_column("deals", "tariff")
    # значення enum не видаляємо — PostgreSQL цього не вміє
