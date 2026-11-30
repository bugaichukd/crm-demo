"""Реквізити рахунка стають вільним текстом.

Учорашня таблиця `invoice_banks` тримала сім колонок: отримувач, банк,
адреса, Routing, SWIFT, номер рахунка, тип рахунка. Схему я придумав із
голови, бо справжніх рахунків тоді не бачив.

Наступного дня замовник дав три. У доларовому блок «Notes / Terms» має
сім рядків із Routing і Account type. У першому євровому шість, із IBAN і
BIC замість них. У другому євровому чотири: ні назви банку, ні адреси,
зате перший рядок — просто «EUR». Одна схема цього не описує, а половина
колонок у ній завжди стояла б порожньою.

Тому блок зберігається таким, яким його вставили, і друкується слово в
слово. Разом із текстом набір несе валюту: вона стоїть у шапці таблиці
(TOTAL, EUR) і в кожного набору своя.

Стару таблицю видаляємо, а не переливаємо. Вона прожила один день і
реальних записів у ній немає: реквізити доти вписували руками в кожен
рахунок. Переливати сім колонок у текст означало б вгадувати порядок
рядків у документі, який іде контрагенту.
"""

from alembic import op
import sqlalchemy as sa

revision = "032"
down_revision = "031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("ix_invoice_banks_company", table_name="invoice_banks")
    op.drop_table("invoice_banks")

    op.create_table(
        "invoice_presets",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("company_code", sa.String(16), nullable=False),
        # Назва стоїть на кнопці в боті: «NWD - EUR (BANK)».
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        sa.Column("notes", sa.Text, nullable=False),
        sa.Column("created_by", sa.String(255), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        sa.Column("used_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        sa.Column("uses", sa.BigInteger, nullable=False, server_default="0"),
        sa.UniqueConstraint("company_code", "label", name="uq_invoice_presets"),
    )
    # Меню відкривається на кожен рахунок і завжди по одній компанії.
    op.create_index("ix_invoice_presets_company", "invoice_presets",
                    ["company_code"])


def downgrade() -> None:
    op.drop_index("ix_invoice_presets_company", table_name="invoice_presets")
    op.drop_table("invoice_presets")

    op.create_table(
        "invoice_banks",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("company_code", sa.String(16), nullable=False),
        sa.Column("beneficiary", sa.String(255), nullable=False),
        sa.Column("bank_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("address", sa.Text, nullable=False, server_default=""),
        sa.Column("aba", sa.String(64), nullable=False, server_default=""),
        sa.Column("swift", sa.String(64), nullable=False, server_default=""),
        sa.Column("account", sa.String(64), nullable=False),
        sa.Column("account_type", sa.String(32), nullable=False,
                  server_default="CHECKING"),
        sa.Column("created_by", sa.String(255), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        sa.Column("used_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        sa.Column("uses", sa.BigInteger, nullable=False, server_default="0"),
        sa.UniqueConstraint("company_code", "account", name="uq_invoice_banks"),
    )
    op.create_index("ix_invoice_banks_company", "invoice_banks",
                    ["company_code"])
