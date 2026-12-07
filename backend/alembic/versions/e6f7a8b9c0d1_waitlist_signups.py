"""waitlist_signups — лист ожидания платных паков (Дельта 11.3, находка M2).

До 11.3 email с формы /pricing писался beacon-ом в product_events.props
(аналитическая таблица без consent/retention, публичный эндпоинт — возможна
инъекция чужих email). Теперь email живёт в выделенной таблице с датой
согласия (consent_at) и меткой кампании (utm); в аналитике остаётся только
псевдоним email_hash. Retention/purge — docs/engineering.md §19, политика
/privacy: ≤ 12 месяцев, удаление по запросу (scripts/purge_waitlist.py).

Revision ID: e6f7a8b9c0d1
Revises: c4d5e6f7a8b9
Create Date: 2026-12-08
"""

import sqlalchemy as sa

from alembic import op

revision = "e6f7a8b9c0d1"
down_revision = "c4d5e6f7a8b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "waitlist_signups",
        sa.Column("id", sa.Integer(), primary_key=True),
        # Нормализованный адрес (strip + lower): уникальность = идемпотентность
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column(
            "consent_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column("utm", sa.JSON(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
    )
    op.create_index("ix_waitlist_signups_id", "waitlist_signups", ["id"])
    op.create_index("ix_waitlist_signups_email", "waitlist_signups", ["email"], unique=True)
    op.create_index("ix_waitlist_signups_created_at", "waitlist_signups", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_waitlist_signups_created_at", table_name="waitlist_signups")
    op.drop_index("ix_waitlist_signups_email", table_name="waitlist_signups")
    op.drop_index("ix_waitlist_signups_id", table_name="waitlist_signups")
    op.drop_table("waitlist_signups")
