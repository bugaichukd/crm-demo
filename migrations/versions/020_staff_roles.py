"""Ролі в людей, а не в чатів.

Замовник переносить роботу з групових дошок у приватні діалоги: кожен
співробітник відкриває бота й бачить свою дошку. Роль тепер властивість
людини — до цього вона була властивістю чату, і всі, хто в тій групі,
мали однакові права за фактом присутності.

Три поля на людину:
  role      — що їй можна
  list_msg_id — її постійне повідомлення-таблиця
  approved_by — хто видав доступ; питання «звідки в нього права»
                виникає рівно тоді, коли вже пізно шукати

Приватний діалог може відкрити будь-хто, тому за замовчуванням доступу
немає: NONE. Це головна відмінність від старої схеми, де потрапляння в
групу автоматично означало права.
"""

from alembic import op
import sqlalchemy as sa

revision = "020"
down_revision = "019"
branch_labels = None
depends_on = None

ROLES = ("NONE", "SUPPORT", "OPERATOR", "ADMIN")


def upgrade() -> None:
    values = ", ".join(f"'{r}'" for r in ROLES)
    op.execute(f"CREATE TYPE staff_role AS ENUM ({values})")
    op.add_column("tg_staff", sa.Column(
        "role", sa.Enum(*ROLES, name="staff_role", create_type=False),
        nullable=False, server_default="NONE"))
    op.add_column("tg_staff", sa.Column("list_msg_id", sa.BigInteger, nullable=True))
    op.add_column("tg_staff", sa.Column("list_filter", sa.String(32), nullable=True))
    op.add_column("tg_staff", sa.Column("approved_by", sa.BigInteger, nullable=True))

    # Стан діалогу: чого бот чекає від цієї людини наступним повідомленням.
    #
    # У приватному чаті «відповідайте на це повідомлення» зайве — бот і так
    # знає, з ким говорить. Але стан має пережити перезапуск, інакше людина
    # лишиться з питанням, на яке ніхто не реагує; тому в базі, а не в пам'яті.
    op.create_table(
        "staff_state",
        sa.Column("tg_user_id", sa.BigInteger, primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("deal_id", sa.BigInteger,
                  sa.ForeignKey("deals.id", ondelete="CASCADE"), nullable=True),
        sa.Column("field", sa.String(32), nullable=True),
        sa.Column("prompt_msg_id", sa.BigInteger, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("staff_state")
    op.drop_column("tg_staff", "approved_by")
    op.drop_column("tg_staff", "list_filter")
    op.drop_column("tg_staff", "list_msg_id")
    op.drop_column("tg_staff", "role")
    op.execute("DROP TYPE IF EXISTS staff_role")
