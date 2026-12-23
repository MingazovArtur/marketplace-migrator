"""
Главный файл приложения FastAPI

Порядок обработки запроса (от внешнего к внутреннему):
  Запрос → CORS → SlowAPI → GZip → ban_check → request-id → роутер
"""

import asyncio
import logging
from uuid import uuid4

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from core.config import (
    ensure_data_dirs,
    ensure_production_security,
    is_local_deployment,
    settings,
)
from core.error_handler import register_exception_handlers, set_cors_origins
from core.logging_config import configure_logging, request_id_var
from core.platforms import PLATFORM_CONFIG, Platform
from core.rate_limit import (
    get_client_ip,
    is_banned,
    limiter,
    rate_limit_exceeded_handler,
)
from core.redis_preflight import ensure_redis_auth
from routers import (
    admin,
    analytics,
    attributes,
    auth,
    categories,
    constructor,  # /api/constructor/* — конструктор карточки товара (Коммит 16)
    email_router,
    export,
    history,
    import_router,
    kaspi,  # /api/kaspi/* — файловая полоса Kaspi (Коммит 11)
    kaspi_api,  # /api/kaspi-api/* — Shop API: BYO-токен (Коммит 12, flag off)
    kaspi_write,  # /api/kaspi-write/* — создание карточек через API (Коммит 13)
    photos,
    preexport,  # /api/preexport/* — проверки перед выгрузкой (Коммит 17)
    products,
    profiles,
    public,  # /api/public/* — анонимный превью-контур (Коммит 2)
    stats,
    sync,  # /api/sync/* — планировщик синхронизации + TG (Коммит 15)
    templates,
    tnved,
    uzum_api,  # /api/uzum-api/* — Seller Open API: BYO-ключ (Коммит 14, бета)
    uzum_write,  # /api/uzum-write/* — цены/остатки через API (Коммит 14)
    variants,
)
from routers import (
    defaults as defaults_router,
)
from routers import (
    media as media_router,  # /media с авторизацией (замена StaticFiles)
)

# R60/N2: константы деприкации legacy-алиасов шаблонного стора (не путать
# с routers/templates.py — ГЕНЕРАТОР чистых шаблонов, другой модуль)
from routers.export.templates import ALIAS_PATH_PREFIXES, ALIAS_SUNSET_HTTP_DATE
from routers.health import router as health_router
from routers.migrate_router import router as migrate_router
from services.admin_bootstrap import bootstrap_initial_admin

# R-35 (В-12): формат с датой и request-id вместо голого basicConfig;
# при уже настроенном root (pytest/gunicorn) — no-op
configure_logging()
logger = logging.getLogger(__name__)

# R50: fail-fast гейты прода (SECRET_KEY, COOKIE_SECURE) — здесь, а не в
# model_validator Settings: миграции/celery импортируют core.config и не
# должны блокироваться HTTP-флагами. Этот вызов — единственная точка,
# где "небезопасный прод" отказывается стартовать (до приёма трафика).
ensure_production_security()

# R61 (§26.7): fail-fast при расхождении пароля Redis. Инцидент 23.12:
# requirepass у сервера при пустом REDIS_PASSWORD у клиентов ломал не
# статические эндпоинты, а первый же POST миграции — 500 после 20 ретраев
# result-backend'а («HELLO must be called with the client already
# authenticated»). Теперь PING по итоговому REDIS_URL на старте: AUTH-
# расхождение — RuntimeError с рецептом, транзиентная недоступность —
# только warning (celery ретраит сам). Воркеры/beat проверяют брокер
# аналогично через сигналы worker_init/beat_init (celery_app.py).
ensure_redis_auth(settings.redis_url_with_auth, source="backend")


def _init_sentry() -> None:
    """R-35 (В-12): поля SENTRY_* в конфиге были, но sentry_sdk.init не
    вызывался нигде — интеграция существовала только на бумаге. Теперь:
    DSN задан → инициализируем (пакет опционален, ошибки импорта не фатальны).
    """
    dsn = getattr(settings, "SENTRY_DSN", "")
    if not dsn:
        return
    try:
        import sentry_sdk
    except ImportError:
        logger.warning("SENTRY_DSN задан, но sentry-sdk не установлен — Sentry отключён")
        return
    sentry_sdk.init(
        dsn=dsn,
        environment=getattr(settings, "SENTRY_ENVIRONMENT", "development"),
        release=getattr(settings, "SENTRY_RELEASE", "local"),
        send_default_pii=False,
        traces_sample_rate=0.0,
    )
    logger.info("Sentry инициализирован (env=%s)", settings.SENTRY_ENVIRONMENT)


_init_sentry()

# Стартовый админ из ADMIN_USERNAME/ADMIN_EMAIL/ADMIN_PASSWORD (если заданы
# и такого пользователя ещё нет). Сбои не роняют приложение — только лог.
bootstrap_initial_admin()

# Было В-6 из код-ревью: /docs, /redoc и /openapi.json были доступны в проде
# и раскрывали полную карту API (в т.ч. внутренние эндпоинты).
# В production полностью отключаем; в dev оставляем.
_IS_PRODUCTION = getattr(settings, "ENVIRONMENT", "development") == "production"

app = FastAPI(
    title="Marketplace Migrator API",
    version="3.4",
    docs_url=None if _IS_PRODUCTION else "/docs",
    redoc_url=None if _IS_PRODUCTION else "/redoc",
    openapi_url=None if _IS_PRODUCTION else "/openapi.json",
)

# ============================================================
# 0. Централизованная обработка ошибок
# ============================================================
register_exception_handlers(app)


# ============================================================
# 1. Ban-check middleware
# ============================================================
@app.middleware("http")
async def ban_check_middleware(request: Request, call_next):
    """
    Проверяет бан IP и user_id перед обработкой запроса.
    Пропускает: healthcheck, статику, docs, OPTIONS (preflight).

    R-35 (В-6): проверки банов ушли в threadpool (asyncio.to_thread) —
    sync-redis-клиент больше не блокирует event loop каждого запроса;
    Redis недоступен → исключение (fail-closed), но без латентности для лупа.

    Асимметрия (В-9): здесь проверяем ТОЛЬКО баны по sub из токена —
    авторизация по роли всегда идёт через БД (get_current_admin_user),
    поэтому понижение роли применяется сразу и не зависит от содержимого
    токена.
    """
    if request.method == "OPTIONS":
        return await call_next(request)

    path = request.url.path

    if path in ("/api/health", "/docs", "/openapi.json", "/redoc"):
        return await call_next(request)

    ip = get_client_ip(request)
    try:
        if await asyncio.to_thread(is_banned, f"ip:{ip}"):
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": "Доступ временно ограничен из-за подозрительной активности"},
            )
    except Exception as e:
        # Redis недоступен: fail-open — не роняем весь сайт из-за
        # ban-проверки; как в проверке user-бана ниже (review-30)
        logger.warning(f"ban_check: не удалось проверить бан IP {ip}: {e}")

    try:
        # R56 (аудит 08.12): Bearer ИЛИ httpOnly-cookie — раньше бан
        # user:{id} действовал только на Bearer-контур, cookie-сессии
        # того же аккаунта его обходили. get_jwt_payload_cached сам
        # берёт токен из Authorization, затем из куки (кэш — R-35).
        from core.auth import get_jwt_payload_cached

        payload = get_jwt_payload_cached(request)
        if payload and "sub" in payload:
            user_id = str(payload["sub"])
            if await asyncio.to_thread(is_banned, f"user:{user_id}"):
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "Ваш аккаунт временно заблокирован"},
                )
    except Exception as e:
        # decode_token невалидный токен не бросает — сюда попадаем по факту
        # только при недоступности Redis
        logger.warning(f"ban_check: не удалось проверить бан пользователя: {e}")

    response = await call_next(request)
    return response


# ============================================================
# 1c. Deprecation/Sunset на legacy-алиасах шаблонных эндпоинтов (R60/N2)
# ============================================================
# Канон — /api/templates/{official,personal}/*; прежние /api/export/
# ozon-template/* и /api/export/my-templates/* — алиасы до ALIAS_SUNSET_
# HTTP_DATE (+90 дней с 2026-12-22, дата — routers/export/templates.py).
# Middleware, а не per-route dependency: заголовки обязаны стоять и на
# ошибках, и на прямых Response (download отдаёт Response сам —
# dependency-инъекция его не покрывает). Срабатывает на точный префикс
# alias-группы, канонические пути не задевает.
@app.middleware("http")
async def deprecated_alias_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    for prefix in ALIAS_PATH_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            response.headers["Deprecation"] = "true"
            response.headers["Sunset"] = ALIAS_SUNSET_HTTP_DATE
            break
    return response


# ============================================================
# 1b. Request-ID middleware (Correlation-ID, R-35 В-12)
# ============================================================
# Регистрируется ПОСЛЕ ban_check → в рантайме стоит ВНЕШНЕГО него:
# request-id известен уже логам ban_check и доступен в ответах 403/500.
@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    """Сквозной id запроса для склейки логов и сопоставления с ответом.

    Входящий X-Request-ID (короткая печатная ASCII-строка) принимается
    эхом — удобно прокидывать id из nginx; иначе генерируется новый.
    id попадает в заголовок ответа X-Request-ID и в каждую запись
    лога через RequestIdFilter (core/logging_config.py).
    """
    rid = (request.headers.get("x-request-id") or "").strip()
    if not (rid and rid.isascii() and rid.isprintable() and len(rid) <= 64):
        rid = uuid4().hex[:16]
    token = request_id_var.set(rid)
    request.state.request_id = rid
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = rid
    return response


# ============================================================
# 2. GZip — сжатие API-ответов ≥1 КБ (списки товаров/спеков
#    сжимаются в 5–10 раз; XLSX/ZIP уже сжаты и повторно не жмутся)
# ============================================================
app.add_middleware(GZipMiddleware, minimum_size=1024)


# ============================================================
# 3. SlowAPI — глобальный rate-limit
# ============================================================
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)


# ============================================================
# 4. CORS — САМЫЙ ВНЕШНИЙ middleware (добавляется последним)
# ============================================================
# Было Н-1 из код-ревью: dev-origins (localhost:5173/3000) попадали в
# CORS всегда, включая production, вместе с allow_credentials=True.
# Теперь dev-origins добавляются ТОЛЬКО вне production; в проде список
# строится исключительно из settings.CORS_ORIGINS.


def _build_cors_origins(*, is_production: bool, configured: list[str]) -> list[str]:
    """Разрешённые CORS-origins.

    Вне production к настроенным origins добавляются локальные dev-адреса
    (Vite 5173 и альтернативный 3000). В production — только явные
    settings.CORS_ORIGINS. Дубликаты схлопываются, порядок сохраняется.
    """
    local_origins = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]
    if is_production:
        return list(dict.fromkeys(configured))
    return list(dict.fromkeys(local_origins + configured))


config_origins = []
if hasattr(settings, "CORS_ORIGINS") and settings.CORS_ORIGINS:
    if isinstance(settings.CORS_ORIGINS, str):
        config_origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
    else:
        config_origins = list(settings.CORS_ORIGINS)

# R54: локальный стенд с ENVIRONMENT=production (.env от прода) — это НЕ
# боевой деплой: фронт живёт на http://localhost:5173 и ходит в API напрямую
# (браузер → localhost:8000, cross-origin). Без dev-origins в списке каждый
# запрос падал CORS-блокировкой — фронт показывал «Failed to fetch» даже при
# живом backend. Публичный домен в конфиге → строгий CORS как раньше.
_PROD_LOCAL_STAND = _IS_PRODUCTION and is_local_deployment(settings)
if _PROD_LOCAL_STAND:
    logger.warning(
        "R54: ENVIRONMENT=production на локальном стенде — в CORS добавлены "
        "dev-origins (localhost:5173/3000), иначе локальный фронт получит "
        "«Failed to fetch». Боевой деплой так не конфигурировать: задайте "
        "публичный домен в PUBLIC_URL/APP_DOMAIN."
    )

allowed_origins = _build_cors_origins(
    is_production=_IS_PRODUCTION and not _PROD_LOCAL_STAND,
    configured=config_origins,
)

# С-2 (постмортем 03.12): тот же список origin'ов передаётся в error_handler —
# generic-обработчик 500 отвечает ВНЕ стека middleware (ServerErrorMiddleware),
# CORSMiddleware эти ответы не видит, и CORS-заголовки приходится проставлять
# вручную (см. _cors_and_request_id_headers в core/error_handler.py).
set_cors_origins(allowed_origins)

if _IS_PRODUCTION and not allowed_origins:
    logger.warning(
        "CORS_ORIGINS не задан в production: кросс-доменные запросы с "
        "credentials будут отклоняться (штатно, если фронт и API живут "
        "на одном домене за reverse-proxy)"
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============================================================
# Роутеры
# ============================================================
app.include_router(health_router)
app.include_router(migrate_router)
app.include_router(variants.router)
app.include_router(stats.router)
app.include_router(attributes.router)
app.include_router(photos.router)
app.include_router(templates.router)
app.include_router(products.router)
app.include_router(import_router.router)
app.include_router(export.router)
app.include_router(auth.router)
app.include_router(email_router.router)
app.include_router(media_router.router)
app.include_router(categories.router)
app.include_router(history.router)
app.include_router(defaults_router.router)
app.include_router(tnved.router)
app.include_router(profiles.router)  # профили миграции (площадка + дефолты)
app.include_router(admin.router)  # админ-панель: пользователи/роли/статистика
app.include_router(analytics.router)  # аналитика селлера: заполненность/категории/правки
app.include_router(public.router)  # публичный превью-контур (Коммит 2)
app.include_router(constructor.router)  # конструктор карточки товара (Коммит 16)
app.include_router(kaspi.router)  # Kaspi файловая полоса: прайс-лист и привязка (Коммит 11)
app.include_router(kaspi_api.router)  # Kaspi Shop API: BYO-токен, справочники, импорт (Коммит 12)
app.include_router(
    kaspi_write.router
)  # Kaspi write-контур: dry-run/commit/rollback + feed (Коммит 13)
app.include_router(uzum_api.router)  # Uzum Seller API: BYO-ключ + диагностика (Коммит 14, бета)
app.include_router(uzum_write.router)  # Uzum write-контур: цены/остатки, dry-run по умолчанию (Коммит 14)
app.include_router(sync.router)  # планировщик синхронизации + TG-уведомления (Коммит 15)
app.include_router(
    preexport.router
)  # проверки перед выгрузкой: EAN/GTIN + чеклист сертификатов (Коммит 17)

# ============================================================
# Статика: раздача скачанных фото
# ============================================================
# R43: каталоги данных создаёт стартующий процесс (а не import-момент
# core/config.py — из-за него one-shot сервис migrate падал на Linux
# с root-owned bind-mount ./backend). Здесь — fail-fast с инструкцией:
# если каталоги не создаются, лучше упасть на старте с понятным
# сообщением, чем отдавать сырые 500 на каждом запросе к ФС.
try:
    ensure_data_dirs()
except OSError as e:
    raise RuntimeError(
        f"Не удалось создать каталоги данных ({e}). Контейнер работает от "
        "non-root пользователя app (R29), а каталог не доступен для записи. "
        "Перезапустите стек: docker compose up -d — стартовый сервис volumes_fix "
        "исправит права (bind-mount ./backend и volume'ы media/ozon_templates). "
        "Ручное лечение: docker compose run --rm -u 0 backend "
        "chown -R app:app /app/photos /app/data /app/media /app/templates/ozon"
    ) from e
# /media раздаёт routers/media.py с авторизацией (владелец/админ),
# а nginx проксирует /media на backend (см. deploy/nginx/conf.d)


# ============================================================
# Служебные эндпоинты
# ============================================================
@app.get("/api/platforms")
def get_platforms():
    """Получить список доступных платформ.

    R-35 (В-14): итерируем по общему ключу — раньше PLATFORM_CONFIG[p.value]
    падал бы с KeyError при любом расхождении enum и реестра. Пары без
    конфигурации не показываются; сам рассинхрон ловит тест реестра
    (tests/test_platform_registry.py), требующий полного совпадения
    ключей Platform / PLATFORM_CONFIG / PRICE_RULES.
    """
    return {
        "platforms": [
            {
                "id": p.value,
                "name": cfg["name"],
                "color": cfg["color"],
            }
            for p in Platform
            if (cfg := PLATFORM_CONFIG.get(p.value)) is not None
        ]
    }


@app.get("/")
def root():
    """Корневой эндпоинт"""
    return {
        "message": "Marketplace Migrator API v3.4 (Rate-limited)",
        "platforms": Platform.all_values(),
        "docs": "/docs" if not _IS_PRODUCTION else "disabled",
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
