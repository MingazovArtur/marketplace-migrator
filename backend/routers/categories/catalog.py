"""
Справочники категорий площадок: список, дерево, обновление по API-ключу.

Вынесено без изменений из монолита routers/categories.py (Р7).
"""

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core.auth import get_current_user
from core.platforms import Platform
from core.rate_limit import limiter
from database.models import User
from routers.categories._support import RefreshCategoriesPayload
from services import cache_service
from services.category_service import category_service

logger = logging.getLogger(__name__)
router = APIRouter()


def _guard_platform(platform: str) -> str:
    """Аудит R51-1 (HIGH): platform приходит из path без ограничений.

    Раньше произвольная строка уезжала в ключи кэша (redis
    `categories:{platform}:list`, in-memory CategoryService._cache) —
    аноним мог засорять общий Redis брокера и раздувать память воркеров
    уникальными ключами. Теперь только значения из реестра площадок.
    """
    pl = (platform or "").strip().lower()
    if pl not in Platform.all_values():
        raise HTTPException(
            status_code=400,
            detail=f"Неизвестная площадка: '{platform[:40]}'. "
            f"Доступные: {', '.join(Platform.all_values())}",
        )
    return pl


@router.get("/categories/{platform}")
def get_categories(platform: str, force_refresh: bool = False):
    """
    Получить список категорий для платформы.
    КЭШИРУЕТСЯ на 2 часа, если не запрошен force_refresh.
    """
    platform = _guard_platform(platform)
    cache_key = f"categories:{platform}:list"

    if not force_refresh:
        cached = cache_service.get(cache_key)
        if cached is not None:
            return {"success": True, "categories": cached, "total": len(cached), "from_cache": True}

    categories = category_service.get_categories(platform, force_refresh)
    cache_service.set(cache_key, categories, ttl=7200)

    return {
        "success": True,
        "categories": categories,
        "total": len(categories),
        "from_cache": False,
    }


@router.get("/categories/{platform}/tree")
def get_categories_tree(platform: str):
    """Получить категории в виде дерева"""
    platform = _guard_platform(platform)
    categories = category_service.get_categories(platform)

    tree = []
    category_map = {cat["id"]: {**cat, "children": []} for cat in categories}

    for cat in categories:
        if cat["parent_id"] and cat["parent_id"] in category_map:
            category_map[cat["parent_id"]]["children"].append(category_map[cat["id"]])
        elif not cat["parent_id"]:
            tree.append(category_map[cat["id"]])

    return {"success": True, "tree": tree}


@router.post("/categories/{platform}/refresh")
@limiter.limit("10/minute")  # R29: раньше тяжёлый refresh шёл без лимита
def refresh_categories_with_api(
    platform: str,
    request: Request,
    payload: RefreshCategoriesPayload | None = Body(default=None),
    current_user: User = Depends(get_current_user),
):
    """
    Обновить справочник категорий с использованием API ключа.

    R29: api_key принимается ТОЛЬКО из JSON-тела — раньше ключ дублировался
    в query-string (?api_key=...) и оседал в access-логах nginx (В-2
    код-ревью); фронт шлёт его в теле с самого начала поддержки body.
    """
    # Аудит R51-1 (фикс ревью): гвард нужен и здесь — без него platform="*"
    # уезжал в delete_pattern("categories:*:*") (скриптовая инвалидация
    # всего кэша) и в ключи кэшей
    platform = _guard_platform(platform)
    resolved_key = (payload.api_key if payload else "").strip()
    categories = category_service.get_categories_with_api_key(platform, resolved_key)

    cache_service.delete_pattern(f"categories:{platform}:*")

    return {
        "success": True,
        "categories": categories,
        "total": len(categories),
        "source": "api" if resolved_key else "mock",
    }
