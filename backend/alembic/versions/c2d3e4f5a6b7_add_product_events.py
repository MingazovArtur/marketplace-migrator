"""product_events — журнал воронки публичного превью (Коммит 2)

Таблица под services/funnel.py: серверные события (public_upload,
public_parse_ok, public_claim_ok, …) и клиентские beacon-события
(preview_view, gate_click, register_from_public). Сводка —
GET /api/admin/funnel?days=N.

user_id → users.id ON DELETE SET NULL: удаление пользователя не стирает
метрику воронки. ip_hash — sha256(ip + SECRET_KEY)[:16] (сам IP не храним).

Идемпотентно: таблица создаётся только при отсутствии (sqlalchemy.inspect;
фикс ревью Коммита 2 — `from sqlalchemy import inspection` импортировал
МОДУЛЬ, и вызов inspection(conn) падал с TypeError на первом же
`alembic upgrade` в Docker/CI). Индексы по created_at/event/session_token/
user_id — под выборки сводки по дням.

Revision ID: c2d3e4f5a6b7
Revises: b8c9d0e1f2a3
Create Date: 2026-12-04
"""

import logging

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

logger = logging.getLogger(__name__)

# revision identifiers, used by Alembic.
revision = "c2d3e4f5a6b7"
down_revision = "b8c9d0e1f2a3"
branch_labels = None
depends_on = None

TABLE = "product_events"


def _table_exists(conn) -> bool:
    insp = inspect(conn)
    return insp.has_table(TABLE)


def upgrade() -> None:
    conn = op.get_bind()
    if _table_exists(conn):
        logger.info("Таблица %s уже существует — миграция пропущена", TABLE)
        return

    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("event", sa.String(40), nullable=False),
        sa.Column("session_token", sa.String(48), nullable=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("ip_hash", sa.String(16), nullable=True),
        sa.Column("props", sa.JSON(), nullable=True),
    )
    op.create_index(f"ix_{TABLE}_created_at", TABLE, ["created_at"])
    op.create_index(f"ix_{TABLE}_event", TABLE, ["event"])
    op.create_index(f"ix_{TABLE}_session_token", TABLE, ["session_token"])
    op.create_index(f"ix_{TABLE}_user_id", TABLE, ["user_id"])
    logger.info("Создана таблица %s (воронка публичного превью)", TABLE)


def downgrade() -> None:
    conn = op.get_bind()
    if not _table_exists(conn):
        return
    op.drop_index(f"ix_{TABLE}_user_id", table_name=TABLE)
    op.drop_index(f"ix_{TABLE}_session_token", table_name=TABLE)
    op.drop_index(f"ix_{TABLE}_event", table_name=TABLE)
    op.drop_index(f"ix_{TABLE}_created_at", table_name=TABLE)
    op.drop_table(TABLE)
