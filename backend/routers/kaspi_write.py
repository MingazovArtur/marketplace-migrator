"""Kaspi write-контур (Коммит 13) — HTTP-обвязка.

Вся логика — services/kaspi_write.py (guards/ledger/rollback) и
services/kaspi_feed.py (авто-feed). Лимиты: preview 10/min, остальные 5/min.

Маршруты:
  POST /api/kaspi-write/preview        — dry-run: тела + дифф + guards (ноль write)
  POST /api/kaspi-write/commit         — {job_id, confirm_guards[]} → отправка
  GET  /api/kaspi-write/jobs/{job_id}  — статус джобы + ops (модерация до 3 раб. дней)
  POST /api/kaspi-write/retry          — повтор ТОЛЬКО failed (≤5, backoff)
  POST /api/kaspi-write/rollback       — статус rolled_back + инструкции (API не удаляет)
  GET  /api/kaspi-write/ops            — ledger (ownership, пагинация)
  POST /api/kaspi-write/feed           — включить авто-feed (явный consent)
  DELETE /api/kaspi-write/feed         — revoke feed
  GET  /api/kaspi-write/feed           — состояние feed (без токена)

Флаг KASPI_API_ENABLED выключен → 404 KASPI_API_DISABLED у всех write-методов.
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from core.auth import get_current_user
from core.exceptions import AppException
from core.rate_limit import limiter
from database.models import User
from database.session import get_async_db
from services import kaspi_feed, kaspi_write

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/kaspi-write", tags=["Kaspi write"])

RATE_PREVIEW = "10/minute"
RATE_MUTATE = "5/minute"


class PreviewRequest(BaseModel):
    product_ids: list[int] = Field(..., min_length=1, max_length=kaspi_write.MAX_WRITE_PRODUCTS)
    # категория по умолчанию для товаров без kaspi-карточки конструктора
    category: str | None = Field(default=None, max_length=512)


class CommitRequest(BaseModel):
    job_id: str = Field(..., min_length=8, max_length=64)
    # подтверждённые guard'ы: ["PRICE_DEVIATION", ...]
    confirm_guards: list[str] = Field(default_factory=list, max_length=16)


class JobRequest(BaseModel):
    job_id: str = Field(..., min_length=8, max_length=64)


class FeedRequest(BaseModel):
    consent: bool = False  # opt-in: осознанное включение публичной ссылки
    company: str = Field(default="", max_length=256)
    merchantid: str = Field(default="", max_length=64)


# ---------------------------------------------------------------------------
# Write-контур: dry-run → commit → статус → retry → rollback
# ---------------------------------------------------------------------------


@limiter.limit(RATE_PREVIEW)
@router.post("/preview")
async def preview(
    request: Request,
    body: PreviewRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Dry-run: guard'ы + дифф old→new. НОЛЬ write-вызовов (читы — кэш 24 ч)."""
    job = await kaspi_write.preview(db, current_user.id, body.product_ids, body.category)
    return kaspi_write.public_job(job)


@limiter.limit(RATE_MUTATE)
@router.post("/commit")
async def commit(
    request: Request,
    body: CommitRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Отправка через клиент Коммита 12: ledger → очередь kaspi_api → квота.

    Итог приходит с модерацией (до 3 раб. дней): следите за GET jobs/{id}.
    """
    return await kaspi_write.commit(db, current_user.id, body.job_id, body.confirm_guards)


@limiter.limit(RATE_MUTATE)
@router.get("/jobs/{job_id}")
async def job_status(
    request: Request,
    job_id: str,
    current_user: User = Depends(get_current_user),
):
    """Статус write-джобы: rows + ops ({ok, failed, skipped, blocked, pending})."""
    job = kaspi_write.load_job(job_id)
    if job is None:
        raise AppException(
            message="Задача не найдена или истекла (72 часа) — сделайте новый dry-run",
            status_code=404,
            error_code="NOT_FOUND",
        )
    kaspi_write.assert_job_owner(job, current_user.id)
    return kaspi_write.public_job(job)


@limiter.limit(RATE_MUTATE)
@router.post("/retry")
async def retry(
    request: Request,
    body: JobRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Повтор ТОЛЬКО failed операций (≤5 попыток, backoff выдержан)."""
    return await kaspi_write.retry(db, current_user.id, body.job_id)


@limiter.limit(RATE_MUTATE)
@router.post("/rollback")
async def rollback(
    request: Request,
    body: JobRequest,
    current_user: User = Depends(get_current_user),
):
    """Rollback: API Kaspi не удаляет карточки — инструкции + статус rolled_back."""
    return kaspi_write.rollback(current_user.id, body.job_id)


@limiter.limit("60/minute")
@router.get("/ops")
async def ops(
    request: Request,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    """Ledger операций (аудит): только свои, пагинация, ретеншн 180 дней."""
    return await asyncio.to_thread(kaspi_write.list_ops, current_user.id, skip, limit)


# ---------------------------------------------------------------------------
# Авто-feed (opt-in, публичная ссылка для кабинета Kaspi)
# ---------------------------------------------------------------------------


@limiter.limit(RATE_MUTATE)
@router.post("/feed")
async def enable_feed(
    request: Request,
    body: FeedRequest,
    current_user: User = Depends(get_current_user),
):
    """Включить авто-feed: Kaspi забирает XML каждые 60 минут (гайд §5.2).

    consent обязателен: ссылка публичная (подписана токеном), отдаём только
    полный каталог (снапшот ≤24 ч), иначе 409 и алерт.
    """
    return kaspi_feed.enable_feed(
        current_user.id, company=body.company, merchantid=body.merchantid, consent=body.consent
    )


@limiter.limit(RATE_MUTATE)
@router.delete("/feed")
async def disable_feed(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Выключить feed: ссылка умирает (Kaspi получит 404)."""
    return kaspi_feed.disable_feed(current_user.id)


@limiter.limit(RATE_MUTATE)
@router.get("/feed")
async def feed_status(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Состояние feed (когда последний раз забирали; токен не хранится)."""
    return kaspi_feed.feed_status(current_user.id)
