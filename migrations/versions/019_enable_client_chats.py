"""Увімкнути збір у всіх групових чатах, які вже зареєстровані.

Правило змінилось: чат, де є бот і який не є дошкою, — клієнтський і
працює одразу. Наявні рядки лишились із is_enabled=false ще з тих часів,
коли кожен чат вмикали руками, і без цієї міграції правило діяло б лише
для нових.

Приватні діалоги не чіпаємо: заявок із особистого листування не буває,
а бот там і так відповідає на команди.
"""

from alembic import op

revision = "019"
down_revision = "018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE tg_chats
           SET is_enabled = true
         WHERE role = 'CLIENT'
           AND chat_type IN ('group', 'supergroup')
           AND is_enabled = false
        """
    )


def downgrade() -> None:
    # Назад не вимикаємо: не знаємо, які з них були ввімкнені й до цього.
    pass
