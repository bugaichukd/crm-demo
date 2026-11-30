"""Власні інвойси: нумерація й журнал.

Досі номери інвойсів жили в чужій таблиці Google, і саме вона відповідала
на питання «чи не виставляли ми вже такий». Ця таблиця зникла разом із
текою замовника, тому нумерацію ведемо самі.

Дві таблиці, і вони про різне.

`invoice_seq` — лічильник у межах дня й компанії, точно як `deal_daily_seq`
для заявок. Рахувати `count(*) за сьогодні` не можна: два інвойси,
створені одночасно, отримали б однаковий номер саме тоді, коли їх
найбільше. Рядок блокується на час вставки, тож паралельні запити
отримають 01 і 02.

`invoices` — сам журнал. Потрібен не для нумерації, а для питання «а що ми
виставляли цьому клієнту в серпні», на яке інакше відповідає тільки
перегортання чату. Заодно тут видно, з якої заявки виріс рахунок.
"""

from alembic import op
import sqlalchemy as sa

revision = "030"
down_revision = "029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "invoice_seq",
        sa.Column("day", sa.Date, primary_key=True),
        # Код компанії в складі ключа: у кожної своя нумерація, інакше
        # пропуски в номерах однієї компанії пояснювались би рахунками
        # іншої.
        sa.Column("code", sa.String(16), primary_key=True),
        sa.Column("last_no", sa.Integer, nullable=False, server_default="0"),
    )

    op.create_table(
        "invoices",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("number", sa.String(64), nullable=False, unique=True),
        sa.Column("company_code", sa.String(16), nullable=False),
        sa.Column("issued_on", sa.Date, nullable=False),
        sa.Column("client_name", sa.String(255), nullable=False),
        sa.Column("client_address", sa.Text, nullable=False, server_default=""),
        sa.Column("total", sa.Numeric(18, 2), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        # Заявка, з якої виріс рахунок. SET NULL, а не CASCADE: видалення
        # заявки не має стирати виставлений рахунок, він уже пішов
        # контрагенту й існує поза нашою базою.
        sa.Column("deal_id", sa.BigInteger,
                  sa.ForeignKey("deals.id", ondelete="SET NULL")),
        sa.Column("created_by", sa.String(255), nullable=False, server_default=""),
        sa.Column("file_path", sa.Text, nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_invoices_client", "invoices", ["client_name"])
    op.create_index("ix_invoices_deal", "invoices", ["deal_id"])


def downgrade() -> None:
    op.drop_index("ix_invoices_deal", table_name="invoices")
    op.drop_index("ix_invoices_client", table_name="invoices")
    op.drop_table("invoices")
    op.drop_table("invoice_seq")
