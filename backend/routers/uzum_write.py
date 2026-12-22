"""Uzum write-контур (Коммит 14) — HTTP-обвязка.

Вся логика — services/uzum_write.py (guards/ledger/lease/rollback).
Dry-run по умолчанию: preview не делает write-вызовов; live-commit
требует preview + confirm_guards[] + явный consent.

Маршруты:
  POST /api/uzum-write/preview        — dry-run: дифф old→new + guards (ноль write)
  POST /api/uzum-write/commit         — {job_id, confirm_guards[], consent}
  GET  /api/uzum-write/jobs/{job_id}  — статус джобы (polling; итог воркера)
  GET  /api/uzum-write/jobs/{id}/events — SSE-прогресс (терминальные закрывают)
  POST /api/uzum-write/retry          — повтор ТОЛЬКО failed (≤5, backoff)
  POST /api/uzum-write/rollback       — реверс-джоба старых значений (+refused)
  GET  /api/uzum-write/ops            — ledger (ownership, пагинация)

Флаг/kill-switch выключены → 404/503 у всех методов (ensure_enabled).
"""

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from core.auth import get_current_user
from core.exceptions import AppException
from core.rate_limit import limiter
from core.sse import SSE_HEADERS, task_events
from database.models import User
from services import uzum_api_client as api
from services import uzum_jobs, uzum_write

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/uzum-write", tags=["Uzum write"])

RATE_PREVIEW = "10/minute"
RATE_MUTATE = "5/minute"


class PriceOp(BaseModel):
    """Операция «новая цена SKU» (суммы, целые; границы проверяет guard)."""

    field: Literal["price"]
    sku_id: int
    product_id: int | None = None
    sell_price: int
    full_price: int | None = None


class StockOp(BaseModel):
    """Операция «новый остаток SKU» (barcode обязателен по спеке — или
    разрешается из каталога магазина; границы amount проверяет guard)."""

    field: Literal["stock"]
    sku_id: int | None = None
    barcode: str | None = Field(default=None, max_length=32)
    amount: int


class PreviewRequest(BaseModel):
    shop_id: int
    ops: list[dict] = Field(..., min_length=1)


class CommitRequest(BaseModel):
    job_id: str = Field(..., min_length=8, max_length=64)
    # Подтверждённые per-item guard'ы: ["PRICE_DEVIATION:0", ...]
    confirm_guards: list[str] = Field(default_factory=list, max_length=64)
    # Явный consent «понимаю, что цены/остатки изменятся в магазине»
    consent: bool = False


class JobRequest(BaseModel):
    job_id: str = Field(..., min_length=8, max_length=64)


def _validated_ops(raw_ops: list[dict]) -> list[dict]:
    """Валидация mixed-операций (price/stock) с осмысленными ошибками.

    pydantic-модели не режут значения по границам (это делают guards:
    BAD_PRICE/BAD_AMOUNT показываются в таблице, а не 422).
    """
    if len(raw_ops) > uzum_write._max_ops():
        raise AppException(
            message=f"Максимум {uzum_write._max_ops()} операций за одну отправку",
            status_code=400,
            error_code="VALIDATION_ERROR",
        )
    result = []
    for idx, op in enumerate(raw_ops):
        field = op.get("field")
        try:
            if field == "price":
                model = PriceOp(**op)
            elif field == "stock":
                model = StockOp(**op)
            else:
                raise ValueError("field должен быть 'price' или 'stock'")
        except Exception as e:
            raise AppException(
                message=f"Операция #{idx + 1} некорректна: {e}",
                status_code=400,
                error_code="VALIDATION_ERROR",
            ) from e
        result.append(model.model_dump())
    return result


# ---------------------------------------------------------------------------
# Dry-run → commit → статус → retry → rollback
# ---------------------------------------------------------------------------


@limiter.limit(RATE_PREVIEW)
@router.post("/preview")
async def preview(
    request: Request,
    body: PreviewRequest,
    current_user: User = Depends(get_current_user),
):
    """Dry-run: дифф old→new (old из кэшей клиента) + guards. Ноль write."""
    ops = _validated_ops(body.ops)
    job = await asyncio.to_thread(uzum_write.preview, current_user.id, body.shop_id, ops)
    return job


@limiter.limit(RATE_MUTATE)
@router.post("/commit")
async def commit(
    request: Request,
    body: CommitRequest,
    current_user: User = Depends(get_current_user),
):
    """Live-commit: серверная валидация confirm_guards + consent → очередь uzum_api.

    Первый live-commit пользователя фиксирует consent_at (модальное
    подтверждение в UI). Результат — в GET jobs/{job_id} (итог воркера).
    """
    return await asyncio.to_thread(
        uzum_write.commit, current_user.id, body.job_id, body.confirm_guards, body.consent
    )


@limiter.limit("60/minute")
@router.get("/jobs/{job_id}")
async def job_status(
    request: Request,
    job_id: str,
    current_user: User = Depends(get_current_user),
):
    api.ensure_enabled()
    """Статус write-джобы: preview|queued|running|done|failed + итог."""
    job = await asyncio.to_thread(uzum_jobs.get_job, job_id)
    if job is None:
        raise AppException(
            message="Задача не найдена — сделайте новый предпросмотр",
            status_code=404,
            error_code="NOT_FOUND",
        )
    uzum_write.assert_job_owner(job, current_user.id)
    return uzum_write.public_job(job)


@limiter.limit("60/minute")
@router.get("/jobs/{job_id}/events")
async def job_events(
    request: Request,
    job_id: str,
    current_user: User = Depends(get_current_user),
):
    api.ensure_enabled()
    """SSE-прогресс джобы (кадр = JSON из GET; done/failed закрывают поток)."""
    job = await asyncio.to_thread(uzum_jobs.get_job, job_id)
    if job is None:
        raise AppException(
            message="Задача не найдена — сделайте новый предпросмотр",
            status_code=404,
            error_code="NOT_FOUND",
        )
    uzum_write.assert_job_owner(job, current_user.id)

    def _fetch() -> dict:
        current = uzum_jobs.get_job(job_id)
        return uzum_write.public_job(current) if current else {"status": "failed"}

    return StreamingResponse(
        task_events(
            _fetch,
            terminal={uzum_jobs.STATUS_DONE, uzum_jobs.STATUS_FAILED},
            initial=uzum_write.public_job(job),
        ),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@limiter.limit(RATE_MUTATE)
@router.post("/retry")
async def retry(
    request: Request,
    body: JobRequest,
    current_user: User = Depends(get_current_user),
):
    """Повтор ТОЛЬКО failed операций (≤5 попыток, backoff выдержан)."""
    return await asyncio.to_thread(uzum_write.retry, current_user.id, body.job_id)


@limiter.limit(RATE_MUTATE)
@router.post("/rollback")
async def rollback(
    request: Request,
    body: JobRequest,
    current_user: User = Depends(get_current_user),
):
    """Реверс-джоба: старые значения теми же методами и guards.

    Неизвестные старые значения → честный отказ с инструкцией (refused[]).
    """
    return await asyncio.to_thread(uzum_write.rollback, current_user.id, body.job_id)


@limiter.limit("60/minute")
@router.get("/ops")
async def ops(
    request: Request,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    api.ensure_enabled()
    """Ledger операций (аудит): только свои, пагинация, ретеншн 180 дней."""
    return await asyncio.to_thread(uzum_write.list_ops, current_user.id, skip, limit)
