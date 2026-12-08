"""Kaspi Shop API: BYO-токен, справочники, импорт-джобы (Коммит 12).

Флаг KASPI_API_ENABLED выключен по умолчанию: ВСЕ эндпоинты начинаются
гейтом ensure_enabled() → 404 KASPI_API_DISABLED, ноль сетевых вызовов.

Маршруты:
  POST   /api/kaspi-api/credentials         — сохранить токен (живая проверка)
  GET    /api/kaspi-api/credentials         — маска + время проверки (не токен!)
  DELETE /api/kaspi-api/credentials         — revoke + сброс кэша спеков
  GET    /api/kaspi-api/specs/categories    — справочник категорий (кэш 24 ч)
  GET    /api/kaspi-api/specs/attributes    — характеристики категории
  GET    /api/kaspi-api/specs/attribute-values — значения enum-характеристики
  POST   /api/kaspi-api/import-jobs         — постановка импорта (очередь kaspi_api)
  GET    /api/kaspi-api/import-jobs/{id}    — состояние джобы (polling)
  GET    /api/kaspi-api/import-jobs/{id}/events — SSE-прогресс (тот же JSON)

Токен: шифруется MultiFernet и живёт только в kaspi_credentials; наружу —
маска «••••1234». В логи/аудит токен не попадает (клиент логирует
method+path+status без заголовков).
"""

import asyncio
import logging
import secrets

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from core.auth import get_current_user
from core.exceptions import AppException, ValidationError
from core.rate_limit import limiter
from core.sse import SSE_HEADERS, task_events
from database.models import User
from services import kaspi_api_client as api
from services import kaspi_credentials, kaspi_specs

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/kaspi-api", tags=["Kaspi API"])

# Токены и джобы — редкие операции; справочники читает конструктор
RATE_CREDENTIALS = "5/minute"
RATE_SPECS = "10/minute"
RATE_JOB_READ = "60/minute"


class TokenRequest(BaseModel):
    """Токен из кабинета Kaspi (Настройки → Токен API)."""

    token: str = Field(..., min_length=8, max_length=256)


class ImportJobRequest(BaseModel):
    """Товары в формате JSON-схемы импорта §3.1 (sku/title/brand/category/
    description/attributes/images, weight — строкой)."""

    items: list[dict] = Field(..., min_length=1, max_length=api.MAX_IMPORT_ITEMS)


# ---------------------------------------------------------------------------
# Credentials (BYO-токен)
# ---------------------------------------------------------------------------


@limiter.limit(RATE_CREDENTIALS)
@router.post("/credentials")
async def save_credentials(
    request: Request,
    body: TokenRequest,
    current_user: User = Depends(get_current_user),
):
    """Сохранить токен: живая проверка (1 вызов) → шифрование → маска."""
    api.ensure_enabled()  # 404 KASPI_API_DISABLED — контур выключен
    token = body.token.strip()
    if not token:
        raise ValidationError("Пустой токен — вставьте строку из кабинета Kaspi")

    # Живая проверка: GET categories (§2.1). Сетевые ошибки пробрасываются
    # честно (503/429) — «токен плохой» только при 401/403 от Kaspi
    valid = await asyncio.to_thread(api.validate_token, current_user.id, token)
    if not valid:
        raise AppException(
            message=(
                "Kaspi не подтвердил токен. Сформируйте его в кабинете: "
                "Настройки → Токен API (доступен руководителю компании)."
            ),
            status_code=400,
            error_code="KASPI_TOKEN_INVALID",
        )

    info = await asyncio.to_thread(
        kaspi_credentials.save_credential, current_user.id, token, check_ok=True
    )
    return info


@limiter.limit(RATE_CREDENTIALS)
@router.get("/credentials")
async def get_credentials(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Токен есть/нет + маска + время последней проверки. Сам токен НЕ отдаём."""
    api.ensure_enabled()
    return await asyncio.to_thread(kaspi_credentials.credential_info, current_user.id)


@limiter.limit(RATE_CREDENTIALS)
@router.delete("/credentials")
async def revoke_credentials(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Отозвать токен: revoke + сброс кэша спеков (они привязаны к токену)."""
    api.ensure_enabled()
    revoked = await asyncio.to_thread(kaspi_credentials.revoke_credential, current_user.id)
    return {"has_token": False, "revoked": revoked}


# ---------------------------------------------------------------------------
# Справочники (динамические спеки для конструктора, кэш 24 ч)
# ---------------------------------------------------------------------------


def _token_or_409(user_id: int) -> str:
    token = kaspi_credentials.get_active_token(user_id)
    if not token:
        raise AppException(
            message=(
                "Сначала сохраните токен Kaspi API (Настройки → Токен API в кабинете, "
                "затем поле «Токен» на этой странице)"
            ),
            status_code=409,
            error_code="KASPI_TOKEN_MISSING",
        )
    return token


@limiter.limit(RATE_SPECS)
@router.get("/specs/categories")
async def specs_categories(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Категории справочника (§2.1) — кэш per-user 24 ч."""
    api.ensure_enabled()
    token = _token_or_409(current_user.id)
    data = await asyncio.to_thread(kaspi_specs.get_categories, current_user.id, token)
    return {"items": data}


@limiter.limit(RATE_SPECS)
@router.get("/specs/attributes")
async def specs_attributes(
    request: Request,
    category: str = "",
    current_user: User = Depends(get_current_user),
):
    """Характеристики категории (§2.2): mandatory/enum для формы конструктора."""
    api.ensure_enabled()
    if not category.strip():
        raise ValidationError("Укажите категорию (query category=)")
    token = _token_or_409(current_user.id)
    data = await asyncio.to_thread(
        kaspi_specs.get_attributes, current_user.id, token, category.strip()
    )
    return {"items": data}


@limiter.limit(RATE_SPECS)
@router.get("/specs/attribute-values")
async def specs_attribute_values(
    request: Request,
    category: str = "",
    attribute: str = "",
    current_user: User = Depends(get_current_user),
):
    """Возможные значения enum-характеристики (§2.3)."""
    api.ensure_enabled()
    if not category.strip() or not attribute.strip():
        raise ValidationError("Укажите категорию и характеристику (category=, attribute=)")
    token = _token_or_409(current_user.id)
    data = await asyncio.to_thread(
        kaspi_specs.get_attribute_values,
        current_user.id,
        token,
        category.strip(),
        attribute.strip(),
    )
    return {"items": data}


# ---------------------------------------------------------------------------
# Импорт-джобы (асинхронно: очередь kaspi_api, поллинг модерации)
# ---------------------------------------------------------------------------


@limiter.limit("5/minute")
@router.post("/import-jobs")
async def create_import_job(
    request: Request,
    body: ImportJobRequest,
    current_user: User = Depends(get_current_user),
):
    """Постановка импорта в очередь kaspi_api. Idempotency: job_id."""
    api.ensure_enabled()
    _token_or_409(current_user.id)  # токен есть — иначе 409 сразу

    from tasks import kaspi_api_import_task

    job_id = secrets.token_urlsafe(12)
    kaspi_api_import_task.apply_async(
        (current_user.id, body.items, job_id), queue="kaspi_api"
    )
    return {"job_id": job_id, "status": "dispatching", "total": len(body.items)}


@limiter.limit(RATE_JOB_READ)
@router.get("/import-jobs/{job_id}")
async def get_import_job(
    request: Request,
    job_id: str,
    current_user: User = Depends(get_current_user),
):
    """Состояние джобы: dispatching → uploaded (модерация) → finished/failed."""
    api.ensure_enabled()
    state = await asyncio.to_thread(api.load_job_state, job_id)
    if state is None:
        raise AppException(
            message="Задача не найдена или истекла (72 часа)",
            status_code=404,
            error_code="NOT_FOUND",
        )
    api.assert_job_owner(state, current_user.id)
    return api.public_job_state(state)


@limiter.limit(RATE_JOB_READ)
@router.get("/import-jobs/{job_id}/events")
async def stream_import_job(
    request: Request,
    job_id: str,
    current_user: User = Depends(get_current_user),
):
    """SSE-прогресс джобы (кадр = JSON из GET, терминальные статусы закрывают)."""
    api.ensure_enabled()
    state = await asyncio.to_thread(api.load_job_state, job_id)
    if state is None:
        raise AppException(
            message="Задача не найдена или истекла (72 часа)",
            status_code=404,
            error_code="NOT_FOUND",
        )
    api.assert_job_owner(state, current_user.id)

    def _fetch() -> dict:
        current = api.load_job_state(job_id)
        return api.public_job_state(current) if current else {"status": "failed"}

    return StreamingResponse(
        task_events(
            _fetch,
            terminal={"finished", "failed", "moderation_timeout"},
            initial=api.public_job_state(state),
        ),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )
