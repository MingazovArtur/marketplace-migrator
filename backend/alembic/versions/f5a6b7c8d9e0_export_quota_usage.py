"""export_quota_usage + export_quota_items — бесплатный лимит выгрузок (Коммит 10).

Пара таблиц под services/export_quota.py (quota-заглушка Uzum):
  - export_quota_usage (user_id, month 'YYYY-MM', sku_count) — агрегат
    израсходованного лимита за месяц;
  - export_quota_items (user_id, month, platform, product_id) — дедуп-журнал
    пар (товар, площадка): повторная выгрузка того же товара в том же
    месяце не списывает лимит; UNIQUE-индекс гасит и гонки параллельных
    выгрузок (проигравший INSERT = IntegrityError = уже списано).

Коммит 11 (Kaspi) миграцией разовьёт схему: платформа станет измерением
в usage-агрегате. user_id ON DELETE CASCADE — квота живёт вместе с
аккаунтом (в отличие от метрики воронки).

Revision ID: f5a6b7c8d9e0
Revises: c2d3e4f5a6b7
Create Date: 2026-12-05
"""

import sqlalchemy as sa

from alembic import op

revision = "f5a6b7c8d9e0"
down_revision = "c2d3e4f5a6b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "export_quota_usage",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("month", sa.String(length=7), nullable=False),
        sa.Column("sku_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("user_id", "month", name="uq_export_quota_usage"),
    )
    op.create_index("ix_export_quota_usage_user_id", "export_quota_usage", ["user_id"])
    op.create_index("ix_export_quota_usage_month", "export_quota_usage", ["month"])

    op.create_table(
        "export_quota_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("month", sa.String(length=7), nullable=False),
        sa.Column("platform", sa.String(length=20), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint(
            "user_id", "month", "platform", "product_id", name="uq_export_quota_item"
        ),
    )
    op.create_index("ix_export_quota_items_user_id", "export_quota_items", ["user_id"])
    op.create_index("ix_export_quota_items_month", "export_quota_items", ["month"])
    op.create_index("ix_export_quota_items_platform", "export_quota_items", ["platform"])
    op.create_index("ix_export_quota_items_product_id", "export_quota_items", ["product_id"])


def downgrade() -> None:
    op.drop_index("ix_export_quota_items_product_id", table_name="export_quota_items")
    op.drop_index("ix_export_quota_items_platform", table_name="export_quota_items")
    op.drop_index("ix_export_quota_items_month", table_name="export_quota_items")
    op.drop_index("ix_export_quota_items_user_id", table_name="export_quota_items")
    op.drop_table("export_quota_items")
    op.drop_index("ix_export_quota_usage_month", table_name="export_quota_usage")
    op.drop_index("ix_export_quota_usage_user_id", table_name="export_quota_usage")
    op.drop_table("export_quota_usage")
