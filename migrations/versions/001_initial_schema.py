"""Початкова схема: користувачі, чати, повідомлення, угоди, чеки.

Розширення (vector, pg_trgm, unaccent, pgcrypto) ставляться в infra/postgres/init.sql,
бо для CREATE EXTENSION потрібен superuser.

Revision ID: 001
Revises:
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# ── Визначення enum-типів ────────────────────────────────────────────────────
ENUMS: dict[str, tuple[str, ...]] = {
    "user_role": ("ADMIN", "HEAD", "MANAGER", "VIEWER"),
    "deal_status": ("NEW", "REQUIRES_REVIEW", "IN_PROGRESS", "DONE", "CANCELLED", "SPAM"),
    "operation_type": ("EXCHANGE", "CASHOUT", "TRANSFER", "DEPOSIT", "WITHDRAW", "UNKNOWN"),
    "payment_method": (
        "CASH", "BANK_UAH", "CARD", "IBAN", "USDT_TRC20", "USDT_ERC20",
        "USDT_BEP20", "BTC", "OTHER_CRYPTO", "SWIFT", "UNKNOWN",
    ),
    "review_reason": (
        "LOW_CONFIDENCE", "SUSPICIOUS_RECEIPT", "INCOMPLETE", "RATE_ANOMALY",
        "CONFLICTING_UPDATE", "HIGH_VALUE", "AI_FAILURE", "MANUAL",
    ),
    "field_source": ("AI", "HUMAN", "RULE", "IMPORT"),
    "ocr_status": ("PENDING", "PROCESSING", "DONE", "FAILED", "SKIPPED"),
}


def _enum(name: str) -> postgresql.ENUM:
    """Посилання на вже створений тип — без спроби створити його ще раз."""
    return postgresql.ENUM(*ENUMS[name], name=name, create_type=False)


def upgrade() -> None:
    # ── enum-типи ──
    for name, values in ENUMS.items():
        vals = ", ".join(f"'{v}'" for v in values)
        op.execute(f"CREATE TYPE {name} AS ENUM ({vals})")

    # ── тригер оновлення updated_at ──
    op.execute(
        """
        CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )

    # ── users ──
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("full_name", sa.String(255), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", _enum("user_role"), nullable=False, server_default="MANAGER"),
        sa.Column("tg_user_id", sa.BigInteger(), unique=True),
        sa.Column("tg_username", sa.String(64)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("mfa_secret", sa.String(64)),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.Column("failed_logins", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )
    op.execute(
        "CREATE TRIGGER trg_users_updated BEFORE UPDATE ON users "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )

    # ── sessions ──
    op.create_table(
        "sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", sa.BigInteger(),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("ip", postgresql.INET()),
        sa.Column("user_agent", sa.String(512)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )
    op.execute(
        "CREATE INDEX idx_sessions_user ON sessions (user_id) WHERE revoked_at IS NULL"
    )
    op.create_index("idx_sessions_expire", "sessions", ["expires_at"])

    # ── tg_chats ──
    op.create_table(
        "tg_chats",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("tg_chat_id", sa.BigInteger(), nullable=False, unique=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("chat_type", sa.String(32), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("city_hint", sa.String(64)),
        sa.Column("default_assignee_id", sa.BigInteger(),
                  sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("alert_chat_id", sa.BigInteger()),
        sa.Column("window_size", sa.SmallInteger(), nullable=False, server_default=sa.text("25")),
        sa.Column("debounce_seconds", sa.SmallInteger(), nullable=False,
                  server_default=sa.text("20")),
        sa.Column("settings", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("last_message_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )
    op.execute(
        "CREATE TRIGGER trg_chats_updated BEFORE UPDATE ON tg_chats "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )

    # ── tg_messages ──
    op.create_table(
        "tg_messages",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("chat_id", sa.BigInteger(),
                  sa.ForeignKey("tg_chats.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tg_message_id", sa.BigInteger(), nullable=False),
        sa.Column("tg_user_id", sa.BigInteger()),
        sa.Column("sender_name", sa.String(255)),
        sa.Column("sender_username", sa.String(64)),
        sa.Column("text", sa.Text()),
        sa.Column("text_normalized", sa.Text()),
        sa.Column("reply_to_tg_id", sa.BigInteger()),
        sa.Column("thread_key", sa.String(64), nullable=False, server_default=sa.text("'main'")),
        sa.Column("media_group_id", sa.String(64)),
        sa.Column("has_media", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("media_type", sa.String(32)),
        sa.Column("is_edited", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_noise", sa.Boolean()),
        sa.Column("signal_score", sa.Numeric(4, 3)),
        sa.Column("gate_reasons", postgresql.ARRAY(sa.Text())),
        sa.Column("raw", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.UniqueConstraint("chat_id", "tg_message_id", name="uq_tg_message"),
    )
    op.create_index("idx_msg_chat_time", "tg_messages", ["chat_id", sa.text("sent_at DESC")])
    op.create_index("idx_msg_thread", "tg_messages",
                    ["chat_id", "thread_key", sa.text("sent_at DESC")])
    op.execute("CREATE INDEX idx_msg_pending ON tg_messages (id) WHERE is_noise IS NULL")
    op.execute(
        "CREATE INDEX idx_msg_trgm ON tg_messages USING gin (text_normalized gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX idx_msg_media_grp ON tg_messages (media_group_id) "
        "WHERE media_group_id IS NOT NULL"
    )

    # ── deals ──
    op.create_table(
        "deals",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("public_no", sa.String(16), nullable=False, unique=True),
        sa.Column("chat_id", sa.BigInteger(),
                  sa.ForeignKey("tg_chats.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("thread_key", sa.String(64), nullable=False, server_default=sa.text("'main'")),
        sa.Column("status", _enum("deal_status"), nullable=False, server_default="NEW"),
        sa.Column("review_reasons", postgresql.ARRAY(_enum("review_reason")),
                  nullable=False, server_default=sa.text("'{}'")),
        sa.Column("operation_type", _enum("operation_type"), nullable=False,
                  server_default="UNKNOWN"),
        sa.Column("from_currency", sa.String(3)),
        sa.Column("from_amount", sa.Numeric(20, 4)),
        sa.Column("from_method", _enum("payment_method"), nullable=False, server_default="UNKNOWN"),
        sa.Column("from_bank_hint", sa.String(64)),
        sa.Column("to_currency", sa.String(3)),
        sa.Column("to_amount", sa.Numeric(20, 4)),
        sa.Column("to_method", _enum("payment_method"), nullable=False, server_default="UNKNOWN"),
        sa.Column("to_bank_hint", sa.String(64)),
        sa.Column("rate", sa.Numeric(20, 8)),
        sa.Column("rate_direction", sa.String(16)),
        sa.Column("commission", sa.Numeric(20, 4)),
        sa.Column("city", sa.String(64)),
        sa.Column("city_from", sa.String(64)),
        sa.Column("city_to", sa.String(64)),
        sa.Column("requisites", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("counterparty_name", sa.String(255)),
        sa.Column("counterparty_tg_id", sa.BigInteger()),
        sa.Column("confidence_score", sa.Numeric(4, 3), nullable=False,
                  server_default=sa.text("0")),
        sa.Column("ai_summary", sa.Text()),
        sa.Column("raw_extraction", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("assignee_id", sa.BigInteger(),
                  sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("priority", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("due_at", sa.DateTime(timezone=True)),
        sa.Column("tags", postgresql.ARRAY(sa.Text()), nullable=False,
                  server_default=sa.text("'{}'")),
        sa.Column("created_by_ai", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_by_user_id", sa.BigInteger(),
                  sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("revision", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("first_message_id", sa.BigInteger(),
                  sa.ForeignKey("tg_messages.id", ondelete="SET NULL")),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("taken_at", sa.DateTime(timezone=True)),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("close_note", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint("confidence_score BETWEEN 0 AND 1", name="ck_confidence"),
        sa.CheckConstraint("from_amount IS NULL OR from_amount > 0", name="ck_from_amount"),
        sa.CheckConstraint("to_amount IS NULL OR to_amount > 0", name="ck_to_amount"),
        sa.CheckConstraint("rate IS NULL OR rate > 0", name="ck_rate"),
        sa.CheckConstraint(
            "(status IN ('DONE','CANCELLED','SPAM') AND closed_at IS NOT NULL) "
            "OR (status NOT IN ('DONE','CANCELLED','SPAM') AND closed_at IS NULL)",
            name="ck_closed_consistency",
        ),
    )
    op.execute(
        "CREATE TRIGGER trg_deals_updated BEFORE UPDATE ON deals "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )

    # ★ Головний антидублікатний констрейнт:
    # не більше однієї ВІДКРИТОЇ угоди на (чат, reply-гілка).
    op.execute(
        """
        CREATE UNIQUE INDEX uq_open_deal_per_thread
            ON deals (chat_id, thread_key)
            WHERE status IN ('NEW', 'REQUIRES_REVIEW', 'IN_PROGRESS')
        """
    )
    op.create_index("idx_deals_board", "deals",
                    ["status", sa.text("priority DESC"), sa.text("last_activity_at DESC")])
    op.execute(
        "CREATE INDEX idx_deals_assignee ON deals (assignee_id, status) "
        "WHERE status IN ('NEW','REQUIRES_REVIEW','IN_PROGRESS')"
    )
    op.create_index("idx_deals_chat", "deals", ["chat_id", sa.text("created_at DESC")])
    op.execute(
        "CREATE INDEX idx_deals_review ON deals (created_at DESC) "
        "WHERE status = 'REQUIRES_REVIEW'"
    )
    op.execute("CREATE INDEX idx_deals_tags ON deals USING gin (tags)")
    op.execute("CREATE INDEX idx_deals_requisites ON deals USING gin (requisites jsonb_path_ops)")

    # читабельний номер угоди: A-1000, A-1001, ...
    op.execute("CREATE SEQUENCE deal_public_seq START 1000")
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
    op.execute(
        "CREATE TRIGGER trg_deal_public_no BEFORE INSERT ON deals "
        "FOR EACH ROW EXECUTE FUNCTION gen_public_no()"
    )

    # ── deal_field_sources ──
    op.create_table(
        "deal_field_sources",
        sa.Column("deal_id", sa.BigInteger(),
                  sa.ForeignKey("deals.id", ondelete="CASCADE"), nullable=False),
        sa.Column("field_name", sa.String(64), nullable=False),
        sa.Column("source", _enum("field_source"), nullable=False),
        sa.Column("locked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("actor_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("set_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("deal_id", "field_name"),
    )

    # ── deal_revisions ──
    op.create_table(
        "deal_revisions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("deal_id", sa.BigInteger(),
                  sa.ForeignKey("deals.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_no", sa.Integer(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("diff", postgresql.JSONB(), nullable=False),
        sa.Column("source", _enum("field_source"), nullable=False),
        sa.Column("actor_user_id", sa.BigInteger(),
                  sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("inference_id", sa.BigInteger()),
        sa.Column("trigger_msg_id", sa.BigInteger(),
                  sa.ForeignKey("tg_messages.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.UniqueConstraint("deal_id", "revision_no", name="uq_deal_revision"),
    )
    op.create_index("idx_revisions_deal", "deal_revisions",
                    ["deal_id", sa.text("revision_no DESC")])

    # ── deal_messages ──
    op.create_table(
        "deal_messages",
        sa.Column("deal_id", sa.BigInteger(),
                  sa.ForeignKey("deals.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_id", sa.BigInteger(),
                  sa.ForeignKey("tg_messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("contribution", sa.String(16)),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("deal_id", "message_id"),
    )
    op.create_index("idx_deal_messages_msg", "deal_messages", ["message_id"])

    # ── attachments ──
    op.create_table(
        "attachments",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("deal_id", sa.BigInteger(), sa.ForeignKey("deals.id", ondelete="SET NULL")),
        sa.Column("message_id", sa.BigInteger(),
                  sa.ForeignKey("tg_messages.id", ondelete="SET NULL")),
        sa.Column("chat_id", sa.BigInteger(),
                  sa.ForeignKey("tg_chats.id", ondelete="CASCADE"), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("thumb_key", sa.String(512)),
        sa.Column("mime_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("width", sa.Integer()),
        sa.Column("height", sa.Integer()),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("phash", sa.String(16)),
        sa.Column("exif", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("ocr_status", _enum("ocr_status"), nullable=False, server_default="PENDING"),
        sa.Column("ocr_text", sa.Text()),
        sa.Column("ocr_boxes", postgresql.JSONB()),
        sa.Column("extraction", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("vlm_confidence", sa.Numeric(4, 3)),
        sa.Column("suspicious", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("suspicious_flags", postgresql.ARRAY(sa.Text()), nullable=False,
                  server_default=sa.text("'{}'")),
        sa.Column("blur_score", sa.Numeric(10, 2)),
        sa.Column("ela_score", sa.Numeric(10, 4)),
        sa.Column("duplicate_of_id", sa.BigInteger(),
                  sa.ForeignKey("attachments.id", ondelete="SET NULL")),
        sa.Column("error", sa.Text()),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.UniqueConstraint("chat_id", "sha256", name="uq_attachment_sha"),
    )
    op.create_index("idx_att_deal", "attachments", ["deal_id"])
    op.execute(
        "CREATE INDEX idx_att_pending ON attachments (created_at) WHERE ocr_status = 'PENDING'"
    )
    op.execute(
        "CREATE INDEX idx_att_suspicious ON attachments (created_at DESC) WHERE suspicious"
    )
    op.create_index("idx_att_sha_global", "attachments", ["sha256"])
    op.create_index("idx_att_phash", "attachments", ["phash"])
    op.execute(
        "CREATE INDEX idx_att_extraction ON attachments USING gin (extraction jsonb_path_ops)"
    )


def downgrade() -> None:
    for table in (
        "attachments", "deal_messages", "deal_revisions", "deal_field_sources",
        "deals", "tg_messages", "tg_chats", "sessions", "users",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")

    op.execute("DROP SEQUENCE IF EXISTS deal_public_seq")
    op.execute("DROP FUNCTION IF EXISTS gen_public_no() CASCADE")
    op.execute("DROP FUNCTION IF EXISTS set_updated_at() CASCADE")

    for name in ENUMS:
        op.execute(f"DROP TYPE IF EXISTS {name}")
