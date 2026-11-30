"""«пп» більше не означає PayPal.

У переписці замовника «пп» дев'ять разів із дев'яти — платіжне
доручення: «ждем пп», «когда пп ждать», «дать пп по этому платежу».
Жодного разу не PayPal. Словник же читав його як спосіб оплати, і продаж
переказу ставав «Прием PayPal».

Із seed.py термін прибрано, але сам seed тільки додає нові слова й ніколи
не чіпає наявних — тому в базі він лишився б назавжди. Вимикаємо тут,
а не видаляємо: лічильник спрацювань зберігається, і повернути можна
однією галочкою.
"""

from alembic import op

revision = "038"
down_revision = "037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE lexicon_terms SET is_active = false "
        "WHERE term_norm = 'пп' AND category = 'METHOD' AND maps_to = 'PAYPAL'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE lexicon_terms SET is_active = true "
        "WHERE term_norm = 'пп' AND category = 'METHOD' AND maps_to = 'PAYPAL'"
    )
