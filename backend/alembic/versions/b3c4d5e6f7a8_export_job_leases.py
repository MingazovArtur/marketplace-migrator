"""export_jobs: lease-поля для перехвата зависших running (ТЗ 21.1, R60).

R59 (0066) закрыл идемпотентность redelivery, но осознанно оставил дыру:
воркер упал ПОСЛЕ claim → джоба навсегда остаётся running, а повторная
доставка (requeue при task_reject_on_worker_lost, visibility_timeout
Redis-брокера, рестарт стека) видит не-pending и завершается no-op —
экспорт пользователя тихо терялся до ручного повтора.

Lease-механика: claim ставит lease_expires_at = now + EXPORT_LEASE_TTL_SEC
и attempt += 1; повторная доставка может ПЕРЕХВАТИТЬ джобу одним CAS
(WHERE status='running' AND lease_expires_at < now) — зависший running
получает второй шанс. finish_job закрывает джобу только с текущим attempt
(токеном доставки): опоздавший первый воркер не закрывает её поверх
перехвата, событие воронки — ровно одно на выигранный finish.

Revision ID: b3c4d5e6f7a8
Revises: e1f2a3b4c5d6
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b3c4d5e6f7a8"
down_revision: str | None = "e1f2a3b4c5d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "export_jobs",
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "export_jobs",
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("export_jobs", "lease_expires_at")
    op.drop_column("export_jobs", "attempt")
