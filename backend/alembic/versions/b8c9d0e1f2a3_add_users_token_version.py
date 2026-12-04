"""users.token_version — версия сессий (В-1 постмортема ревью 03.12)

Смена пароля по токену из письма раньше НЕ отзывала уже выданные
access-JWT: украденный токен продолжал работать до 24 часов (ACCESS_TOKEN_
EXPIRE_MINUTES). Колонка token_version кладётся в JWT (claim "ver") при
логине и сверяется в get_current_user; reset-password инкрементирует её —
все старые токены умирают немедленно.

Идемпотентно: колонка добавляется только при отсутствии (information_schema).
Server default 0 — все существующие пользователи начинают с версии 0,
их текущие токены (claim ver отсутствует → трактуется как 0) остаются валидными
до первой смены пароля. Только PostgreSQL: в SQLite-режиме разработки схема
создаётся из models.py (как в миграции K-1 d7a8b9c0d1e2).

Revision ID: b8c9d0e1f2a3
Revises: d7a8b9c0d1e2
Create Date: 2026-12-04
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import text

from alembic import op

logger = logging.getLogger(__name__)

# revision identifiers, used by Alembic.
revision: str = "b8c9d0e1f2a3"
down_revision: str | None = "d7a8b9c0d1e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _column_exists(conn) -> bool:
    """Есть ли уже users.token_version (information_schema — PostgreSQL)."""
    return bool(
        conn.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'users' AND column_name = 'token_version'
                )
                """
            )
        ).scalar()
    )


def upgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        logger.info(
            "В-1: dialect=%s — добавление token_version пропущено "
            "(только PostgreSQL; в SQLite схема создаётся из models.py)",
            conn.dialect.name,
        )
        return

    if _column_exists(conn):
        logger.info("В-1: users.token_version уже существует — пропуск")
        return

    # NOT NULL + server_default: одна фаза, без промежуточного nullable
    # (ALTER ... ADD COLUMN ... NOT NULL DEFAULT 0 в PostgreSQL не
    # перезаписывает таблицу — быстрый path с PG11+).
    op.add_column(
        "users",
        sa.Column(
            "token_version",
            sa.Integer(),
            nullable=False,
            server_default=text("0"),
        ),
    )


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        logger.info("В-1 downgrade: dialect=%s — пропуск", conn.dialect.name)
        return
    op.drop_column("users", "token_version")
