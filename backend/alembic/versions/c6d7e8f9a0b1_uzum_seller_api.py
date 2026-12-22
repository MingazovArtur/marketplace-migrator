"""uzum seller open api (Коммит 14): credentials, jobs, write ledger, telemetry

Revision ID: c6d7e8f9a0b1
Revises: b3c4d5e6f7a8
Create Date: 2026-12-22

Таблицы интеграции Uzum Seller Open API (BYO-ключ пользователя,
прод-бета с контракт-тестами — docs/uzum-seller-api.md):

  uzum_credentials      — ключ продавца (MultiFernet, маска, статусы,
                          consent, shops_cache_at); UNIQUE user_id;
  uzum_jobs             — write-джобы с lease/CAS по образцу
                          export_jobs (attempt = токен доставки);
  uzum_write_ops        — ledger write-операций (идемпотентность
                          sha256, аудит включая skipped/blocked,
                          ретеншн 180 дней);
  uzum_api_observations — телеметрия вместо пробы живым ключом
                          (без ключей/PII/тел товаров, ретеншн 90 дней).
"""

import sqlalchemy as sa

from alembic import op

revision = "c6d7e8f9a0b1"
down_revision = "b3c4d5e6f7a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "uzum_credentials",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_enc", sa.String(length=512), nullable=False),
        sa.Column("token_last4", sa.String(length=8), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("shops_cache_at", sa.DateTime(), nullable=True),
        sa.Column("consent_at", sa.DateTime(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", name="uq_uzum_credentials_user"),
    )
    op.create_index("ix_uzum_credentials_id", "uzum_credentials", ["id"])
    op.create_index("ix_uzum_credentials_user_id", "uzum_credentials", ["user_id"])
    op.create_index("ix_uzum_credentials_status", "uzum_credentials", ["status"])

    op.create_table(
        "uzum_jobs",
        sa.Column("id", sa.String(length=48), nullable=False),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("shop_id", sa.BigInteger(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False, server_default="write"),
        sa.Column(
            "status", sa.String(length=16), nullable=False, server_default="preview"
        ),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_uzum_jobs_user_id", "uzum_jobs", ["user_id"])
    op.create_index("ix_uzum_jobs_user_created", "uzum_jobs", ["user_id", "created_at"])
    op.create_index("ix_uzum_jobs_status_created", "uzum_jobs", ["status", "created_at"])

    op.create_table(
        "uzum_write_ops",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("job_id", sa.String(length=48), nullable=False),
        sa.Column("field", sa.String(length=8), nullable=False),
        sa.Column("shop_id", sa.BigInteger(), nullable=True),
        sa.Column("product_id", sa.BigInteger(), nullable=True),
        sa.Column("sku_id", sa.BigInteger(), nullable=True),
        sa.Column("barcode", sa.String(length=32), nullable=True),
        sa.Column("old_value", sa.String(length=64), nullable=True),
        sa.Column("new_value", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("confirmed_guards", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(length=512), nullable=True),
        sa.Column("rolled_back_at", sa.DateTime(), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_uzum_write_op_idempotency"),
    )
    op.create_index("ix_uzum_write_ops_id", "uzum_write_ops", ["id"])
    op.create_index("ix_uzum_write_ops_user_id", "uzum_write_ops", ["user_id"])
    op.create_index("ix_uzum_write_ops_sku_id", "uzum_write_ops", ["sku_id"])
    op.create_index("ix_uzum_write_ops_user_created", "uzum_write_ops", ["user_id", "created_at"])
    op.create_index("ix_uzum_write_ops_job", "uzum_write_ops", ["job_id"])
    op.create_index("ix_uzum_write_ops_status", "uzum_write_ops", ["status"])

    op.create_table(
        "uzum_api_observations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id_hash", sa.String(length=16), nullable=False),
        sa.Column("endpoint", sa.String(length=64), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("bucket_snapshot", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_uzum_api_observations_id", "uzum_api_observations", ["id"])
    op.create_index("ix_uzum_api_observations_user_id_hash", "uzum_api_observations", ["user_id_hash"])
    op.create_index("ix_uzum_api_observations_created_at", "uzum_api_observations", ["created_at"])
    op.create_index(
        "ix_uzum_api_observations_status_created",
        "uzum_api_observations",
        ["status", "created_at"],
    )
    op.create_index("ix_uzum_api_observations_user", "uzum_api_observations", ["user_id_hash"])


def downgrade() -> None:
    op.drop_index("ix_uzum_api_observations_user", table_name="uzum_api_observations")
    op.drop_index(
        "ix_uzum_api_observations_status_created", table_name="uzum_api_observations"
    )
    op.drop_index(
        "ix_uzum_api_observations_created_at", table_name="uzum_api_observations"
    )
    op.drop_index(
        "ix_uzum_api_observations_user_id_hash", table_name="uzum_api_observations"
    )
    op.drop_index("ix_uzum_api_observations_id", table_name="uzum_api_observations")
    op.drop_table("uzum_api_observations")

    op.drop_index("ix_uzum_write_ops_status", table_name="uzum_write_ops")
    op.drop_index("ix_uzum_write_ops_job", table_name="uzum_write_ops")
    op.drop_index("ix_uzum_write_ops_user_created", table_name="uzum_write_ops")
    op.drop_index("ix_uzum_write_ops_sku_id", table_name="uzum_write_ops")
    op.drop_index("ix_uzum_write_ops_user_id", table_name="uzum_write_ops")
    op.drop_index("ix_uzum_write_ops_id", table_name="uzum_write_ops")
    op.drop_table("uzum_write_ops")

    op.drop_index("ix_uzum_jobs_status_created", table_name="uzum_jobs")
    op.drop_index("ix_uzum_jobs_user_created", table_name="uzum_jobs")
    op.drop_index("ix_uzum_jobs_user_id", table_name="uzum_jobs")
    op.drop_table("uzum_jobs")

    op.drop_index("ix_uzum_credentials_status", table_name="uzum_credentials")
    op.drop_index("ix_uzum_credentials_user_id", table_name="uzum_credentials")
    op.drop_index("ix_uzum_credentials_id", table_name="uzum_credentials")
    op.drop_table("uzum_credentials")
