"""product_cert_docs (Коммит 17: чеклист сертификатов перед выгрузкой).

Статусы per-product документов подтверждения соответствия
(have|missing|unknown|not_required + номер/срок), upsert из
PATCH /api/products/{id}/certs. Требуемые документы выводятся из
ТН ВЭД по снапшоту static/cert_rules.json — здесь только статусы.

Revision ID: c3d4e5f6a7b8
Revises: b1d2e3f4a5c6
Create Date: 2026-12-08
"""

import sqlalchemy as sa

from alembic import op

revision = "c3d4e5f6a7b8"
down_revision = "b1d2e3f4a5c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "product_cert_docs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "product_id",
            sa.Integer(),
            sa.ForeignKey("products.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("doc_type", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="unknown"),
        sa.Column("number", sa.String(64), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("product_id", "doc_type", name="uq_product_cert_doc"),
    )
    op.create_index("ix_product_cert_docs_id", "product_cert_docs", ["id"])
    op.create_index("ix_product_cert_docs_product", "product_cert_docs", ["product_id"])


def downgrade() -> None:
    op.drop_index("ix_product_cert_docs_product", table_name="product_cert_docs")
    op.drop_index("ix_product_cert_docs_id", table_name="product_cert_docs")
    op.drop_table("product_cert_docs")
