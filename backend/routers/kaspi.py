"""Kaspi файловая полоса (Коммит 11) — HTTP-обвязка.

Вся логика — в services/kaspi_file_lane.py (ТЗ H4: роутер тонкий):
матчинг/пороги/скоринг, парсинг снапшота, Excel PP1–PP5 / XML
kaspiShopping, delist-guard, merge полного каталога, квота.

Маршруты:
  POST /api/kaspi/catalog/upload     — снапшот каталога (прайс-лист из кабинета)
  GET  /api/kaspi/catalog            — текущий снапшот
  POST /api/kaspi/match              — матчинг наших товаров к карточкам снапшота
  POST /api/kaspi/queue              — постановка прайс-листа в очередь
  GET  /api/kaspi/jobs/{job_id}      — предпросмотр (строки, need_card, delist, формат)
  POST /api/kaspi/confirm            — подтверждение (delist-guard, merge, квота, файл)
  GET  /api/kaspi/pricelist/{id}/download — файл (IDOR: только владелец джобы)
  GET  /api/kaspi/searchkeys.xlsx    — SKU + поисковые запросы (вспомогательный артефакт)

Создание НОВЫХ карточек — только в кабинете Kaspi (ZIP-шаблоны, гайд §6);
API-создание — Коммиты 12/13. Здесь это честно отражено в ответах
(need_card с причинами).
"""

import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.auth import get_current_user
from core.rate_limit import limiter
from database.models import Product, User
from database.session import get_async_db
from services import kaspi_file_lane as lane

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/kaspi", tags=["Kaspi"])

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XML_MIME = "application/xml; charset=utf-8"


class MatchRequest(BaseModel):
    product_ids: list[int] = Field(..., min_length=1, max_length=lane.MAX_JOB_PRODUCTS)


class WarehouseIn(BaseModel):
    store_id: str = Field(..., min_length=1, max_length=64)
    stock: int = Field(default=0, ge=0, le=lane.MAX_STOCK)


class QueueRequest(BaseModel):
    product_ids: list[int] = Field(..., min_length=1, max_length=lane.MAX_JOB_PRODUCTS)
    warehouses: list[WarehouseIn] = Field(..., min_length=1, max_length=lane.MAX_WAREHOUSES)
    preorder_days: int | None = Field(default=None, ge=0, le=lane.MAX_PREORDER_DAYS)
    company: str = Field(default="", max_length=256)
    merchantid: str = Field(default="", max_length=64)


class ConfirmRequest(BaseModel):
    job_id: str = Field(..., min_length=8, max_length=64)
    require_full_catalog_confirm: bool = False
    full_catalog: bool = False


class PricelistPreviewRequest(BaseModel):
    """Дифф-предпросмотр джобы прайс-листа (Коммит 13)."""

    job_id: str = Field(..., min_length=8, max_length=64)


def _safe_disposition(filename: str) -> str:
    ascii_name = "".join(c if ord(c) < 128 else "_" for c in filename).strip("_") or "kaspi.xlsx"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


@limiter.limit("5/minute")
@router.post("/catalog/upload")
async def upload_catalog(
    request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Снапшот каталога Kaspi: Excel-прайс-лист, выгруженный из кабинета.

    Управление товарами → Прайс-лист → Скачать в Excel (с текущим каталогом).
    Заменяет предыдущий снапшот целиком (одна актуальная версия).
    """
    content = await file.read()
    if len(content) > lane.MAX_CATALOG_FILE_BYTES:
        raise HTTPException(status_code=413, detail="Файл больше 5 МБ — прайс-лист Kaspi столько весить не должен")
    rows = lane.parse_catalog_xlsx(content)
    result = await lane.replace_catalog(db, current_user.id, rows)
    logger.info(f"kaspi: снапшот каталога user={current_user.id} items={result['items']}")
    return result


@limiter.limit("60/minute")
@router.get("/catalog")
async def get_catalog(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Текущий снапшот каталога (до 500 строк + счётчик)."""
    return await lane.get_catalog(db, current_user.id)


@limiter.limit("10/minute")
@router.post("/match")
async def match_products(
    request: Request,
    payload: MatchRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Матчинг товаров к карточкам снапшота: SKU точное / скоринг model+brand.

    Решения: auto (порог из конфига) — привязываем, review — показать
    продавцу, None — совпадения нет (карточку создать в кабинете).
    Плюс НКТ-валидация штрихкода каждого товара (8–14, GS1-контроль).
    """
    return {
        "items": await lane.match_products(db, current_user.id, payload.product_ids),
        "thresholds": {
            "auto": lane.settings.KASPI_MATCH_AUTO_THRESHOLD,
            "review": lane.settings.KASPI_MATCH_REVIEW_THRESHOLD,
        },
    }


@limiter.limit("10/minute")
@router.post("/queue")
async def queue_pricelist(
    request: Request,
    payload: QueueRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Постановка прайс-листа в очередь (джоба в Redis, TTL 24 ч).

    Склады — коды из кабинета (Склады и магазины); до 5 — Excel PP1–PP5,
    больше — файл соберётся только в XML (гайд §5.1).
    """
    job = lane.create_job(
        current_user.id,
        payload.product_ids,
        [w.model_dump() for w in payload.warehouses],
        {
            "preorder_days": payload.preorder_days,
            "company": payload.company,
            "merchantid": payload.merchantid,
        },
    )
    preview = await lane.job_preview(db, current_user.id, job)
    return preview


@limiter.limit("60/minute")
@router.get("/jobs/{job_id}")
async def job_status(
    request: Request,
    job_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Предпросмотр джобы: строки, need_card, delist-анализ, формат, квота."""
    job = lane.load_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Задача не найдена или истекла (24 часа)")
    lane.assert_job_owner(job, current_user.id)
    return await lane.job_preview(db, current_user.id, job)


@limiter.limit("5/minute")
@router.post("/confirm")
async def confirm_pricelist(
    request: Request,
    payload: ConfirmRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Подтверждение сборки: delist-guard → (merge) → квота → файл.

    Частичный прайс-лист (что-то из каталога не попало в файл) без
    require_full_catalog_confirm отклоняется 409 KASPI_DELIST_GUARD —
    гайд §5.2: отсутствующие товары снимаются с продажи.
    """
    job = lane.load_job(payload.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Задача не найдена или истекла (24 часа)")
    lane.assert_job_owner(job, current_user.id)
    return await lane.confirm_job(
        db,
        current_user.id,
        job,
        require_full_catalog_confirm=payload.require_full_catalog_confirm,
        full_catalog=payload.full_catalog,
    )


@limiter.limit("10/minute")
@router.post("/pricelist/preview")
async def pricelist_diff_preview(
    request: Request,
    payload: "PricelistPreviewRequest",
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Дифф-предпросмотр джобы (Коммит 13): против последнего собранного нами файла.

    delist-guard — как в предпросмотре полосы (товары вне файла снимутся с
    продажи, §5.2). Файл собирается подтверждением POST /api/kaspi/confirm.
    """
    job = lane.load_job(payload.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Задача не найдена или истекла (24 часа)")
    lane.assert_job_owner(job, current_user.id)
    return await lane.job_preview(db, current_user.id, job)


@limiter.limit("30/minute")
@router.get("/pricelist/{job_id}/download")
async def download_pricelist(
    request: Request,
    job_id: str,
    current_user: User = Depends(get_current_user),
):
    """Файл подтверждённой джобы (IDOR: чужая джоба = 404)."""
    job = lane.load_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Задача не найдена или истекла (24 часа)")
    lane.assert_job_owner(job, current_user.id)
    if job.get("status") != "confirmed" or not job.get("file"):
        raise HTTPException(status_code=409, detail="Задача ещё не подтверждена — сначала POST /api/kaspi/confirm")

    path = lane.kaspi_files_dir() / job["file"]
    if not path.is_file():
        raise HTTPException(status_code=410, detail="Файл удалён (хранение 24 часа) — соберите прайс-лист заново")

    mime = XML_MIME if job["format"] == "xml" else XLSX_MIME
    return FileResponse(
        path,
        media_type=mime,
        headers={"Content-Disposition": _safe_disposition(job["file"])},
    )


@limiter.limit("10/minute")
@router.get("/searchkeys.xlsx")
async def searchkeys(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """SKU + поисковый запрос по товарам аккаунта (вспомогательный артефакт).

    Гайд не фиксирует формат файла поисковых запросов — сверьте колонки
    с шаблоном кабинета перед загрузкой (честная пометка и в UI).
    """
    products = (
        (
            await db.execute(
                select(Product)
                .where(Product.user_id == current_user.id)
                .order_by(Product.id)
                .limit(lane.MAX_SEARCHKEYS_ROWS + 100)
            )
        )
        .scalars()
        .all()
    )
    content = lane.build_searchkeys_xlsx(products)
    return Response(
        content,
        media_type=XLSX_MIME,
        headers={"Content-Disposition": _safe_disposition("kaspi_searchkeys.xlsx")},
    )
