"""export_jobs: реестр фоновых XLSX-экспортов (R59).

Идемпотентность redelivery: R58 включил task_acks_late глобально, и
упавший воркер больше не теряет задачу — брокер доставляет её повторно.
Реестр хранит CAS-статус джобы (pending → running → done/failed): claim
одним UPDATE ... WHERE status='pending', повторная доставка того же
task_id видит не-pending и завершается no-op.

Revision ID: e1f2a3b4c5d6
Revises: c3d4e5f6a7b8
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e1f2a3b4c5d6"
down_revision: str | None = "c3d4e5f6a7b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "export_jobs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("platform", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_export_jobs_user_id", "export_jobs", ["user_id"])
    op.create_index("ix_export_jobs_created_at", "export_jobs", ["created_at"])
    op.create_index(
        "ix_export_jobs_user_created", "export_jobs", ["user_id", "created_at"]
    )
    op.create_index(
        "ix_export_jobs_status_created", "export_jobs", ["status", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_export_jobs_status_created", table_name="export_jobs")
    op.drop_index("ix_export_jobs_user_created", table_name="export_jobs")
    op.drop_index("ix_export_jobs_created_at", table_name="export_jobs")
    op.drop_index("ix_export_jobs_user_id", table_name="export_jobs")
    op.drop_table("export_jobs")
