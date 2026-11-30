"""Ролі казначея й керівника — щоб було кого кликати.

Статуси «Проблема» і «Консультация» з'явились у міграції 015, і там же
записано, чого бракує: ролей для тих, кого ці статуси кличуть. Досі
сапорт ставив позначку, і далі вона нікуди не йшла — задача просто
стояла з написом «Проблема», поки хтось не подивиться на дошку.

Тепер роль є, і виклик має адресу.

Друга колонка — escalated_at: коли по цій задачі виклик уже пішов.
Потрібна, бо картка перемальовується десятки разів за життя задачі, а
покликати треба один раз на кожен вхід у стан. Час, а не прапорець:
однаково цінно знати, коли саме покликали, і скільки після цього минуло.
"""

from alembic import op
import sqlalchemy as sa

revision = "026"
down_revision = "025"
branch_labels = None
depends_on = None

ROLES = ("TREASURER", "BOSS")


def upgrade() -> None:
    # ALTER TYPE ... ADD VALUE не працює всередині транзакції
    with op.get_context().autocommit_block():
        for value in ROLES:
            op.execute(f"ALTER TYPE staff_role ADD VALUE IF NOT EXISTS '{value}'")

    op.add_column("deals", sa.Column(
        "escalated_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("deals", "escalated_at")
    # значення enum PostgreSQL видаляти не вміє
