"""CRUD карточек авторизованного пользователя: /api/constructor/cards (Коммит 16).

Карточка = обычный товар (source='manual', status='draft') со спец-словарём
products.constructor {platform, category_code, category_name, attributes,
attr_names}. Канонические поля живут в колонках Product — страницы
«Товары»/«Атрибуты» и контур экспорта видят карточку как обычный товар
(принцип переиспользования, как у публичного превью).

  POST   /cards            — создать карточку (name/price обязательны);
  GET    /cards            — список карточек (constructor IS NOT NULL);
  GET    /cards/{id}       — карточка;
  PATCH  /cards/{id}       — autosave черновика (partial, обязательность
                             name/price не проверяется — их проверит
                             валидация перед экспортом);
  DELETE /cards/{id}       — удалить карточку (каскад атрибутов — FK);
  POST   /cards/validate   — валидация по id (правила = правила экспорта).

Выгрузка — существующий GET /api/export/xlsx/{platform}?product_ids=…:
квота, formula-guard, macro-integrity Uzum и Celery-изоляция тяжёлых
файлов работают для карточек автоматически.
"""

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.auth import get_current_user
from database.models import Product, User
from database.session import get_async_db
from services import funnel
from services.constructor import (
    MAX_CARDS_PER_REQUEST,
    apply_card_to_product,
    constructor_json_of,
    guard_platform,
    orm_to_card,
    resolve_category,
    sanitize_card_payload,
    validate_cards,
)

logger = logging.getLogger(__name__)
router = APIRouter()

# Верхняя планка списка карточек (UI листает, пагинации в ТЗ нет)
MAX_CARDS_LISTED = 200


class ValidateIdsRequest(BaseModel):
    """Валидация сохранённых карточек по id перед выгрузкой."""

    platform: str = Field(min_length=1, max_length=40)
    ids: list[int] = Field(min_length=1, max_length=MAX_CARDS_PER_REQUEST)


async def _get_own_card(
    db: AsyncSession, user: User, card_id: int, *, with_attributes: bool = False
) -> Product:
    """Карточка текущего пользователя (или 404). Обычный товар без
    спец-словаря — тоже 404: конструктор управляет только своими карточками."""
    stmt = (
        select(Product)
        .where(Product.id == card_id, Product.user_id == user.id, Product.constructor.is_not(None))
    )
    if with_attributes:
        stmt = stmt.options(selectinload(Product.attributes))
    product = (await db.execute(stmt)).scalars().first()
    if product is None:
        raise HTTPException(status_code=404, detail="Карточка не найдена или не принадлежит вам")
    return product


@router.get("/cards")
async def list_cards(
    platform: str = Query("", max_length=40),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Карточки пользователя (только созданные конструктором)."""
    stmt = (
        select(Product)
        .where(Product.user_id == current_user.id, Product.constructor.is_not(None))
        .order_by(Product.updated_at.desc(), Product.id.desc())
        .limit(MAX_CARDS_LISTED)
    )
    products = (await db.execute(stmt)).scalars().all()
    cards = [orm_to_card(p) for p in products]
    if platform:
        cards = [c for c in cards if c.get("platform") == platform]
    return {"cards": cards, "total": len(cards)}


@router.post("/cards", status_code=201)
async def create_card(
    payload: dict = Body(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Создать карточку: платформа + категория + канонические поля + атрибуты.

    Обязательный минимум — название и цена (sanitizer, partial=False);
    категория сверяется со спеками площадки (404, если не найдена).
    """
    platform = str(payload.get("platform") or "").strip()
    if not platform:
        raise HTTPException(status_code=422, detail="Укажите платформу карточки")
    guard_platform(platform)

    category = str(payload.get("category_code") or payload.get("category_name") or "").strip()
    if not category:
        raise HTTPException(status_code=422, detail="Укажите категорию карточки")
    category_code, category_name = await resolve_category(db, platform, category)

    cleaned = sanitize_card_payload({**payload, "platform": platform}, partial=False)
    cleaned["category_code"] = category_code
    cleaned["category_name"] = category_name

    product = Product(user_id=current_user.id, source="manual", status="draft")
    apply_card_to_product(product, cleaned, constructor_json_of(cleaned))
    db.add(product)
    await db.commit()
    await db.refresh(product)

    funnel.emit(
        "constructor_card_created",
        user=current_user,
        props={"platform": platform, "category": category_name},
    )
    return orm_to_card(product)


@router.get("/cards/{card_id}")
async def get_card(
    card_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Карточка по id (для повторного открытия в конструкторе)."""
    product = await _get_own_card(db, current_user, card_id)
    return orm_to_card(product)


@router.patch("/cards/{card_id}")
async def patch_card(
    card_id: int,
    payload: dict = Body(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Autosave черновика: частичное обновление карточки.

    Смена площадки тянет смену категории — если платформа пришла без
    новой категории, отказываем (422): карточка не может висеть в
    категории чужой площадки.
    """
    product = await _get_own_card(db, current_user, card_id, with_attributes=True)
    previous = product.constructor or {}

    platform = str(payload.get("platform") or "").strip()
    if platform and platform != previous.get("platform"):
        guard_platform(platform)
        if not (payload.get("category_code") or payload.get("category_name")):
            raise HTTPException(
                status_code=422,
                detail="Смена площадки требует выбрать категорию заново",
            )

    cleaned = dict(payload)
    if platform:
        cleaned["platform"] = platform
    if payload.get("category_code") or payload.get("category_name"):
        category = str(payload.get("category_code") or payload.get("category_name"))
        resolved_platform = platform or previous.get("platform")
        category_code, category_name = await resolve_category(
            db, str(resolved_platform), category
        )
        cleaned["category_code"] = category_code
        cleaned["category_name"] = category_name

    cleaned = sanitize_card_payload(cleaned, partial=True)
    constructor = constructor_json_of(cleaned, previous=previous)
    apply_card_to_product(product, cleaned, constructor)
    await db.commit()
    await db.refresh(product)
    return orm_to_card(product)


@router.delete("/cards/{card_id}", status_code=204)
async def delete_card(
    card_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Удалить карточку (атрибуты и варианты сносит FK-каскад)."""
    product = await _get_own_card(db, current_user, card_id)
    await db.delete(product)
    await db.commit()


@router.post("/cards/validate")
async def validate_saved_cards(
    payload: ValidateIdsRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Валидация сохранённых карточек по id: те же правила, что у экспорта
    (validate_products + атрибуты по спеку категории + UZ-плейсхолдеры Uzum).
    """
    stmt = (
        select(Product)
        .where(
            Product.user_id == current_user.id,
            Product.id.in_(payload.ids),
            Product.constructor.is_not(None),
        )
        .options(selectinload(Product.attributes))
    )
    products = (await db.execute(stmt)).scalars().all()
    if not products:
        raise HTTPException(status_code=404, detail="Карточки не найдены")
    cards = [orm_to_card(p) for p in products]
    result = await validate_cards(db, cards, payload.platform)
    funnel.emit(
        "constructor_validate",
        user=current_user,
        props={"platform": payload.platform, "total": result["total"], "ready": result["ready"]},
    )
    return result
