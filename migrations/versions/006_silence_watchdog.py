"""Позначка про сповіщення щодо тиші в чаті.

Потрібна, щоб не слати оператору те саме попередження кожні дві хвилини:
одне сповіщення на один епізод мовчання.

Revision ID: 006
Revises: 005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "006"
down_revision: str | None = "005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tg_chats",
        sa.Column("silence_alert_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tg_chats", "silence_alert_at")
