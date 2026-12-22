"""Uzum Seller Open API: BYO-ключ клиент (Коммит 14, прод-бета).

Строится СТРОГО по снятой спеке — docs/uzum-seller-api.md +
docs/uzum-seller-openapi.json (снапшот 2026-12-22). Живой валидации нашим
ключом НЕТ (теория пробы опровергнута на Kaspi): контракт проверяют тесты
против спеки, прод валидируют пользователи через diagnostics/dry-run.

Инварианты контура (проверяются тестами):
  1. UZUM_API_ENABLED=False или runtime kill-switch → НОЛЬ сетевых
     вызовов: гейт ensure_enabled() в каждом методе и в _request
     (defense in depth — включая отложенные celery-задачи).
  2. SSRF: только https, только uzum.uz-домены из UZUM_API_BASE_URL,
     follow_redirects=False, таймаут UZUM_API_TIMEOUT_SEC, ответ
     <= UZUM_API_MAX_RESPONSE_BYTES (2 МБ).
  3. Ключ — ТОЛЬКО заголовок Authorization (без Bearer, спека §1):
     не в URL, не в query, не в логах (метод+path+status), не в аудит.
  4. Адаптивный token-bucket: старт консервативно (1 r/s, 500 чтений и
     200 write-операций в день), после ответов подстраивается по
     заголовкам X-RateLimit-* (спека §8); 429 — пауза до пополнения по
     Replenish-Rate; дневной бюджет — по Remaining-Per-Day.
  5. Circuit breaker: 5xx → контур пользователя закрыт на 30 с.
  6. Телеметрия вместо пробы: каждый ответ → uzum_api_observations
     (14.5), без ключей/PII.

Деградация: сеть/таймаут/5xx/breaker → 503 UZUM_API_UNAVAILABLE /
UZUM_API_CB — файловая полоса .xlsm (GET /api/export/xlsx/uzum) жива
всегда.
"""

import contextlib
import json
import logging
import time
import uuid
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from core.config import settings
from core.exceptions import AppException
from core.logging_config import request_id_var
from core.redis_client import redis_client
from services import uzum_telemetry

logger = logging.getLogger(__name__)

# ==================== Формат (спека, docs/uzum-seller-api.md) ====================

# Спека §1: Authorization: <API_TOKEN> БЕЗ префикса Bearer
AUTH_HEADER = "Authorization"
# Спека §8: заголовки адаптивного токен-бакета
RATE_HEADERS = {
    "tokens": "X-RateLimit-Remaining",
    "replenish_rate": "X-RateLimit-Replenish-Rate",
    "burst": "X-RateLimit-Burst-Capacity",
    "requested_tokens": "X-RateLimit-Requested-Tokens",
    "daily_limit": "X-RateLimit-Limit-Per-Day",
    "daily_remaining": "X-RateLimit-Remaining-Per-Day",
}

# Кэши (ТЗ 14.3): магазины 24 ч, SKU 1 ч, остатки 15 мин
SHOPS_TTL_SEC = 24 * 3600
SKU_TTL_SEC = 3600
STOCKS_TTL_SEC = 15 * 60
PAGE_SIZE = 100
MAX_PAGES = 100

# Пейсинг: максимум ожидания одного слота (сек) — дольше честная 429
MAX_PACING_WAIT_SEC = 30.0
# 429: максимум повторов внутри одного вызова в wait-режиме
MAX_429_RETRIES = 3

# ==================== Redis-ключи контура ====================

BUCKET_PREFIX = "uzum:api:bucket:"
CB_PREFIX = "uzum:api:cb:"
SHOPS_PREFIX = "uzum:api:shops:"
SKU_PREFIX = "uzum:api:sku:"
STOCKS_PREFIX = "uzum:api:stocks:"
READS_PREFIX = "uzum:api:reads:"
WRITES_PREFIX = "uzum:api:writes:"
KILL_KEY = "uzum:api:kill"


# ==================== Ошибки контура ====================


def _api_error(code: str, status_code: int, message: str, headers: dict | None = None):
    return AppException(
        message=message, status_code=status_code, error_code=code, details={}, headers=headers
    )


class UzumAPIDisabled(AppException):
    """Контур выключен конфигурацией (404): ни одного сетевого вызова."""

    def __init__(self):
        super().__init__(
            message=(
                "Uzum Seller API выключен конфигурацией (UZUM_API_ENABLED=false). "
                "Используйте файловую полосу: выгрузка .xlsm для кабинета Uzum."
            ),
            status_code=404,
            error_code="UZUM_API_DISABLED",
        )


class UzumAPIKilled(AppException):
    """Runtime kill-switch: администратор мгновенно погасил контур (503)."""

    def __init__(self):
        super().__init__(
            message=(
                "Uzum Seller API временно выключен администратором (kill-switch). "
                "Файловая полоса .xlsm работает без ограничений."
            ),
            status_code=503,
            error_code="UZUM_API_KILLED",
        )


class UzumAPIUnavailable(AppException):
    """Сеть/таймаут/5xx — контур деградировал (503), .xlsm-полоса жива."""

    def __init__(self, message: str, code: str = "UZUM_API_UNAVAILABLE"):
        super().__init__(message=message, status_code=503, error_code=code)


class UzumTokenInvalid(AppException):
    """401: заголовок Authorization отсутствует/пуст (ключ невалиден)."""

    def __init__(self, message: str | None = None):
        super().__init__(
            message=message
            or (
                "Uzum отклонил ключ (401: заголовок Authorization отсутствует/пуст) — "
                "проверьте ключ в кабинете Uzum, раздел «Ключи API»."
            ),
            status_code=400,
            error_code="UZUM_TOKEN_INVALID",
        )


class UzumTokenForbidden(AppException):
    """403 на чтение: ключ не имеет доступа к магазинам."""

    def __init__(self, message: str | None = None):
        super().__init__(
            message=message
            or (
                "Ключ Uzum не имеет доступа к магазинам (403) — выпустите ключ "
                "с нужными правами в кабинете, раздел «Ключи API»."
            ),
            status_code=400,
            error_code="UZUM_TOKEN_FORBIDDEN",
        )


class UzumEditDenied(AppException):
    """403 на запись: ключ без права редактирования (SKU_UPDATE)."""

    def __init__(self):
        super().__init__(
            message=(
                "Ключ Uzum без права редактирования (403 SKU_UPDATE) — выпустите "
                "ключ с разрешением в кабинете Uzum, раздел «Ключи API», "
                "и сохраните его здесь заново."
            ),
            status_code=403,
            error_code="UZUM_EDIT_DENIED",
        )


# ==================== Kill-switch и гейт флага ====================


def kill_switch_active() -> bool:
    """Runtime kill-switch (14.1): админская кнопка, мгновенное действие."""
    try:
        return bool(redis_client.exists(KILL_KEY))
    except Exception:  # pragma: no cover — Redis недоступен: fail-open
        return False


def kill_switch_on() -> None:
    redis_client.set(KILL_KEY, "1")


def kill_switch_off() -> None:
    redis_client.delete(KILL_KEY)


def ensure_enabled() -> None:
    """Гейт: выключенный контур не делает сетевых вызовов НИКОГДА."""
    if not settings.UZUM_API_ENABLED:
        raise UzumAPIDisabled()
    if kill_switch_active():
        raise UzumAPIKilled()


# ==================== Whitelist origin (SSRF) ====================


def _allowed_origin() -> tuple[str, str]:
    """(base_url, host): только https и только uzum.uz-домены.

    UZUM_API_BASE_URL — единственная точка настройки origin; произвольный
    хост (внутренние адреса, localhost) запрещён: контур не должен
    превращаться в SSRF-прокси через .env. Фиксированный API-хост —
    разрешённое исключение инварианта core/ssrf.py (URL не вводит
    пользователь), как и у Kaspi.
    """
    base = (settings.UZUM_API_BASE_URL or "").strip() or "https://api-seller.uzum.uz"
    parsed = urlparse(base)
    if parsed.scheme != "https" or not parsed.hostname:
        raise _api_error(
            "UZUM_API_MISCONFIGURED",
            500,
            "UZUM_API_BASE_URL должен быть https-адресом "
            "(например, https://api-seller.uzum.uz/api/seller-openapi)",
        )
    host = parsed.hostname.lower()
    if not (host == "uzum.uz" or host.endswith(".uzum.uz")):
        raise _api_error(
            "UZUM_API_MISCONFIGURED",
            500,
            "UZUM_API_BASE_URL: допускаются только домены uzum.uz (whitelist против SSRF)",
        )
    return base.rstrip("/"), host


# ==================== Адаптивный бакет + дневные бюджеты (Redis) ====================


def _bucket_key(user_id: int) -> str:
    return f"{BUCKET_PREFIX}{user_id}"


def load_bucket(user_id: int) -> dict | None:
    """Наблюдаемое состояние бакета (None — ответов ещё не было)."""
    try:
        raw = redis_client.get(_bucket_key(user_id))
        return json.loads(raw) if raw else None
    except Exception:  # pragma: no cover
        return None


def _apply_rate_headers(user_id: int, headers) -> dict | None:
    """Обновить бакет по заголовкам ответа (спека §8). Возвращает срез."""
    snapshot: dict = {}
    for field, header in RATE_HEADERS.items():
        raw = headers.get(header)
        if raw is None:
            continue
        try:
            snapshot[field] = int(float(raw))
        except (TypeError, ValueError):
            continue
    if not snapshot:
        return None
    state = load_bucket(user_id) or {}
    state.update(snapshot)
    state["updated_at"] = time.time()
    try:
        redis_client.set(_bucket_key(user_id), json.dumps(state), ex=48 * 3600)
    except Exception:  # pragma: no cover — бакет не должен ронять запрос
        logger.warning("uzum_api: не удалось сохранить бакет user=%s", user_id)
    return {k: state.get(k) for k in RATE_HEADERS}


def _pacing_delay_sec(user_id: int) -> float:
    """Сколько ещё ждать до следующего слота (пейсинг 1/rate).

    До первых ответов — консервативный UZUM_API_RPS_START; после —
    наблюдаемый X-RateLimit-Replenish-Rate.
    """
    rate = max(0.1, float(settings.UZUM_API_RPS_START))
    state = load_bucket(user_id)
    if state and state.get("replenish_rate"):
        rate = max(0.1, float(state["replenish_rate"]))
    last = float((state or {}).get("last_request_at") or 0.0)
    now = time.time()
    ready_at = last + 1.0 / rate
    return max(0.0, ready_at - now)


def _mark_pacing(user_id: int) -> None:
    state = load_bucket(user_id) or {}
    state["last_request_at"] = time.time()
    with contextlib.suppress(Exception):  # pragma: no cover — пейсинг не роняет запрос
        redis_client.set(_bucket_key(user_id), json.dumps(state), ex=48 * 3600)


def _daily_key(prefix: str, user_id: int) -> str:
    day = datetime.now(UTC).strftime("%Y%m%d")
    return f"{prefix}{user_id}:{day}"


_INCR_WITH_TTL = """
local c = redis.call('INCR', KEYS[1])
if c == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return c
"""


def _check_daily(user_id: int, *, is_write: bool) -> None:
    """Свои консервативные счётчики (ТЗ 14.1) + наблюдаемый дневной лимит."""
    limit = int(settings.UZUM_API_WRITES_PER_DAY if is_write else settings.UZUM_API_READS_PER_DAY)
    prefix = WRITES_PREFIX if is_write else READS_PREFIX
    if limit > 0:
        try:
            used = int(redis_client.get(_daily_key(prefix, user_id)) or 0)
        except Exception as e:  # pragma: no cover — Redis недоступен
            raise UzumAPIUnavailable(
                "Хранилище лимитов Uzum API недоступно — попробуйте позже"
            ) from e
        if used >= limit:
            kind = "write-операций" if is_write else "чтений"
            raise _api_error(
                "UZUM_API_BUDGET",
                429,
                f"Дневной лимит Uzum API исчерпан: {limit} {kind}/день. "
                "Лимит обновится на следующий день (UTC); файловая полоса "
                ".xlsm работает без ограничений.",
                headers={"Retry-After": "3600"},
            )
    # Наблюдаемый дневной лимит маркета (Remaining-Per-Day)
    state = load_bucket(user_id)
    daily = (state or {}).get("daily_remaining")
    if daily is not None and int(daily) <= 0:
        raise _api_error(
            "UZUM_API_DAILY",
            429,
            "Дневной лимит запросов Uzum исчерпан (Remaining-Per-Day=0) — "
            "продолжите завтра, файловая полоса .xlsm работает.",
            headers={"Retry-After": "3600"},
        )


def _spend_daily(user_id: int, *, is_write: bool) -> None:
    prefix = WRITES_PREFIX if is_write else READS_PREFIX
    try:
        redis_client.eval(_INCR_WITH_TTL, 1, _daily_key(prefix, user_id), 2 * 3600)
    except Exception:  # pragma: no cover — бюджет не должен ронять запрос
        logger.warning("uzum_api: не удалось списать дневной лимит user=%s", user_id)


def _cb_key(user_id: int) -> str:
    return f"{CB_PREFIX}{user_id}"


def circuit_breaker_open(user_id: int) -> bool:
    """Публичная проверка CB (для честного статуса в UI)."""
    try:
        return bool(redis_client.exists(_cb_key(user_id)))
    except Exception:  # pragma: no cover
        return False


def _trip_circuit(user_id: int) -> None:
    try:
        redis_client.set(_cb_key(user_id), "1", ex=int(settings.UZUM_API_BREAKER_SEC))
    except Exception:  # pragma: no cover
        logger.warning("uzum_api: не удалось открыть circuit breaker user=%s", user_id)


# ==================== Низкоуровневый запрос ====================


def _new_request_id() -> str:
    """Сквозной X-Request-Id: контекст запроса HTTP (если есть) или uuid."""
    try:
        rid = request_id_var.get()
        if rid:
            return str(rid)[:64]
    except Exception:  # pragma: no cover — contextvar без контекста (celery)
        pass
    return uuid.uuid4().hex[:16]


def _request(
    user_id: int,
    token: str,
    method: str,
    path: str,
    *,
    params: dict | None = None,
    content: str | None = None,
    is_write: bool = False,
    wait: bool = True,
    collect_ids: list | None = None,
) -> dict | list:
    """Один запрос к Uzum Seller Open API со всеми инвариантами контура.

    wait=True (диагностика/воркер): пейсинг и 429 пережидаются здесь
    (пауза до пополнения по Replenish-Rate, <= MAX_429_RETRIES повторов);
    wait=False — сразу 429 наружу. collect_ids — куда дописать наши
    X-Request-Id (для отчёта диагностики и тикетов поддержки).
    Лог: метод+path+status (без заголовков и тел — ключ не утекает).
    """
    # Defence in depth: выключенный контур не делает сетевых вызовов
    if not settings.UZUM_API_ENABLED:
        raise UzumAPIDisabled()
    if kill_switch_active():
        raise UzumAPIKilled()

    base, host = _allowed_origin()
    url = f"{base}{path}"
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != host:
        raise _api_error("UZUM_API_MISCONFIGURED", 500, "Uzum API: неожиданный origin запроса")

    if circuit_breaker_open(user_id):
        raise UzumAPIUnavailable(
            f"Uzum API временно недоступен (защита после ошибки сервера, пауза "
            f"{settings.UZUM_API_BREAKER_SEC} с) — файловая полоса .xlsm работает",
            code="UZUM_API_CB",
        )

    attempt_429 = 0
    while True:
        _check_daily(user_id, is_write=is_write)
        # Пейсинг: слот токен-бакета (консервативный, потом адаптивный)
        delay = _pacing_delay_sec(user_id)
        if delay > 0:
            if delay > MAX_PACING_WAIT_SEC:
                raise _api_error(
                    "UZUM_API_RATE_LIMITED",
                    429,
                    f"Uzum API просит сбавить темп — следующий слот через " f"{delay:.0f} с",
                    headers={"Retry-After": str(int(delay) + 1)},
                )
            if wait:
                time.sleep(delay)
            else:
                raise _api_error(
                    "UZUM_API_RATE_LIMITED",
                    429,
                    f"Слишком частые запросы к Uzum API — повторите через " f"{delay:.0f} с",
                    headers={"Retry-After": str(int(delay) + 1)},
                )

        request_id = _new_request_id()
        if collect_ids is not None:
            collect_ids.append(request_id)
        headers = {
            AUTH_HEADER: token,  # спека §1: без Bearer
            "Accept": "application/json",
            "X-Request-Id": request_id,
        }
        if content is not None:
            headers["Content-Type"] = "application/json"

        started = time.monotonic()
        try:
            with (
                httpx.Client(
                    timeout=float(settings.UZUM_API_TIMEOUT_SEC),
                    follow_redirects=False,
                    verify=True,
                ) as client,
                client.stream(method, url, headers=headers, params=params, content=content) as resp,
            ):
                status = resp.status_code
                latency_ms = int((time.monotonic() - started) * 1000)
                bucket = _apply_rate_headers(user_id, resp.headers)
                endpoint = f"{method} {path}"

                if status == 429:
                    _spend_daily(user_id, is_write=is_write)
                    uzum_telemetry.record(
                        user_id,
                        endpoint,
                        status,
                        latency_ms,
                        bucket,
                        error_code="UZUM_API_RATE_LIMITED",
                        request_id=request_id,
                    )
                    logger.warning(
                        "uzum_api: 429 user=%s path=%s attempt=%d",
                        user_id,
                        path,
                        attempt_429 + 1,
                    )
                    if wait and attempt_429 < MAX_429_RETRIES:
                        attempt_429 += 1
                        # Пауза до пополнения по Replenish-Rate (спека §8)
                        state = load_bucket(user_id) or {}
                        rate = max(0.1, float(state.get("replenish_rate") or 0.0))
                        retry_after = resp.headers.get("Retry-After")
                        pause = (
                            max(1.0, float(retry_after))
                            if retry_after and str(retry_after).replace(".", "").isdigit()
                            else 1.0 / rate
                        )
                        time.sleep(min(pause, MAX_PACING_WAIT_SEC))
                        continue
                    retry_after = resp.headers.get("Retry-After") or "60"
                    raise AppException(
                        message=(
                            "Uzum API просит сбавить темп (429). Повтор через "
                            f"{retry_after} с — файловая полоса .xlsm работает."
                        ),
                        status_code=429,
                        error_code="UZUM_API_RATE_LIMITED",
                        details={"retry_after": int(float(retry_after) or 60)},
                        headers={"Retry-After": str(retry_after)},
                    )

                if status == 401:
                    _spend_daily(user_id, is_write=is_write)
                    uzum_telemetry.record(
                        user_id,
                        endpoint,
                        status,
                        latency_ms,
                        bucket,
                        error_code="UZUM_TOKEN_INVALID",
                        request_id=request_id,
                    )
                    logger.info("uzum_api: 401 user=%s path=%s", user_id, path)
                    raise UzumTokenInvalid()

                if status == 403:
                    _spend_daily(user_id, is_write=is_write)
                    code = "UZUM_EDIT_DENIED" if is_write else "UZUM_TOKEN_FORBIDDEN"
                    uzum_telemetry.record(
                        user_id,
                        endpoint,
                        status,
                        latency_ms,
                        bucket,
                        error_code=code,
                        request_id=request_id,
                    )
                    logger.info("uzum_api: 403 user=%s path=%s write=%s", user_id, path, is_write)
                    # Спека: SKU_UPDATE нужен на запись, SKU_READ — на чтение
                    raise UzumEditDenied() if is_write else UzumTokenForbidden()

                if 300 <= status < 400:
                    _spend_daily(user_id, is_write=is_write)
                    logger.warning("uzum_api: неожиданный редирект %d user=%s", status, user_id)
                    raise UzumAPIUnavailable(
                        "Uzum API ответил редиректом — контур редиректы не следует, "
                        "запрос отклонён (защита SSRF)"
                    )

                if status >= 500:
                    _spend_daily(user_id, is_write=is_write)
                    _trip_circuit(user_id)
                    uzum_telemetry.record(
                        user_id,
                        endpoint,
                        status,
                        latency_ms,
                        bucket,
                        error_code="UZUM_API_UNAVAILABLE",
                        request_id=request_id,
                    )
                    logger.warning("uzum_api: %d user=%s path=%s", status, user_id, path)
                    raise UzumAPIUnavailable(
                        f"Uzum API отвечает ошибкой {status} — контур приостановлен "
                        f"на {settings.UZUM_API_BREAKER_SEC} с, файловая полоса .xlsm "
                        "работает"
                    )

                body = _read_capped(resp, int(settings.UZUM_API_MAX_RESPONSE_BYTES))
                _spend_daily(user_id, is_write=is_write)
                _mark_pacing(user_id)
                uzum_telemetry.record(
                    user_id,
                    endpoint,
                    status,
                    latency_ms,
                    bucket,
                    error_code="UZUM_API_ERROR" if status >= 400 else None,
                    request_id=request_id,
                )
                if status >= 400:
                    detail = _error_detail(body)
                    logger.info("uzum_api: %d user=%s path=%s", status, user_id, path)
                    raise _api_error(
                        "UZUM_API_ERROR",
                        502,
                        f"Uzum API отклонил запрос ({status})" + (f": {detail}" if detail else ""),
                    )
                logger.info(
                    "uzum_api: %d user=%s path=%s rid=%s", status, user_id, path, request_id
                )
                return body
        except httpx.TimeoutException as e:
            raise UzumAPIUnavailable(
                f"Uzum API не ответил за {settings.UZUM_API_TIMEOUT_SEC:.0f} с — "
                "попробуйте позже, файловая полоса .xlsm работает"
            ) from e
        except httpx.HTTPError as e:
            raise UzumAPIUnavailable(
                "Uzum API недоступен (сетевая ошибка) — файловая полоса .xlsm работает"
            ) from e


def _read_capped(resp, cap: int):
    """Прочитать тело с потолком (2 МБ): больше — обрыв, не OOM."""
    chunks = []
    total = 0
    for chunk in resp.iter_bytes():
        total += len(chunk)
        if total > cap:
            raise UzumAPIUnavailable(f"Ответ Uzum API больше {cap // (1024 * 1024)} МБ — обрезан")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return {"_raw": raw[:512].decode("utf-8", "replace")}


def _error_detail(body) -> str:
    """Человекочитаемая причина из конверта ошибок Uzum (спека: errors[])."""
    if isinstance(body, dict):
        errors = body.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0]
            if isinstance(first, dict):
                code = str(first.get("code") or "")
                message = str(first.get("message") or "")
                if message:
                    return f"{code}: {message}" if code else message
                return code
        for key in ("message", "error", "_raw"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:300]
    if isinstance(body, str):
        return body[:300]
    return ""


# ==================== Кэши ====================


def _cache_get(key: str):
    try:
        raw = redis_client.get(key)
        return json.loads(raw) if raw else None
    except Exception:  # pragma: no cover
        return None


def _cache_set(key: str, value, ttl: int) -> None:
    try:
        redis_client.set(key, json.dumps(value, ensure_ascii=False), ex=ttl)
    except Exception:  # pragma: no cover
        logger.warning("uzum_api: не удалось записать кэш %s", key.split(":")[-1])


# ==================== Методы API (спека §3–§7) ====================


def shops(user_id: int, token: str, *, refresh: bool = False) -> list[dict]:
    """GET /v1/shops — кэш per-user 24 ч (ТЗ 14.3)."""
    key = f"{SHOPS_PREFIX}{user_id}"
    if not refresh:
        cached = _cache_get(key)
        if cached is not None:
            return cached
    data = _request(user_id, token, "GET", "/v1/shops")
    shops_list = data if isinstance(data, list) else []
    _cache_set(key, shops_list, SHOPS_TTL_SEC)
    return shops_list


def products_page(user_id: int, token: str, shop_id: int, page: int, size: int) -> dict:
    """GET /v1/product/shop/{shopId} — page/size ОБЯЗАТЕЛЬНЫ (спека §4)."""
    return _request(
        user_id,
        token,
        "GET",
        f"/v1/product/shop/{int(shop_id)}",
        params={"page": int(page), "size": int(size)},
    )


def products_all(user_id: int, token: str, shop_id: int, *, size: int = PAGE_SIZE) -> list[dict]:
    """Пагинация карточек до конца (спека §4: totalProductsAmount)."""
    collected: list[dict] = []
    total = None
    for page in range(MAX_PAGES):
        data = products_page(user_id, token, shop_id, page, size)
        if not isinstance(data, dict):
            break
        items = data.get("productList") or []
        collected.extend(items)
        total = data.get("totalProductsAmount")
        if not items or (isinstance(total, int) and len(collected) >= total):
            break
    return collected


def sku_index(user_id: int, token: str, shop_id: int) -> list[dict]:
    """Плоский индекс SKU магазина — кэш 1 ч (ТЗ 14.3).

    Источник old-значений цен для dry-run диффа (price — текущая цена
    продажи SKU, спека §4) и проверки принадлежности sku/card магазину.
    """
    key = f"{SKU_PREFIX}{user_id}:{int(shop_id)}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    rows: list[dict] = []
    for product in products_all(user_id, token, shop_id):
        if not isinstance(product, dict):
            continue
        product_id = product.get("productId")
        for sku in product.get("skuList") or []:
            if not isinstance(sku, dict) or sku.get("skuId") is None:
                continue
            rows.append(
                {
                    "sku_id": int(sku["skuId"]),
                    "product_id": int(product_id) if product_id is not None else None,
                    "sku_title": sku.get("skuTitle"),
                    "product_title": sku.get("productTitle") or product.get("title"),
                    "price": sku.get("price"),
                    "barcode": sku.get("barcode"),
                }
            )
    _cache_set(key, rows, SKU_TTL_SEC)
    return rows


def stocks_all(user_id: int, token: str, *, size: int = PAGE_SIZE) -> list[dict]:
    """GET /v3/fbs/sku/stocks — постранично до конца, кэш 15 мин.

    GET /v2/fbs/sku/stocks — deprecated (спека §5) — НЕ вызывается.
    """
    key = f"{STOCKS_PREFIX}{user_id}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    collected: list[dict] = []
    for page in range(MAX_PAGES):
        data = _request(
            user_id,
            token,
            "GET",
            "/v3/fbs/sku/stocks",
            params={"page": page, "size": size},
        )
        if not isinstance(data, dict):
            break
        items = ((data.get("payload") or {}).get("skuAmountList")) or []
        collected.extend(
            {
                "sku_id": it.get("skuId"),
                "barcode": it.get("barcode"),
                "amount": it.get("amount"),
            }
            for it in items
            if isinstance(it, dict)
        )
        if len(items) < size:
            break
    _cache_set(key, collected, STOCKS_TTL_SEC)
    return collected


def set_prices(user_id: int, token: str, shop_id: int, body: dict) -> dict | None:
    """POST /v1/product/{shopId}/sendPriceData — тело SendPriceData (§6)."""
    return _request(
        user_id,
        token,
        "POST",
        f"/v1/product/{int(shop_id)}/sendPriceData",
        content=json.dumps(body, ensure_ascii=False),
        is_write=True,
    )


def set_stocks(user_id: int, token: str, body: dict) -> dict | None:
    """POST /v2/fbs/sku/stocks — тело SkuStockUpdateApiRequestDto (§7)."""
    return _request(
        user_id,
        token,
        "POST",
        "/v2/fbs/sku/stocks",
        content=json.dumps(body, ensure_ascii=False),
        is_write=True,
    )


def validate_and_fetch_shops(user_id: int, token: str) -> list[dict]:
    """Живая проверка ключа при сохранении: GET /v1/shops (без кэша).

    200 → список магазинов; 401 → «Authorization отсутствует/пуст —
    проверьте ключ»; 403 → «ключ не имеет доступа к магазинам» (ТЗ 14.2).
    Сетевые проблемы пробрасываются честно (не «ключ плохой»).
    """
    ensure_enabled()
    try:
        data = _request(user_id, token, "GET", "/v1/shops")
    except UzumTokenInvalid as e:
        raise UzumTokenInvalid(
            "Uzum не подтвердил ключ (401: заголовок Authorization отсутствует/пуст) — "
            "проверьте ключ в кабинете Uzum, раздел «Ключи API»."
        ) from e
    except UzumTokenForbidden as e:
        raise UzumTokenForbidden(
            "Ключ Uzum не имеет доступа к магазинам (403) — выпустите ключ "
            "с нужными правами в кабинете, раздел «Ключи API»."
        ) from e
    shops_list = data if isinstance(data, list) else []
    _cache_set(f"{SHOPS_PREFIX}{user_id}", shops_list, SHOPS_TTL_SEC)
    return shops_list


# ==================== Диагностика (14.2): ключ проверяет сам пользователь ====================


def diagnostics(user_id: int, token: str) -> dict:
    """Безопасная read-проверка ключа на проде: shops + stocks(1) + products(1).

    Никаких write (ТЗ 14.2) — пользователь убеждается в ключе до первого
    commit. Отчёт маскированный: магазины, ok-флаги, latency, request_ids
    и человекочитаемые подсказки по 401/403. Ключ в отчёт НЕ попадает.
    """
    ensure_enabled()
    rid_collector: list[str] = []
    report: dict = {
        "ok": False,
        "shops": [],
        "stocks_ok": None,
        "products_ok": None,
        "latency_ms": {},
        "request_ids": rid_collector,
        "hints": [],
    }

    def _timed(name: str, fn):
        started = time.monotonic()
        try:
            value = fn()
            report["latency_ms"][name] = int((time.monotonic() - started) * 1000)
            return value
        except AppException as e:
            report["latency_ms"][name] = int((time.monotonic() - started) * 1000)
            raise e

    try:
        shops_list = _timed(
            "shops",
            lambda: _request(
                user_id,
                token,
                "GET",
                "/v1/shops",
                collect_ids=rid_collector,
            ),
        )
        if not isinstance(shops_list, list):
            shops_list = []
        _cache_set(f"{SHOPS_PREFIX}{user_id}", shops_list, SHOPS_TTL_SEC)
        report["shops"] = [
            {"id": s.get("id"), "name": s.get("name")} for s in shops_list if isinstance(s, dict)
        ]
    except UzumTokenInvalid as e:
        report["hints"].append(str(e.message))
        return report
    except UzumTokenForbidden as e:
        report["hints"].append(str(e.message))
        return report
    except AppException as e:
        report["hints"].append(str(e.message))
        return report

    if not report["shops"]:
        report["hints"].append(
            "Ключ валиден, но у него нет ни одного магазина — проверьте, "
            "к какому магазину выдан ключ в кабинете Uzum."
        )
        return report

    shop_id = int(report["shops"][0]["id"])

    try:
        _timed(
            "stocks",
            lambda: _request(
                user_id,
                token,
                "GET",
                "/v3/fbs/sku/stocks",
                params={"page": 0, "size": 1},
                collect_ids=rid_collector,
            ),
        )
        report["stocks_ok"] = True
    except UzumTokenForbidden:
        report["stocks_ok"] = False
        report["hints"].append(
            "Остатки не читаются (403: нужны права SKU_READ) — ключ годится "
            "только для магазинов, без остатков."
        )
    except AppException as e:
        report["stocks_ok"] = False
        report["hints"].append(str(e.message))

    try:
        _timed(
            "products",
            lambda: _request(
                user_id,
                token,
                "GET",
                f"/v1/product/shop/{shop_id}",
                params={"page": 0, "size": 1},
                collect_ids=rid_collector,
            ),
        )
        report["products_ok"] = True
    except UzumTokenForbidden:
        report["products_ok"] = False
        report["hints"].append("Карточки не читаются (403) — у ключа нет прав на чтение товаров.")
    except AppException as e:
        report["products_ok"] = False
        report["hints"].append(str(e.message))

    report["ok"] = bool(report["shops"]) and report["stocks_ok"] is not False
    report["latency_ms"]["total"] = sum(report["latency_ms"].values())
    return report
