"""Словник сленгу та кандидати на поповнення.

Після цієї міграції терміни живуть у БД і редагуються без релізу.
Початкове наповнення береться з fxcore.extraction.seed.

Revision ID: 003
Revises: 002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "003"
down_revision: str | None = "002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "lexicon_terms",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("term", sa.String(64), nullable=False),
        sa.Column("term_norm", sa.String(64), nullable=False),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("maps_to", sa.String(32), nullable=False, server_default=""),
        sa.Column("bank_hint", sa.String(64)),
        sa.Column("weight", sa.Numeric(3, 2), nullable=False, server_default=sa.text("1.0")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("hit_count", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_by", sa.BigInteger(),
                  sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.UniqueConstraint("term_norm", "category", name="uq_lexicon"),
    )
    op.execute(
        "CREATE INDEX idx_lexicon_active ON lexicon_terms (category) WHERE is_active"
    )
    op.execute(
        "CREATE INDEX idx_lexicon_trgm ON lexicon_terms USING gin (term_norm gin_trgm_ops)"
    )
    op.execute(
        "CREATE TRIGGER trg_lexicon_updated BEFORE UPDATE ON lexicon_terms "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )

    op.create_table(
        "lexicon_candidates",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("term_norm", sa.String(64), nullable=False, unique=True),
        sa.Column("sample_texts", postgresql.ARRAY(sa.Text()), nullable=False,
                  server_default=sa.text("'{}'")),
        sa.Column("occurrences", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("suggested_category", sa.String(16)),
        sa.Column("dismissed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )
    op.execute(
        "CREATE INDEX idx_lex_cand ON lexicon_candidates (occurrences DESC) WHERE NOT dismissed"
    )

    # ── Початкове наповнення ──
    from fxcore.extraction.seed import as_rows

    rows = as_rows()
    if rows:
        op.bulk_insert(
            sa.table(
                "lexicon_terms",
                sa.column("term", sa.String),
                sa.column("term_norm", sa.String),
                sa.column("category", sa.String),
                sa.column("maps_to", sa.String),
                sa.column("bank_hint", sa.String),
                sa.column("weight", sa.Numeric),
            ),
            _dedup(rows),
        )


def _dedup(rows: list[dict]) -> list[dict]:
    """Прибирає повтори за (term_norm, category) — інакше впаде на unique."""
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for r in rows:
        key = (r["term_norm"], r["category"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def downgrade() -> None:
    op.drop_table("lexicon_candidates")
    op.drop_table("lexicon_terms")
