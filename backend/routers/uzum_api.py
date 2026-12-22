"""Uzum Seller Open API: BYO-ключ, самодиагностика (Коммит 14, прод-бета).

Флаг UZUM_API_ENABLED выключен по умолчанию + runtime kill-switch:
ВСЕ эндпоинты начинаются гейтом ensure_enabled() → 404 UZUM_API_DISABLED
(или 503 UZUM_API_KILLED), ноль сетевых вызовов.

Маршруты:
  POST   /api/uzum-api/credentials   — сохранить ключ (живая проверка GET /v1/shops)
  GET    /api/uzum-api/credentials   — маска + статусы + бета-инфо (не ключ!)
  DELETE /api/uzum-api/credentials   — revoke + чистка кэшей контура
  GET    /api/uzum-api/shops         — магазины ключа (кэш 24 ч)
  GET    /api/uzum-api/catalog       — SKU/цены/остатки магазина (кэши, для dry-run UI)
  POST   /api/uzum-api/diagnostics   — безопасная read-проверка ключа на проде

Ключ: шифруется MultiFernet (services/uzum_credentials.py) и ходит
в Uzum ТОЛЬКО заголовком Authorization без Bearer (спека §1) — никогда
в URL/логах/аудите/SSE/тикетах. Лимиты: credentials 5/мин, diagnostics
10/мин, чтения каталога 10/мин.
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from core.auth import get_current_user
from core.exceptions import AppException, ValidationError
from core.rate_limit import limiter
from database.models import User
from services import uzum_api_client as api
from services import uzum_credentials

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/uzum-api", tags=["Uzum API"])

RATE_CREDENTIALS = "5/minute"
RATE_DIAGNOSTICS = "10/minute"
RATE_READS = "10/minute"


class TokenRequest(BaseModel):
    """Ключ из кабинета Uzum (раздел «Ключи API»)."""

    token: str = Field(..., min_length=8, max_length=256)


def _token_or_409(user_id: int) -> str:
    token = uzum_credentials.get_active_token(user_id)
    if not token:
        raise AppException(
            message=(
                "Сначала сохраните ключ Uzum API (кабинет Uzum → «Ключи API», "
                "затем карточка «Ключ» выше)"
            ),
            status_code=409,
            error_code="UZUM_TOKEN_MISSING",
        )
    return token


# ---------------------------------------------------------------------------
# Credentials (BYO-ключ)
# ---------------------------------------------------------------------------


@limiter.limit(RATE_CREDENTIALS)
@router.post("/credentials")
async def save_credentials(
    request: Request,
    body: TokenRequest,
    current_user: User = Depends(get_current_user),
):
    """Сохранить ключ: живая проверка GET /v1/shops → шифрование → маска.

    401 → «заголовок Authorization отсутствует/пуст — проверьте ключ»;
    403 → «ключ не имеет доступа к магазинам» (ТЗ 14.2). Сетевые ошибки
    пробрасываются честно (503/429), не «ключ плохой».
    """
    api.ensure_enabled()
    token = body.token.strip()
    if not token:
        raise ValidationError("Пустой ключ — вставьте строку из кабинета Uzum («Ключи API»)")

    # Живая проверка: GET /v1/shops (1 дешёвое чтение). 200 → ключ и
    # магазины валидны; 401/403 → человекочитаемые подсказки выше.
    shops_list = await asyncio.to_thread(api.validate_and_fetch_shops, current_user.id, token)
    info = await asyncio.to_thread(uzum_credentials.save_credential, current_user.id, token)
    info["shops"] = shops_list
    return info


@limiter.limit(RATE_CREDENTIALS)
@router.get("/credentials")
async def get_credentials(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Ключ есть/нет + маска + статусы. Сам ключ НЕ отдаём."""
    api.ensure_enabled()
    return await asyncio.to_thread(uzum_credentials.credential_info, current_user.id)


@limiter.limit(RATE_CREDENTIALS)
@router.delete("/credentials")
async def revoke_credentials(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Отозвать ключ: status=revoked + чистка кэшей (магазины/SKU/остатки/бакет).

    Джобы в очереди остановятся сами на гейте токена (честная ошибка).
    """
    api.ensure_enabled()
    revoked = await asyncio.to_thread(uzum_credentials.revoke_credential, current_user.id)
    return {"has_token": False, "revoked": revoked}


# ---------------------------------------------------------------------------
# Чтения (кэши клиента; UI dry-run таблицы)
# ---------------------------------------------------------------------------


@limiter.limit(RATE_READS)
@router.get("/shops")
async def shops(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Магазины ключа (GET /v1/shops, кэш 24 ч per-user)."""
    api.ensure_enabled()
    token = _token_or_409(current_user.id)
    items = await asyncio.to_thread(api.shops, current_user.id, token)
    return {"items": items}


@limiter.limit(RATE_READS)
@router.get("/catalog")
async def catalog(
    request: Request,
    shop_id: int,
    current_user: User = Depends(get_current_user),
):
    """SKU магазина с текущими ценами и остатками (кэш SKU 1 ч / остатки 15 мин).

    Read-эндпоинт для dry-run таблицы: пользователь видит текущие значения
    и вводит новые. Никаких write — только кэшируемые чтения клиента.
    """
    api.ensure_enabled()
    token = _token_or_409(current_user.id)

    shops_list = await asyncio.to_thread(api.shops, current_user.id, token)
    if not any(int(s.get("id")) == int(shop_id) for s in shops_list if isinstance(s, dict)):
        raise AppException(
            message=f"Магазин {shop_id} не найден в списке ваших магазинов Uzum",
            status_code=400,
            error_code="UZUM_SHOP_NOT_FOUND",
        )

    skus, stocks = await asyncio.to_thread(
        lambda: (
            api.sku_index(current_user.id, token, int(shop_id)),
            api.stocks_all(current_user.id, token),
        )
    )
    stocks_by_sku = {s.get("sku_id"): s for s in stocks}
    items = []
    for row in skus:
        stock = stocks_by_sku.get(row["sku_id"]) or {}
        items.append(
            {
                "sku_id": row["sku_id"],
                "product_id": row["product_id"],
                "sku_title": row["sku_title"],
                "price": row["price"],
                "barcode": str(row["barcode"]) if row.get("barcode") is not None else None,
                "amount": stock.get("amount"),
            }
        )
    return {"shop_id": int(shop_id), "items": items}


# ---------------------------------------------------------------------------
# Диагностика (14.2): пользователь проверяет ключ сам
# ---------------------------------------------------------------------------


@limiter.limit(RATE_DIAGNOSTICS)
@router.post("/diagnostics")
async def diagnostics(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Безопасная read-проверка ключа на проде: shops + stocks(1) + products(1).

    masked-отчёт {shops, stocks_ok, products_ok, latency_ms, request_ids}
    + человекочитаемые подсказки по 401/403. Никаких write (ТЗ 14.2).
    """
    api.ensure_enabled()
    token = _token_or_409(current_user.id)
    report = await asyncio.to_thread(api.diagnostics, current_user.id, token)
    await asyncio.to_thread(uzum_credentials.mark_used, current_user.id)
    return report
