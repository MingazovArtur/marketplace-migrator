"""Импорт по API-ключу, мок-ключу или YML-ссылке: POST /import.

Пути: мок-импорт (демо/тесты) → YML-фид по ссылке → реальный API
Яндекс Маркета (ACMA:... / businessId:ACMA:...) → отказ с подсказкой.

Вынесено без изменений из монолита routers/import_router.py (Р13).
"""

import asyncio
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Request

from connectors.yandex_seller import YandexSellerConnector
from core.auth import get_current_user
from core.platforms import PLATFORM_CONFIG
from core.rate_limit import limiter
from database.models import User
from database.repository import op_log, stats_repo
from parsers.yml_parser import YmlParser
from routers.import_router._support import (
    ImportRequest,
    _parse_yandex_api_credentials,
    _persist_imported_products,
)

logger = logging.getLogger(__name__)


def _loggable_url(url: str) -> str:
    """URL для журнала операций: scheme://host, БЕЗ query и userinfo.

    R56 (аудит 08.12): в query/userinfo YML-ссылки могут жить секреты
    (?token=…, user:pass@host) — раньше весь URL целиком попадал в
    file_operation_logs.filename. В UI имя файла для import_yml не
    показывается, но оседать в БД секретам незачем. Нестроки и не-URL
    (мок-ключи) — как есть, обрезанные до 100 символов.
    """
    if not isinstance(url, str) or "://" not in url:
        return str(url)[:100]
    try:
        from urllib.parse import urlsplit

        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}"[:100]
    except ValueError:
        return str(url)[:100]


router = APIRouter()


# ==================== ИМПОРТ ПО КЛЮЧУ / YML / МОК ====================
@limiter.limit("10/minute;100/day")
@router.post("/import")
async def import_products(
    request: Request,
    payload: ImportRequest,
    current_user: User = Depends(get_current_user),
):
    """Импорт по API-ключу, мок-ключу или YML-ссылке."""
    t0 = time.perf_counter()
    auth_key = payload.get_key()

    if not auth_key:
        raise HTTPException(status_code=400, detail="Не указан API-ключ или YML-ссылка")

    # Если передан префикс вида "yandex:https://...", отделяем платформу от ссылки
    if ":" in auth_key and not auth_key.startswith(("http://", "https://")):
        prefix, rest = auth_key.split(":", 1)
        if prefix.lower() in PLATFORM_CONFIG and rest.startswith(("http://", "https://")):
            auth_key = rest.strip()

    is_mock = auth_key.lower() in (
        "test:test",
        "mock_wb_key",
        "mock_ozon_key",
        "mock_yandex_key",
    ) or auth_key.lower().endswith(
        (":test:test", ":mock_wb_key", ":mock_ozon_key", ":mock_yandex_key")
    )

    # ---------- 1. Мок-импорт (для демо и тестов) ----------
    if is_mock:
        if "yandex" in auth_key.lower():
            platform = "yandex"
        elif "wb" in auth_key.lower() or "wildberries" in auth_key.lower():
            platform = "wildberries"
        else:
            platform = "ozon"

        # P-2: мок-товары идут через общий пакетный путь bulk_import
        mock_products = [
            {
                "name": "Швабра с отжимом и ведром, самоочищающаяся, 2 насадки, 10 л",
                "price": 899.0,
                "description": "<p>Удобная швабра с ведром для быстрой уборки.</p>",
                "category": "Дом и сад > Уборка > Швабры",
                "photos": [f"https://mock.local/{platform}/mop/{i}.jpg" for i in range(1, 4)],
            },
            {
                "name": "Смартфон Xiaomi Redmi Note 12 4/128GB",
                "price": 12990.0,
                "description": "Отличный смартфон с хорошей камерой.",
                "category": "Электроника > Смартфоны",
                "photos": [f"https://mock.local/{platform}/phone/{i}.jpg" for i in range(1, 6)],
            },
            {
                "name": "Чай черный байкальский, 100 пакетиков",
                "price": 250.0,
                "description": "Натуральный черный чай.",
                "category": "Продукты питания > Чай и кофе > Чай",
                "photos": ["https://mock.local/market/tea/1.jpg"],
            },
        ]

        source_label = f"{PLATFORM_CONFIG[platform]['name']} (тест)"
        imported_count, _ = await asyncio.to_thread(
            _persist_imported_products, current_user.id, source_label, "create", mock_products
        )

        duration_ms = int((time.perf_counter() - t0) * 1000)
        op_log.log_file_operation(
            user_id=current_user.id,
            operation="import_api",
            platform=platform,
            filename=None,
            mode=None,
            status="success",
            total_rows=imported_count,
            imported=imported_count,
            updated=0,
            failed=0,
            errors=[],
        )
        stats_repo.record(
            user_id=current_user.id,
            operation="import_api",
            platform=platform,
            status="success",
            total_items=imported_count,
            success_items=imported_count,
            failed_items=0,
            duration_ms=duration_ms,
        )

        return {
            "success": True,
            "imported": imported_count,
            "updated": 0,
            "platform_name": PLATFORM_CONFIG[platform]["name"],
            "is_mock": True,
        }

    # ---------- 2. YML-фид (Яндекс Маркет по ссылке) ----------
    if auth_key.startswith(("http://", "https://")):
        try:
            # R29: скачивание фида (до 25 МБ + XML-парсинг) уводим из event
            # loop — соседние ветки роута уже обёрнуты в to_thread
            yml_result = await asyncio.to_thread(YmlParser().fetch_and_parse, auth_key)
            yml_products = (
                yml_result.get("offers", []) if isinstance(yml_result, dict) else yml_result
            )
        except Exception as e:
            logger.error(f"Ошибка парсинга YML: {e}")
            duration_ms = int((time.perf_counter() - t0) * 1000)
            op_log.log_file_operation(
                user_id=current_user.id,
                operation="import_yml",
                platform="yandex",
                filename=_loggable_url(auth_key),
                mode=None,
                status="error",
                total_rows=0,
                imported=0,
                updated=0,
                failed=0,
                errors=[{"error": f"Ошибка парсинга YML: {str(e)}"}],
            )
            stats_repo.record(
                user_id=current_user.id,
                operation="import_yml",
                platform="yandex",
                status="error",
                total_items=0,
                success_items=0,
                failed_items=0,
                duration_ms=duration_ms,
            )
            raise HTTPException(status_code=400, detail=f"Ошибка парсинга YML: {e}") from e

        if not yml_products:
            raise HTTPException(status_code=400, detail="Не найдено товаров в YML-фиде")

        # P-2: пакетная запись через общий bulk-путь (одна сессия, чанк-коммиты)
        yml_rows = []
        for p_data in yml_products:
            photos = p_data.get("photos") or []
            params = p_data.get("params") or {}
            yml_rows.append(
                {
                    "name": p_data.get("name", "Без названия"),
                    "price": float(p_data.get("price", 0)),
                    "description": p_data.get("description", ""),
                    "photos": photos,
                    "category": p_data.get("category", "Не указана"),
                    "sku": p_data.get("offer_id") or p_data.get("sku"),
                    "external_id": p_data.get("external_id"),
                    "brand": p_data.get("vendor") or p_data.get("brand"),
                    "attributes": (
                        [{"name": k, "value": str(v)} for k, v in params.items() if k and v]
                        if isinstance(params, dict)
                        else []
                    ),
                }
            )

        imported_count, _ = await asyncio.to_thread(
            _persist_imported_products,
            current_user.id,
            "Яндекс Маркет (YML)",
            "create",
            yml_rows,
        )

        duration_ms = int((time.perf_counter() - t0) * 1000)
        op_log.log_file_operation(
            user_id=current_user.id,
            operation="import_yml",
            platform="yandex",
            filename=_loggable_url(auth_key),
            mode=None,
            status="success",
            total_rows=imported_count,
            imported=imported_count,
            updated=0,
            failed=0,
            errors=[],
        )
        stats_repo.record(
            user_id=current_user.id,
            operation="import_yml",
            platform="yandex",
            status="success",
            total_items=imported_count,
            success_items=imported_count,
            failed_items=0,
            duration_ms=duration_ms,
        )

        return {
            "success": True,
            "imported": imported_count,
            "updated": 0,
            "platform_name": "Яндекс Маркет",
            "is_mock": False,
        }

    # ---------- 3. Реальный API Яндекс Маркета (ACMA:... / businessId:ACMA:...) ----------
    try:
        ym_creds = _parse_yandex_api_credentials(auth_key)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if ym_creds:
        business_id, api_token = ym_creds
        try:
            connector = YandexSellerConnector(business_id=business_id, api_token=api_token)
            ym_offers = await connector.get_products(limit=200)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as e:
            logger.error(f"Ошибка импорта через API Яндекс Маркета: {e}")
            raise HTTPException(status_code=502, detail=f"Ошибка API Яндекс Маркета: {e}") from e

        if not ym_offers:
            raise HTTPException(
                status_code=400,
                detail=f"В кабинете Яндекс Маркета (businessId={business_id}) не найдено товаров",
            )

        # P-2: пакетная запись через общий bulk-путь
        ym_rows = []
        for p_data in ym_offers:
            photos = p_data.get("photos") or []
            ym_rows.append(
                {
                    "name": p_data.get("name", "Без названия"),
                    "price": float(p_data.get("price") or 0),
                    "description": p_data.get("description", ""),
                    "photos": photos,
                    "category": p_data.get("category", "Не указана"),
                    "sku": p_data.get("sku"),
                    "external_id": p_data.get("external_id"),
                    "brand": p_data.get("brand"),
                    "barcode": p_data.get("barcode"),
                    "package_weight_grams": p_data.get("package_weight_grams"),
                    "package_length_mm": p_data.get("package_length_mm"),
                    "package_width_mm": p_data.get("package_width_mm"),
                    "package_height_mm": p_data.get("package_height_mm"),
                    "okpd_code": p_data.get("okpd_code"),
                }
            )

        imported_count, _ = await asyncio.to_thread(
            _persist_imported_products,
            current_user.id,
            "Яндекс Маркет (API)",
            "create",
            ym_rows,
        )

        duration_ms = int((time.perf_counter() - t0) * 1000)
        op_log.log_file_operation(
            user_id=current_user.id,
            operation="import_api",
            platform="yandex",
            filename=f"businessId:{business_id}",
            mode=None,
            status="success",
            total_rows=imported_count,
            imported=imported_count,
            updated=0,
            failed=0,
            errors=[],
        )
        stats_repo.record(
            user_id=current_user.id,
            operation="import_api",
            platform="yandex",
            status="success",
            total_items=imported_count,
            success_items=imported_count,
            failed_items=0,
            duration_ms=duration_ms,
        )

        return {
            "success": True,
            "imported": imported_count,
            "updated": 0,
            "platform_name": "Яндекс Маркет",
            "is_mock": False,
        }

    # ---------- 4. Остальные API площадок ----------
    return {
        "success": False,
        "imported": 0,
        "updated": 0,
        "platform_name": "Неизвестно",
        "is_mock": False,
        "detail": (
            "Для Яндекс Маркета укажите ключ в формате '217055223:ACMA:...' или YML-ссылку. "
            "Для демо-режима используйте 'test:test'."
        ),
    }
