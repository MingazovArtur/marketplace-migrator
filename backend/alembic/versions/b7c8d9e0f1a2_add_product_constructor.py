"""products.constructor — JSON-колонка конструктора карточки (Коммит 16).

Карточки, созданные в веб-конструкторе (source='manual', status='draft'),
хранят словарь атрибутов выбранной площадки: {platform, category_code,
category_name, attributes{код: значение}, overrides}. Канонические поля
остаются в обычных колонках products; колонка nullable — товары,
созданные импортом, её не заполняют.

Revision ID: b7c8d9e0f1a2
Revises: a0b1c2d3e4f5
Create Date: 2026-12-06
"""

import sqlalchemy as sa

from alembic import op

revision = "b7c8d9e0f1a2"
down_revision = "a0b1c2d3e4f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # batch_alter_table: SQLite не умеет ADD COLUMN с JSON-типом напрямую
    # в старых версиях — batch-режим корректно обрабатывает оба диалекта
    # (sqlite + postgres), как в миграции a0b1c2d3e4f5.
    with op.batch_alter_table("products") as batch:
        batch.add_column(sa.Column("constructor", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("products") as batch:
        batch.drop_column("constructor")
