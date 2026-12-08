"""kaspi_credentials — токены продавца Kaspi Shop API, BYO (Коммит 12).

Один активный токен на пользователя: зашифрован MultiFernet
(KASPI_TOKEN_ENC_KEY / KASPI_TOKEN_ENC_KEYS), наружу — только маска
«••••1234» и время последней живой проверки. revoke не удаляет строку
(revoked_at) — история сохраняется для аудита 152-ФЗ.

Требование к контуру: KASPI_API_ENABLED без ключей шифрования в проде
блокируется fail-fast (core/config.py ensure_production_security) —
токены продавцов не должны храниться открытым текстом ни при каких
конфигурациях.

Revision ID: f8a9b0c1d2e3
Revises: e6f7a8b9c0d1
Create Date: 2026-12-08
"""

import sqlalchemy as sa

from alembic import op

revision = "f8a9b0c1d2e3"
down_revision = "e6f7a8b9c0d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kaspi_credentials",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # MultiFernet-токен: "mf1:<fernet>" (может удлиняться при ротации ключей)
        sa.Column("token_enc", sa.String(512), nullable=False),
        sa.Column("masked_last4", sa.String(8), nullable=False, server_default=""),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("last_check_ok", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_kaspi_credentials_id", "kaspi_credentials", ["id"])
    op.create_index("ix_kaspi_credentials_user_id", "kaspi_credentials", ["user_id"])
    # Один ДЕЙСТВУЮЩИЙ токен на пользователя. Частичный уникальный индекс
    # (revoked_at IS NULL): отозванные строки истории ограничение не ломают.
    op.create_index(
        "uq_kaspi_credentials_active_user",
        "kaspi_credentials",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
        sqlite_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index("ix_kaspi_credentials_revoked_at", "kaspi_credentials", ["revoked_at"])


def downgrade() -> None:
    op.drop_index("ix_kaspi_credentials_revoked_at", table_name="kaspi_credentials")
    op.drop_index("uq_kaspi_credentials_active_user", table_name="kaspi_credentials")
    op.drop_index("ix_kaspi_credentials_user_id", table_name="kaspi_credentials")
    op.drop_index("ix_kaspi_credentials_id", table_name="kaspi_credentials")
    op.drop_table("kaspi_credentials")
