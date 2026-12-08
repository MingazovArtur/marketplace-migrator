"""kaspi_write_ops + feed tokens + pricelist state (Коммит 13).

Ledger создания карточек через Kaspi Shop API: идемпотентность
sha256(user, sku, barcode, body-hash, UTC-день), retry ≤ 5 только failed,
rollback-инструкции (API не удаляет карточки — гайд §8), ретеншн 180 дней.
Плюс: токены публичного авто-feed (sha256, opt-in consent) и состояние
последнего собранного нами прайс-листа (база диффа preview).

Revision ID: a9b0c1d2e3f4
Revises: f8a9b0c1d2e3
Create Date: 2026-12-08
"""

import sqlalchemy as sa

from alembic import op

revision = "a9b0c1d2e3f4"
down_revision = "f8a9b0c1d2e3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kaspi_write_ops",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("job_id", sa.String(48), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=True),
        sa.Column("sku", sa.String(64), nullable=False),
        sa.Column("barcode", sa.String(32), nullable=True),
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("import_code", sa.String(128), nullable=True),
        sa.Column("import_state", sa.String(32), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("confirmed_guards", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(512), nullable=True),
        sa.Column("rolled_back_at", sa.DateTime(), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_kaspi_write_ops_id", "kaspi_write_ops", ["id"])
    op.create_index("ix_kaspi_write_ops_user_id", "kaspi_write_ops", ["user_id"])
    op.create_index("ix_kaspi_write_ops_product_id", "kaspi_write_ops", ["product_id"])
    op.create_index("ix_kaspi_write_ops_created_at", "kaspi_write_ops", ["created_at"])
    op.create_index("ix_kaspi_write_ops_status", "kaspi_write_ops", ["status"])
    op.create_index("ix_kaspi_write_ops_job_id", "kaspi_write_ops", ["job_id"])
    op.create_index(
        "uq_kaspi_write_op_idempotency", "kaspi_write_ops", ["idempotency_key"], unique=True
    )
    op.create_index(
        "ix_kaspi_write_ops_user_created", "kaspi_write_ops", ["user_id", "created_at"]
    )

    op.create_table(
        "kaspi_feed_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("consent_at", sa.DateTime(), nullable=True),
        sa.Column("company", sa.String(256), nullable=True),
        sa.Column("merchantid", sa.String(64), nullable=True),
        sa.Column("last_fetched_at", sa.DateTime(), nullable=True),
        sa.Column("fetch_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_kaspi_feed_tokens_id", "kaspi_feed_tokens", ["id"])
    op.create_index("ix_kaspi_feed_tokens_user_id", "kaspi_feed_tokens", ["user_id"])
    op.create_index(
        "uq_kaspi_feed_token_hash", "kaspi_feed_tokens", ["token_hash"], unique=True
    )

    op.create_table(
        "kaspi_pricelist_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rows", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_kaspi_pricelist_state_id", "kaspi_pricelist_state", ["id"])
    op.create_index(
        "ix_kaspi_pricelist_state_user_id", "kaspi_pricelist_state", ["user_id"]
    )
    op.create_index(
        "uq_kaspi_pricelist_state_user", "kaspi_pricelist_state", ["user_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_kaspi_pricelist_state_user", table_name="kaspi_pricelist_state")
    op.drop_index("ix_kaspi_pricelist_state_user_id", table_name="kaspi_pricelist_state")
    op.drop_index("ix_kaspi_pricelist_state_id", table_name="kaspi_pricelist_state")
    op.drop_table("kaspi_pricelist_state")

    op.drop_index("uq_kaspi_feed_token_hash", table_name="kaspi_feed_tokens")
    op.drop_index("ix_kaspi_feed_tokens_user_id", table_name="kaspi_feed_tokens")
    op.drop_index("ix_kaspi_feed_tokens_id", table_name="kaspi_feed_tokens")
    op.drop_table("kaspi_feed_tokens")

    op.drop_index("ix_kaspi_write_ops_user_created", table_name="kaspi_write_ops")
    op.drop_index("uq_kaspi_write_op_idempotency", table_name="kaspi_write_ops")
    op.drop_index("ix_kaspi_write_ops_job_id", table_name="kaspi_write_ops")
    op.drop_index("ix_kaspi_write_ops_status", table_name="kaspi_write_ops")
    op.drop_index("ix_kaspi_write_ops_created_at", table_name="kaspi_write_ops")
    op.drop_index("ix_kaspi_write_ops_product_id", table_name="kaspi_write_ops")
    op.drop_index("ix_kaspi_write_ops_user_id", table_name="kaspi_write_ops")
    op.drop_index("ix_kaspi_write_ops_id", table_name="kaspi_write_ops")
    op.drop_table("kaspi_write_ops")
