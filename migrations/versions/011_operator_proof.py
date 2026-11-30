"""Підтвердження операції від оператора: текст і файл.

Оператор надсилає боту код видачі, хеш переказу або скрін — і бот пересилає
це клієнту. Файл зберігаємо не самі: у Telegram є file_id, посилання на файл
у їхньому сховищі. Нам достатньо його, щоб переслати той самий файл далі.

Це узгоджується з рішенням не приймати чеки: система як не зберігала файлів,
так і не зберігає. Тут проходить лише вказівник.

Revision ID: 011
Revises: 010
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "011"
down_revision: str | None = "010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # file_id у Telegram довгий і формат не гарантований — беремо із запасом
    op.add_column("deals", sa.Column("proof_file_id", sa.String(256), nullable=True))
    # photo | document — від цього залежить, яким методом пересилати
    op.add_column("deals", sa.Column("proof_kind", sa.String(16), nullable=True))
    # коли й що саме пішло клієнту — щоб було чим доводити при суперечці
    op.add_column("deals", sa.Column("sent_to_client_at", sa.DateTime(timezone=True)))
    op.add_column("deals", sa.Column("sent_to_client_msg_id", sa.BigInteger()))


def downgrade() -> None:
    for col in ("sent_to_client_msg_id", "sent_to_client_at", "proof_kind", "proof_file_id"):
        op.drop_column("deals", col)
