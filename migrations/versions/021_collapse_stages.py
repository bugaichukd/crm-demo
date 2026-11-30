"""Проміжні етапи згортаються в один — «В работе».

Замовник домовлявся бачити чотири стани, а не сім. Наші етапи —
«нужны реквизиты», «ждём платёж», «ждём зачисление», «готовим выдачу»,
«выдача передана» — були зроблені з розбору його ж переписки й давали
точні нагадування: «реквізити надано три доби тому, платежу немає».

Він свідомо від них відмовився: сім кнопок «наступний крок» коштували
дорожче, ніж давала точність нагадувань. Замість них буде простіше
правило — задача висить, а в чаті годину тиша.

Значення з enum не видаляємо (PostgreSQL цього не вміє), тому старі етапи
лишаються в типі, але жодна задача їх більше не отримує.
"""

from alembic import op

revision = "021"
down_revision = "020"
branch_labels = None
depends_on = None

RETIRED = ("NEED_INVOICE", "AWAIT_PAYMENT", "AWAIT_CREDIT", "PREPARING", "ISSUED")

# Відкриті статуси після згортання. Дублює DealStatus.open_statuses() —
# при зміні одного треба міняти й інше, тому список тут явний.
OPEN = ("NEW", "REQUIRES_REVIEW", "IN_PROGRESS", "ON_HOLD",
        "PROBLEM", "CONSULTATION")


def upgrade() -> None:
    values = ", ".join(f"'{s}'" for s in RETIRED)
    op.execute(f"UPDATE deals SET status = 'IN_PROGRESS' WHERE status IN ({values})")

    # Частковий індекс «одна відкрита задача на гілку» перелічує статуси
    # явно. Якщо його не перебудувати, задачі в IN_PROGRESS перестануть
    # бути «відкритими» для нього — і в одному чаті з'явиться дві.
    open_sql = ", ".join(f"'{s}'" for s in OPEN)
    op.execute("DROP INDEX IF EXISTS uq_open_deal_per_thread")
    op.execute(
        f"""
        CREATE UNIQUE INDEX uq_open_deal_per_thread
            ON deals (chat_id, thread_key)
            WHERE status IN ({open_sql})
        """
    )


def downgrade() -> None:
    # Відновити, який саме етап був у задачі, вже нічим: інформація
    # втрачена при згортанні. Лишаємо як є.
    pass
