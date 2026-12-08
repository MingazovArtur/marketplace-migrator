"""Публичный превью-контур: анонимные роуты /api/public/* (Коммит 2).

Структура пакета (по прецедентам routers/products/, routers/photos/):
  - _preview.py  — загрузка файла и сессии превью (POST/GET/target/columns)
  - _claim.py    — перенос товаров в аккаунт (auth)
  - _misc.py     — конфиг контура, эталонные sample-файлы, beacon-события
  - _waitlist.py — лист ожидания паков: consent-подписка (Дельта 11.3,
                   вместо PII в аналитике — находка M2 ревью 08.12)
  - _kaspi_feed.py — публичный авто-feed прайс-листа Kaspi (Коммит 13,
                   opt-in: подписанный токен-URL, полный каталог или 409)

Общие свойства всех публичных ответов: Cache-Control: no-store, без
Set-Cookie (аноним не должен получать куки сессии). CSRF-проверка в
проекте живёт ВНУТРИ get_current_user (только cookie-авторизация) —
анонимные роуты её не задевают, исключения не нужны. Бан-middleware из
main.py действует на /api/public/* автоматически (не отключаем).
"""

from fastapi import APIRouter

from routers.public._claim import router as claim_router
from routers.public._kaspi_feed import router as feed_router
from routers.public._misc import router as misc_router
from routers.public._preview import router as preview_router
from routers.public._waitlist import router as waitlist_router

router = APIRouter(prefix="/api/public", tags=["Public preview"])
router.include_router(preview_router)
router.include_router(misc_router)
router.include_router(claim_router)
router.include_router(waitlist_router)
router.include_router(feed_router)

__all__ = ["router"]
