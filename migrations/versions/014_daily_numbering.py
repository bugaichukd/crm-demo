"""Нумерація задач «250826-01»: дата плюс порядковий за день.

Формат замовника — ДДММРР і двозначний номер у межах доби. Наскрізний
лічильник A-1030 нічого не казав ні про дату, ні про завантаженість дня;
новий номер відповідає на обидва питання з першого погляду.

Лічильник живе в окремій таблиці, а не рахується як `count(*) за сьогодні`.
Підрахунок дав би однаковий номер двом задачам, створеним одночасно —
і саме в години пік, коли їх найбільше. Рядок дня блокується на час
вставки, тож два паралельні записи отримають 01 і 02, а не 01 і 01.

День беремо за київським часом, а не UTC: заявка о 00:30 має належати
тому дню, коли її подали, а не попередньому.
"""

from alembic import op
import sqlalchemy as sa

revision = "014"
down_revision = "013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "deal_daily_seq",
        sa.Column("day", sa.Date, primary_key=True),
        sa.Column("last_no", sa.Integer, nullable=False, server_default="0"),
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION gen_public_no() RETURNS trigger AS $$
        DECLARE
            d date := (now() AT TIME ZONE 'Europe/Kyiv')::date;
            n int;
        BEGIN
            IF NEW.public_no IS NULL OR NEW.public_no = '' THEN
                INSERT INTO deal_daily_seq AS s (day, last_no)
                     VALUES (d, 1)
                ON CONFLICT (day)
                  DO UPDATE SET last_no = s.last_no + 1
                  RETURNING s.last_no INTO n;

                NEW.public_no := to_char(d, 'DDMMYY') || '-' || lpad(n::text, 2, '0');
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )

    # Стару послідовність не чіпаємо. Вона більше не використовується, але
    # видалення нічого не дає, а відкотити міграцію без неї було б нічим.


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION gen_public_no() RETURNS trigger AS $$
        BEGIN
            IF NEW.public_no IS NULL OR NEW.public_no = '' THEN
                NEW.public_no := 'A-' || nextval('deal_public_seq');
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.drop_table("deal_daily_seq")
