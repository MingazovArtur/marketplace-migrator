"""Мета-роуты конструктора: площадки, категории, форма (Коммит 16).

Все три роута публичны (без авторизации): форма и категории одинаковы
для анонима и залогиненного — аноним собирает карточки в сессию,
залогиненный сразу в аккаунт, но SELECT площадки/категории один и тот
же (спеки из БД / дерево эталона Uzum). Kaspi.kz — в списке с
enabled=False (прямая выгрузка появится с Коммитом 11), операции — 404.

Лимиты slowapi — грубый рубеж против молотилки; точные продуктовые
лимиты (сессии в сутки, карточки в сессии) — в /platforms и сервисе.
"""

import logging

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from core.rate_limit import limiter
from database.session import get_async_db
from services.constructor import (
    MAX_CATEGORIES_RESULT,
    constructor_platforms,
    get_categories,
    get_form,
    session_limits,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def _no_store(response: Response) -> None:
    """Ответы конструктора персональны/свежи — кэшировать нельзя."""
    response.headers["Cache-Control"] = "no-store"


@limiter.limit("60/minute")
@router.get("/platforms")
async def platforms(request: Request, response: Response):
    """Площадки конструктора + лимиты анонимного режима.

    enabled=False у площадки — селектор рисует её заблокированной с
    тултипом reason (Kaspi до Коммита 11, Uzum при выключенном флаге).
    """
    _no_store(response)
    return {"platforms": constructor_platforms(), "limits": session_limits()}


@limiter.limit("120/minute")
@router.get("/categories")
async def categories(
    request: Request,
    response: Response,
    platform: str = Query(..., min_length=1, max_length=40),
    q: str = Query("", max_length=128),
    limit: int = Query(MAX_CATEGORIES_RESULT, ge=1, le=MAX_CATEGORIES_RESULT),
    db: AsyncSession = Depends(get_async_db),
):
    """Категории площадки для селектора с поиском (листовые, с формой)."""
    _no_store(response)
    return await get_categories(db, platform, q, limit)


@limiter.limit("120/minute")
@router.get("/form")
async def form(
    request: Request,
    response: Response,
    platform: str = Query(..., min_length=1, max_length=40),
    category: str = Query(..., min_length=1, max_length=512),
    db: AsyncSession = Depends(get_async_db),
):
    """Форма карточки: канонические поля + атрибуты категории площадки."""
    _no_store(response)
    return await get_form(db, platform, category)
