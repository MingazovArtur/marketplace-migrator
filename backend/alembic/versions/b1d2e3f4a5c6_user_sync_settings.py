"""user_sync_settings + sync_runs (Коммит 15: планировщик синхронизации).

Opt-in по умолчанию выключено всё (расписание, TG, auto-commit — отдельный
явный consent). sync_runs — идемпотентность тика (user, platform, date) и
админ-список последних запусков.

Revision ID: b1d2e3f4a5c6
Revises: a9b0c1d2e3f4
Create Date: 2026-12-08
"""

import sqlalchemy as sa

from alembic import op

revision = "b1d2e3f4a5c6"
down_revision = "a9b0c1d2e3f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_sync_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column("preset", sa.String(10), nullable=False, server_default="daily"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("auto_commit", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("auto_commit_consent_at", sa.DateTime(), nullable=True),
        sa.Column("tg_chat_id", sa.String(32), nullable=True),
        sa.Column("tg_consent_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_user_sync_settings_id", "user_sync_settings", ["id"])
    op.create_index("ix_user_sync_settings_user_id", "user_sync_settings", ["user_id"])
    op.create_index(
        "uq_user_sync_settings", "user_sync_settings", ["user_id", "platform"], unique=True
    )

    op.create_table(
        "sync_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column("run_date", sa.String(10), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("changed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("artifact", sa.String(256), nullable=True),
        sa.Column("tg_sent", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_sync_runs_id", "sync_runs", ["id"])
    op.create_index("ix_sync_runs_user_id", "sync_runs", ["user_id"])
    op.create_index("ix_sync_runs_created_at", "sync_runs", ["created_at"])
    op.create_index(
        "uq_sync_run_day", "sync_runs", ["user_id", "platform", "run_date"], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_sync_run_day", table_name="sync_runs")
    op.drop_index("ix_sync_runs_created_at", table_name="sync_runs")
    op.drop_index("ix_sync_runs_user_id", table_name="sync_runs")
    op.drop_index("ix_sync_runs_id", table_name="sync_runs")
    op.drop_table("sync_runs")

    op.drop_index("uq_user_sync_settings", table_name="user_sync_settings")
    op.drop_index("ix_user_sync_settings_user_id", table_name="user_sync_settings")
    op.drop_index("ix_user_sync_settings_id", table_name="user_sync_settings")
    op.drop_table("user_sync_settings")
