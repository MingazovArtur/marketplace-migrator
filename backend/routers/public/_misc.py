"""Конфиг контура, эталонные sample-файлы и beacon-события (Коммит 2).

GET  /api/public/config          — флаги, лимиты, площадки, гейт;
GET  /api/public/sample?platform= — эталонный XLSX (static/samples),
                                   Cache-Control: public, max-age=604800;
POST /api/public/event           — beacon клиентских событий (whitelist);
POST /api/public/waitlist        — consent-подписка листа ожидания
                                   (Дельта 11.3 — отдельно, _waitlist.py).
"""

import json
import logging

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from core.config import settings
from core.platforms import PLATFORM_CONFIG, Platform
from core.rate_limit import limiter
from services import funnel, public_preview

logger = logging.getLogger(__name__)
router = APIRouter()

# Площадки, для которых в репо лежат эталонные sample-файлы
# (backend/static/samples/, генерация: python tools/make_samples.py)
SAMPLE_PLATFORMS = ("ozon", "wildberries", "yandex", "magnit")

SAMPLES_DIR = settings.BASE_DIR / "static" / "samples"


class PublicEventRequest(BaseModel):
    """Beacon клиента: имя события из whitelist + мелкий props."""

    event: str = Field(min_length=1, max_length=40)
    token: str | None = Field(default=None, max_length=64)
    props: dict = Field(default_factory=dict)


@limiter.limit("60/minute")
@router.get("/config")
async def public_config(request: Request, response: Response):
    """Флаги/лимиты контура, список площадок, гейт регистрации."""
    response.headers["Cache-Control"] = "no-store"
    public_preview.ensure_enabled()

    return {
        "enabled": True,
        "limits": {
            "max_file_size_mb": settings.PUBLIC_MAX_FILE_SIZE_MB,
            "max_rows": settings.PUBLIC_MAX_ROWS,
            "upload_per_day": settings.PUBLIC_UPLOAD_PER_DAY,
            "ttl_hours": settings.PUBLIC_TTL_HOURS,
        },
        "platforms": [
            {"id": p, "name": cfg["name"], "color": cfg["color"]}
            for p, cfg in PLATFORM_CONFIG.items()
            if p in Platform.all_values()
            # Коммит 10: uzum под фича-флагом (выкл = не предлагаем как цель)
            and (p != "uzum" or settings.UZUM_ENABLED)
        ],
        "sample_platforms": list(SAMPLE_PLATFORMS),
        "free_sku": settings.PUBLIC_FREE_SKU,
        "packs_teaser": public_preview.packs_teaser(),
    }


@limiter.limit("30/minute")
@router.get("/sample")
async def download_sample(
    request: Request,
    platform: str = Query(..., max_length=40),
):
    """Эталонный XLSX площадки — файл, который точно парсится превью.

    Отдаётся с длинным публичным кэшем (неделя): содержимое фиксировано
    в репо, версия меняется только с релизом.
    """
    public_preview.ensure_enabled()

    platform = platform.lower().strip()
    if platform not in SAMPLE_PLATFORMS:
        raise HTTPException(
            status_code=404,
            detail=f"Эталонный файл для площадки '{platform}' не подготовлен. "
            f"Доступные: {', '.join(SAMPLE_PLATFORMS)}",
        )

    path = SAMPLES_DIR / f"{platform}.xlsx"
    if not path.is_file():
        logger.error("Sample-файл отсутствует: %s (запустите tools/make_samples.py)", path)
        raise HTTPException(status_code=404, detail="Эталонный файл временно недоступен")

    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"sample_{platform}.xlsx",
        headers={"Cache-Control": "public, max-age=604800"},
    )


@limiter.limit("60/minute")
@router.post("/event")
async def public_event(request: Request, response: Response, body: PublicEventRequest):
    """Beacon клиентских событий воронки (whitelist, props ≤ 2 КБ)."""
    response.headers["Cache-Control"] = "no-store"
    public_preview.ensure_enabled()

    if body.event not in funnel.CLIENT_EVENT_WHITELIST:
        raise HTTPException(
            status_code=400,
            detail=f"Неизвестное событие '{body.event}'. "
            f"Допустимые: {', '.join(sorted(funnel.CLIENT_EVENT_WHITELIST))}",
        )

    props_size = len(json.dumps(body.props, ensure_ascii=False).encode())
    if props_size > funnel.CLIENT_PROPS_MAX_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"props слишком большой ({props_size} байт > "
            f"{funnel.CLIENT_PROPS_MAX_BYTES})",
        )

    # Дельта 11.3 (M2): легаси-полоса pack_waitlist — серверный скраб props.
    # Артефакт /seo-waitlist.js коммита 16.1 слал сюда {email, utm_campaign};
    # копии закэшированы браузерами как immutable (до 30 дней с 07.12 —
    # regex-локация nginx). Пока кэш не оборотился, событие остаётся в
    # whitelist (метрика спроса не рвётся), но email и любые другие ключи
    # ВЫБРАСЫВАЮТСЯ ДО записи: в product_events не попадает ни один адрес.
    # Удалить полосу целиком — после 2027-01-08 (см. services/funnel.py).
    if body.event == "pack_waitlist":
        legacy_campaign = str(body.props.get("utm_campaign") or "").strip()[:128]
        body.props = {"utm_campaign": legacy_campaign} if legacy_campaign else {}

    funnel.emit(body.event, token=body.token, request=request, props=body.props)
    return {"success": True}
