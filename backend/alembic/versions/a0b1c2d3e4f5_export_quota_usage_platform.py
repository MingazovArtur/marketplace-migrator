"""export_quota_usage: платформа — измерение агрегата (Коммит 10.1).

Реестр схемы квоты (docs/engineering.md, раздел 15): usage — агрегат
(user, month, platform), items — unique (user, product, platform, month).
Коммит 10 завёл usage без platform; здесь добавляем колонку и переносим
UNIQUE (user_id, month) → (user_id, month, platform), как заранее
обещал docstring миграции f5a6b7c8d9e0. Коммит 11 (Kaspi) добавит лимит
одной строкой в PLATFORM_LIMITS — без новых миграций.

Существующие строки (если успели появиться в проде) — сплошь uzum:
переносим с server_default='uzum'. batch_alter_table — совместимо
с sqlite (пересоздание таблицы) и postgres (обычный ALTER).

Revision ID: a0b1c2d3e4f5
Revises: f5a6b7c8d9e0
Create Date: 2026-12-06
"""

import sqlalchemy as sa

from alembic import op

revision = "a0b1c2d3e4f5"
down_revision = "f5a6b7c8d9e0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("export_quota_usage") as batch:
        batch.add_column(
            sa.Column("platform", sa.String(length=20), nullable=False, server_default="uzum")
        )
        batch.drop_constraint("uq_export_quota_usage", type_="unique")
        batch.create_unique_constraint("uq_export_quota_usage", ["user_id", "month", "platform"])
    op.create_index("ix_export_quota_usage_platform", "export_quota_usage", ["platform"])


def downgrade() -> None:
    op.drop_index("ix_export_quota_usage_platform", table_name="export_quota_usage")
    with op.batch_alter_table("export_quota_usage") as batch:
        batch.drop_constraint("uq_export_quota_usage", type_="unique")
        batch.create_unique_constraint("uq_export_quota_usage", ["user_id", "month"])
        batch.drop_column("platform")
