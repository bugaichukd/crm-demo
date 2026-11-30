"""Добір source_msg_tg_id для задач, створених до появи цього поля.

Міграція 007 додала колонку, але заповнювати її почав тільки код створення
нових задач. У всіх наявних вона лишилась порожньою — а без неї не збирається
посилання t.me/c/<chat>/<msg>, і кнопка «В чат» просто не малюється.

Беремо tg_message_id першого повідомлення задачі. Де його немає — беремо
найраніше зі зв'язаних через deal_messages.

Revision ID: 008
Revises: 007
"""

from collections.abc import Sequence

from alembic import op

revision: str = "008"
down_revision: str | None = "007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Основний шлях: у задачі є first_message_id
    op.execute(
        """
        UPDATE deals d
           SET source_msg_tg_id = m.tg_message_id
          FROM tg_messages m
         WHERE m.id = d.first_message_id
           AND d.source_msg_tg_id IS NULL
        """
    )

    # Запасний: first_message_id порожній, але повідомлення зв'язані
    op.execute(
        """
        UPDATE deals d
           SET source_msg_tg_id = sub.tg_message_id
          FROM (
              SELECT dm.deal_id,
                     m.tg_message_id,
                     ROW_NUMBER() OVER (PARTITION BY dm.deal_id ORDER BY m.id) AS rn
                FROM deal_messages dm
                JOIN tg_messages m ON m.id = dm.message_id
          ) sub
         WHERE sub.deal_id = d.id
           AND sub.rn = 1
           AND d.source_msg_tg_id IS NULL
        """
    )

    # Картки треба перемалювати, щоб кнопка з'явилась. Скидаємо card_rev —
    # механізм виявлення розбіжності побачить відставання й оновить їх сам.
    op.execute(
        """
        UPDATE deals
           SET card_rev = NULL
         WHERE source_msg_tg_id IS NOT NULL
           AND support_card_msg_id IS NOT NULL
        """
    )


def downgrade() -> None:
    # Даних не втрачаємо: колонку прибирає відкат 007, а тут лише заповнення.
    pass
