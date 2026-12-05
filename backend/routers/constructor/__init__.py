"""Конструктор карточки товара (Коммит 16): /api/constructor/*.

Продукт: селектор площадки → выбор категории → форма из спеков площадки
→ карточка (канонические поля + атрибуты) → валидация → выгрузка
официального шаблона существующим контуром экспорта.

Структура пакета (по прецедентам routers/public/, routers/products/):
  - _meta.py    — площадки/категории/форма: публичные мета-роуты без
                  авторизации (нужны и анониму, и залогиненному);
  - _session.py — анонимная сессия конструктора (Redis, TTL 24 ч, ≤3
                  карточек) + публичная валидация карточек сессии;
  - _claim.py   — перенос карточек анонимной сессии в аккаунт (auth);
  - _cards.py   — CRUD карточек авторизованного (товары source='manual'
                  со спец-словарём products.constructor) + валидация по id.

Выгрузка карточки — СУЩЕСТВУЮЩИЙ контур: GET /api/export/xlsx/{platform}
?product_ids=… (квота export_quota, formula-guard, macro-integrity Uzum,
Celery-изоляция тяжёлых файлов) — отдельного экспорт-роута здесь нет.

Свойства публичных ответов — как у превью (Коммит 2): Cache-Control:
no-store, без Set-Cookie (аноним не получает куку сессии), CSRF-проверка
живёт внутри get_current_user и анонимные роуты не задевает; ban-check
middleware из main.py действует на все /api/constructor/* автоматически.
"""

from fastapi import APIRouter

from routers.constructor._cards import router as cards_router
from routers.constructor._claim import router as claim_router
from routers.constructor._meta import router as meta_router
from routers.constructor._session import router as session_router

router = APIRouter(prefix="/api/constructor", tags=["Constructor"])
router.include_router(meta_router)
router.include_router(session_router)
router.include_router(claim_router)
router.include_router(cards_router)

__all__ = ["router"]
