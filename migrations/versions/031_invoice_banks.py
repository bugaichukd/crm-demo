"""Збережені банківські реквізити.

Досі набори реквізитів лежали лише в companies.yml, і додати новий
означало зайти на сервер у nano. На практиці туди не заходив ніхто, тому
сапорт вписував шість рядків руками в кожен рахунок, і жодного разу
написане не збереглось.

Чому таблиця, а не запис у той самий файл. Файл редагує людина, і бот,
який його переписує, стер би коментарі, а при одночасній правці зіпсував
би його цілком. База ж резервується разом із рештою даних, і сапорт
нічого не відкриває на сервері.

Унікальність по номеру рахунка, а не по назві. Саме номер відрізняє один
набір від іншого; повторне збереження того самого номера оновлює решту
полів, і так виправляється описка в назві банку, замість того щоб поруч
з'явився майже такий самий другий набір.
"""

from alembic import op
import sqlalchemy as sa

revision = "031"
down_revision = "030"
branch_labels = None
depends_on = None


def upgrade() -> None:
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
    # Меню відкривається на кожен рахунок і завжди по одній компанії.
    op.create_index("ix_invoice_banks_company", "invoice_banks", ["company_code"])


def downgrade() -> None:
    op.drop_index("ix_invoice_banks_company", table_name="invoice_banks")
    op.drop_table("invoice_banks")
