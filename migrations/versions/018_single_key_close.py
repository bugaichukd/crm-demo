"""Закрити угоду може будь-хто з двох, а не обидва разом.

Констрейнт ck_two_key_close вимагав, щоб під статусом DONE стояли обидва
підтвердження: оператор — що видав, сапорт — що клієнт забрав. Це був
свідомий захист від закриття угоди, у якій гроші ще не дійшли.

Замовник вирішив інакше: закриває той, хто перший бачить, що все зроблено.
Причина зрозуміла — половину угод оператор веде від початку до кінця сам,
і чекати другого ключа означало б, що задача висить закритою наполовину,
поки хтось згадає натиснути кнопку.

Ризик лишається реальним, тому сліди не прибираємо: обидва поля
operator_confirmed_at і support_confirmed_at на місці й заповнюються, як
і раніше. Видно, хто саме закрив і чи був другий підпис.
"""

from alembic import op

revision = "018"
down_revision = "017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE deals DROP CONSTRAINT IF EXISTS ck_two_key_close")


def downgrade() -> None:
    # Повертаємо перевірку тільки для нових рядків: серед наявних уже
    # можуть бути закриті одним ключем, і констрейнт на них не зійшовся б.
    op.execute(
        """
        ALTER TABLE deals ADD CONSTRAINT ck_two_key_close CHECK (
            status <> 'DONE'
            OR (operator_confirmed_at IS NOT NULL AND support_confirmed_at IS NOT NULL)
        ) NOT VALID
        """
    )
