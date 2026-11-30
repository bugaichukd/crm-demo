"""Збережені тексти: реквізити для зарахування й подібне.

Оператор видає клієнтові наші реквізити. Їх небагато й вони сталі —
набирати щоразу руками означає рано чи пізно надрукувати не ту цифру в
номері рахунка, і помітить це той, хто платитиме.

Тому той самий підхід, що з реквізитами в рахунках: вписав руками —
бот пропонує запам'ятати, наступного разу вони стоять кнопкою.

Таблиця загальна, з полем «вид», а не окрема під кожен випадок: таких
наборів буде більше (підстава платежу в рахунках уже проситься), і
третя однакова таблиця — це три місця, де однакову логіку
правитимуть по черзі.
"""

from alembic import op
import sqlalchemy as sa

revision = "036"
down_revision = "035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "saved_texts",
        sa.Column("id", sa.BigInteger, primary_key=True),
        # Вид набору: payin — реквізити для зарахування.
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("uses", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        # Назва і є тим, що відрізняє один набір від іншого: саме її
        # видно на кнопці. Повторне збереження під тією ж назвою оновлює
        # вміст, а не плодить двійника — так виправляється описка.
        sa.UniqueConstraint("kind", "label", name="uq_saved_text_label"),
    )
    op.create_index("ix_saved_texts_kind", "saved_texts", ["kind"])


def downgrade() -> None:
    op.drop_index("ix_saved_texts_kind", table_name="saved_texts")
    op.drop_table("saved_texts")
