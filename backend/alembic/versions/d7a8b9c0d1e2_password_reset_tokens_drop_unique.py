"""review-30, K-1: password_reset_tokens — убрать UNIQUE на user_id

Таблица задумана как история токенов (created_at/used_at), но UNIQUE(user_id)
разрешал существование только ОДНОЙ строки на пользователя за всё время:
второй запрос сброса пароля падал с IntegrityError (старые токены помечаются
used_at, а не удаляются). Активный токен по-прежнему один — старые помечаются
used_at при генерации нового (services/email_service.generate_reset_token).

Ограничение создано миграциями f862db70d068; здесь снимаем его.
Идемпотентно: ищем UNIQUE-ограничения по user_id и удаляем только их.
token_hash остаётся UNIQUE (защита от коллизий/подбора).

Revision ID: d7a8b9c0d1e2
Revises: f3b4c5d6e7f8
Create Date: 2026-12-02
"""

import logging

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

logger = logging.getLogger(__name__)

# revision identifiers, used by Alembic.
revision = "d7a8b9c0d1e2"
down_revision = "f3b4c5d6e7f8"
branch_labels = None
depends_on = None

TABLE = "password_reset_tokens"


def _unique_constraints_on_user_id(conn) -> list[str]:
    """Имена UNIQUE-ограничений, действующих на колонку user_id."""
    rows = conn.execute(
        text(
            """
            SELECT con.conname
            FROM pg_constraint con
            JOIN pg_class rel ON rel.oid = con.conrelid
            WHERE con.contype = 'u'
              AND rel.relname = :table
              AND con.conkey = ARRAY[
                  (SELECT attnum FROM pg_attribute
                   WHERE attrelid = con.conrelid AND attname = 'user_id')
              ]
            """
        ),
        {"table": TABLE},
    ).fetchall()
    return [r[0] for r in rows]


def upgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        # SQLite (разработка): схема создаётся из models.py без unique — не трогаем
        logger.info("K-1: dialect=%s — снятие UNIQUE пропущено (только PostgreSQL)", conn.dialect.name)
        return

    # Обычный индекс на замену уникальному (models.py: index=True)
    op.create_index("ix_password_reset_tokens_user_id", TABLE, ["user_id"])

    for conname in _unique_constraints_on_user_id(conn):
        op.drop_constraint(conname, TABLE, type_="unique")
        logger.info("K-1: снято UNIQUE-ограничение %s на %s.user_id", conname, TABLE)


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        return

    # Возвращаем ограничение. Если история уже накопила несколько строк на
    # пользователя — сначала оставляем по одной (самой свежей неиспользованной
    # либо последней), иначе CREATE UNIQUE не пройдёт.
    conn.execute(
        text(
            f"""
            DELETE FROM {TABLE} a
            USING {TABLE} b
            WHERE a.id < b.id AND a.user_id = b.user_id
            """
        )
    )
    op.drop_index("ix_password_reset_tokens_user_id", table_name=TABLE)

    op.create_unique_constraint(
        f"uq_{TABLE}_user_id", TABLE, ["user_id"]
    )
