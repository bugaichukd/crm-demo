"""Дозволити повторні появи того самого файлу.

Констрейнт (chat_id, sha256) не давав зберегти чек, надісланий удруге в тому ж
чаті — і тим самим знищував саме ту інформацію, заради якої будується детект
повторно використаних чеків.

Ідемпотентність від повторної доставки апдейтів забезпечується рівнем вище:
tg_messages має unique (chat_id, tg_message_id), і дубль апдейту не доходить
до створення вкладення.

Revision ID: 002
Revises: 001
"""

from collections.abc import Sequence

from alembic import op

revision: str = "002"
down_revision: str | None = "001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("uq_attachment_sha", "attachments", type_="unique")

    # одне вкладення на повідомлення — захист від подвійної обробки того самого
    # апдейту, але той самий файл вільно з'являється в різних повідомленнях
    op.create_unique_constraint(
        "uq_attachment_message", "attachments", ["message_id", "sha256"]
    )

    # лічильник повторів — заповнюється при вставці, видно одразу в картці угоди
    op.execute("ALTER TABLE attachments ADD COLUMN seen_count INTEGER NOT NULL DEFAULT 1")

    # прискорює пошук попередніх появ файлу
    op.execute("CREATE INDEX IF NOT EXISTS idx_att_sha_time ON attachments (sha256, created_at)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_att_sha_time")
    op.execute("ALTER TABLE attachments DROP COLUMN IF EXISTS seen_count")
    op.drop_constraint("uq_attachment_message", "attachments", type_="unique")
    op.create_unique_constraint("uq_attachment_sha", "attachments", ["chat_id", "sha256"])
