"""kaspi_catalog_items — снапшот каталога продавца на Kaspi (Коммит 11).

Источник строк — Excel-прайс-лист, выгруженный из кабинета Kaspi
(Управление товарами → Прайс-лист). Снапшот нужен файловой полосе
(services/kaspi_file_lane.py) для матчинга наших товаров к существующим
карточкам (анти-дубли, гайд §6/§7.2) и delist-guard (§5.2: товары,
отсутствующие в прайс-листе, снимаются с продажи).

Одна актуальная версия на пользователя: upload заменяет снапшот целиком.

Revision ID: c4d5e6f7a8b9
Revises: b7c8d9e0f1a2
Create Date: 2026-12-07
"""

import sqlalchemy as sa

from alembic import op

revision = "c4d5e6f7a8b9"
down_revision = "b7c8d9e0f1a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kaspi_catalog_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sku", sa.String(64), nullable=False),
        sa.Column("model", sa.String(512), nullable=True),
        sa.Column("brand", sa.String(256), nullable=True),
        sa.Column("price", sa.Integer(), nullable=True),
        sa.Column("pp", sa.JSON(), nullable=True),
        sa.Column("preorder", sa.Integer(), nullable=True),
        sa.Column(
            "uploaded_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
    )
    op.create_index("ix_kaspi_catalog_items_user_id", "kaspi_catalog_items", ["user_id"])
    op.create_index("ix_kaspi_catalog_items_sku", "kaspi_catalog_items", ["sku"])
    op.create_index("ix_kaspi_catalog_items_uploaded_at", "kaspi_catalog_items", ["uploaded_at"])
    op.create_unique_constraint("uq_kaspi_catalog_item", "kaspi_catalog_items", ["user_id", "sku"])


def downgrade() -> None:
    op.drop_constraint("uq_kaspi_catalog_item", "kaspi_catalog_items", type_="unique")
    op.drop_index("ix_kaspi_catalog_items_uploaded_at", table_name="kaspi_catalog_items")
    op.drop_index("ix_kaspi_catalog_items_sku", table_name="kaspi_catalog_items")
    op.drop_index("ix_kaspi_catalog_items_user_id", table_name="kaspi_catalog_items")
    op.drop_table("kaspi_catalog_items")
