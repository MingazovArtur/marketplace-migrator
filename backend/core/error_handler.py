"""
Централизованный обработчик ошибок FastAPI.
Все исключения ловятся здесь и возвращаются в едином формате.
"""

import logging

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from core.exceptions import AppException
from core.logging_config import request_id_var

logger = logging.getLogger(__name__)

# С-2 (постмортем 03.12): origin'ы для ручной простановки CORS на 500.
# Заполняется из main.py (set_cors_origins) тем же списком, что идёт в
# CORSMiddleware, — иначе цикл импортов (main импортирует этот модуль).
_ALLOWED_ORIGINS: set[str] = set()


def set_cors_origins(origins: list[str]) -> None:
    """main.py передаёт сюда итоговый allow_origins (см. комментарий выше)."""
    _ALLOWED_ORIGINS.clear()
    _ALLOWED_ORIGINS.update(origins)


def _cors_and_request_id_headers(request: Request) -> dict[str, str]:
    """CORS + X-Request-ID для ответов exception-handler'ов (С-2).

    generic_exception_handler выполняется в ServerErrorMiddleware — ВНЕ
    стека пользовательских middleware: ответ на 500 не проходит через
    CORSMiddleware и request_id_middleware, поэтому браузер на другом
    origin не может прочитать тело ошибки, а в логах нет склейки с id.
    Здесь повторяем их вручную. Точечное совпадение Origin со списком
    (allow_credentials=True запрещает «*» — эхо конкретного origin, как
    у CORSMiddleware).
    """
    headers: dict[str, str] = {}
    origin = request.headers.get("origin")
    if origin and origin in _ALLOWED_ORIGINS:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
        headers["Vary"] = "Origin"
    # request.state.request_id живёт дольше contextvar'а: middleware
    # сбрасывает его в finally при пробросе исключения наверх
    rid = getattr(request.state, "request_id", None) or request_id_var.get()
    if rid and rid != "-":
        headers["X-Request-ID"] = str(rid)
    return headers


def format_error_response(
    status_code: int,
    message: str,
    error_code: str = "INTERNAL_ERROR",
    details: dict = None,
) -> dict:
    """Единый формат ответа об ошибке."""
    return {
        "success": False,
        "error": {
            "code": error_code,
            "message": message,
            "details": details or {},
        },
    }


async def app_exception_handler(request: Request, exc: AppException):
    """Обработчик кастомных исключений приложения."""
    logger.warning(
        f"AppException: {exc.error_code} — {exc.message}",
        extra={"path": request.url.path, "method": request.method},
    )
    return JSONResponse(
        status_code=exc.status_code,
        content=format_error_response(
            status_code=exc.status_code,
            message=exc.message,
            error_code=exc.error_code,
            details=exc.details,
        ),
        # Коммит 2: AppException может нести заголовки (Retry-After у 429 и т.п.)
        headers=getattr(exc, "headers", None),
    )


async def http_exception_handler(request: Request, exc: HTTPException):
    """Обработчик стандартных HTTPException.

    Н-2 (постмортем 03.12): прокидываем exc.headers — раньше терялся
    WWW-Authenticate у 401 от get_current_user (клиент не видел схемы
    вызова). exc.headers может быть None — JSONResponse это допускает.
    """
    return JSONResponse(
        status_code=exc.status_code,
        content=format_error_response(
            status_code=exc.status_code,
            message=exc.detail,
            error_code="HTTP_ERROR",
        ),
        headers=exc.headers,
    )


async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Обработчик ошибок валидации Pydantic."""
    errors = exc.errors()
    human_errors = []
    for err in errors:
        loc = " → ".join(str(part) for part in err["loc"] if part != "body")
        human_errors.append(
            {
                "field": loc or "body",
                "message": err["msg"],
                "type": err["type"],
            }
        )

    logger.warning(f"Validation error on {request.url.path}: {human_errors}")
    return JSONResponse(
        status_code=422,
        content=format_error_response(
            status_code=422,
            message="Ошибка валидации входных данных",
            error_code="VALIDATION_ERROR",
            details={"fields": human_errors},
        ),
    )


async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError):
    """Обработчик ошибок БД — скрываем детали от клиента."""
    logger.exception(f"Database error on {request.url.path}: {exc}")
    return JSONResponse(
        status_code=500,
        content=format_error_response(
            status_code=500,
            message="Внутренняя ошибка сервера базы данных",
            error_code="DATABASE_ERROR",
        ),
    )


async def generic_exception_handler(request: Request, exc: Exception):
    """Фолбэк для всех необработанных исключений."""
    logger.exception(f"Unhandled error on {request.url.path}: {exc}")
    return JSONResponse(
        status_code=500,
        content=format_error_response(
            status_code=500,
            message="Внутренняя ошибка сервера",
            error_code="INTERNAL_ERROR",
        ),
        # С-2: ответ формируется вне стека middleware — CORS и request-id
        # проставляем вручную (см. _cors_and_request_id_headers)
        headers=_cors_and_request_id_headers(request),
    )


def register_exception_handlers(app):
    """Регистрирует все обработчики в FastAPI приложении."""
    app.add_exception_handler(AppException, app_exception_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(SQLAlchemyError, sqlalchemy_exception_handler)
    app.add_exception_handler(Exception, generic_exception_handler)
