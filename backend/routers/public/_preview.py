"""Загрузка файла и сессии превью: POST /preview, GET /preview/{token},
POST /preview/{token}/target, POST /preview/{token}/columns (Коммит 2).

Тяжёлый пайплайн (чтение таблицы, детекция парсера, валидация, mapping)
выполняется в threadpool — как у файлового импорта (B-1): openpyxl и
sync-SessionLocal не блокируют event loop.

Лимиты POST /preview (5/day + 1/10sec на IP) считаются вручную в
services/public_preview.check_upload_rate_limit — не через slowapi: нужны
точный код RATE_LIMITED в конверте и заголовок Retry-After.
"""

import asyncio
import logging

from fastapi import APIRouter, File, Form, Request, Response, UploadFile
from pydantic import BaseModel, Field

from core.rate_limit import get_client_ip, limiter
from services import funnel, public_preview
from services.public_preview import (
    apply_columns,
    check_upload_rate_limit,
    ensure_enabled,
    load_session_or_410,
    process_upload,
    public_response,
    recompute_target,
    update_session,
    validate_target,
    validate_upload,
)

logger = logging.getLogger(__name__)
router = APIRouter()


class TargetRequest(BaseModel):
    target: str = Field(min_length=1, max_length=40)


class ColumnMapRequest(BaseModel):
    """{column_map}: семантическое поле → название колонки файла."""

    column_map: dict[str, str] = Field(default_factory=dict, max_length=32)


def _no_store(response: Response) -> None:
    """Все публичные ответы — без кэширования (персональные данные анонима)."""
    response.headers["Cache-Control"] = "no-store"


@router.post("/preview", status_code=201)
async def upload_preview(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    target: str = Form("ozon"),
):
    """Анонимная загрузка файла (≤5 МБ, ≤50 строк) → 201 {token, payload}."""
    ensure_enabled()
    _no_store(response)

    ip = get_client_ip(request)
    check_upload_rate_limit(ip)  # 429 RATE_LIMITED + Retry-After

    target = validate_target(target)

    # Размер до чтения тела (Starlette спулит multipart на диск — R29 С-1);
    # страховочная проверка после чтения — в validate_upload
    public_preview.check_file_size(file.size)

    contents = await file.read()
    file_type = validate_upload(file.filename, contents)  # 413 / 400

    funnel.emit("public_upload", request=request)

    try:
        token, session = await asyncio.to_thread(process_upload, contents, file_type, target)
    except Exception as e:
        # AppException уже несёт код (TOO_MANY_ROWS / PARSE_FAILED / …);
        # в журнал воронки — public_parse_fail с причиной
        funnel.emit(
            "public_parse_fail",
            request=request,
            props={"reason": getattr(e, "error_code", type(e).__name__)},
        )
        raise

    funnel.emit(
        "public_parse_ok",
        token=token,
        request=request,
        props={
            "source": session.get("source_platform"),
            "target": target,
            "rows": session.get("rows_total"),
        },
    )
    return public_response(token, session)


@limiter.limit("60/minute")
@router.get("/preview/{token}")
async def get_preview(request: Request, response: Response, token: str):
    """Payload повторно (после регистрации фронт восстанавливает состояние)."""
    ensure_enabled()
    _no_store(response)

    session = load_session_or_410(token)  # 410 SESSION_EXPIRED
    return public_response(token, session)


@limiter.limit("30/minute")
@router.post("/preview/{token}/target")
async def change_target(request: Request, response: Response, token: str, body: TargetRequest):
    """Смена целевой площадки → пересчёт категорий/валидации/правил."""
    ensure_enabled()
    _no_store(response)

    target = validate_target(body.target)
    session = load_session_or_410(token)

    session = await asyncio.to_thread(recompute_target, session, target)
    update_session(token, session)

    funnel.emit("public_target_change", token=token, request=request, props={"target": target})
    return public_response(token, session)


@limiter.limit("30/minute")
@router.post("/preview/{token}/columns")
async def apply_column_map(
    request: Request, response: Response, token: str, body: ColumnMapRequest
):
    """Маппинг колонок unknown-шаблона → сборка товаров и полный расчёт."""
    ensure_enabled()
    _no_store(response)

    session = load_session_or_410(token)

    session = await asyncio.to_thread(apply_columns, session, body.column_map)
    update_session(token, session)

    funnel.emit(
        "public_columns_applied",
        token=token,
        request=request,
        props={"fields": sorted(body.column_map.keys())},
    )
    return public_response(token, session)
