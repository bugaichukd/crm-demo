"""Слід переробленого рахунка.

Рахунок виставили, а в ньому помилка — не та сума, не той платник, не ті
реквізити. Досі виходу було два, і обидва погані: лишити як є або завести
другий рахунок із новим номером, після чого в контрагента на руках два
документи на одну послугу.

Тепер рахунок перескладається під тим самим номером і тією ж датою, а
старий файл замінюється. Ці дві колонки — єдине, що від тієї операції
лишається в журналі: коли переробили й хто. Без них перероблений рахунок
не відрізнити від звичайного, а питання «чому у клієнта інший файл із
тим самим номером» колись обов'язково виникне.

Лічильник номерів при цьому не рухається: номер уже виданий цьому
рахунку, і переробка його не витрачає.
"""

from alembic import op
import sqlalchemy as sa

revision = "033"
down_revision = "032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("invoices",
                  sa.Column("redone_at", sa.DateTime(timezone=True)))
    op.add_column("invoices",
                  sa.Column("redone_by", sa.String(255), nullable=False,
                            server_default=""))
    # Скільки разів перероблювали. Один раз — звичайна описка, чотири —
    # привід подивитись, що не так із самим процесом.
    op.add_column("invoices",
                  sa.Column("redone_count", sa.Integer, nullable=False,
                            server_default="0"))


def downgrade() -> None:
    op.drop_column("invoices", "redone_count")
    op.drop_column("invoices", "redone_by")
    op.drop_column("invoices", "redone_at")
