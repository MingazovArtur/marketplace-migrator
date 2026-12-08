"""Kaspi Shop API: BYO-token клиент (Коммит 12), по умолчанию ВЫКЛЮЧЕН.

Снапшот официального гида — docs/kaspi-api.md (§1–§4). Клиент честный:
методов цен/остатков в API НЕТ (§5) — прайс-лист остаётся файловой полосой
Коммита 11; здесь только справочники, создание карточек и штрихкоды.

Безопасность (инварианты, проверяются тестами):
  1. Флаг KASPI_API_ENABLED=False → НОЛЬ сетевых вызовов: каждый метод и
     роутер начинается гейтом ensure_enabled() (404 KASPI_API_DISABLED).
  2. SSRF: только https, только хост из KASPI_API_BASE_URL (whitelist,
     по умолчанию kaspi.kz), follow_redirects=False, таймаут 10 с, ответ
     ≤ KASPI_API_MAX_RESPONSE_BYTES (2 МБ). Фиксированный API-хост —
     разрешённое исключение инварианта core/ssrf.py (как connectors/
     yandex_seller.py): URL не вводит пользователь.
  3. Токен — ТОЛЬКО заголовком X-Auth-Token: не в URL, не в query, не в
     логах (логгируем метод+path+status, без заголовков), не в аудит.
  4. Бюджет вызовов: KASPI_API_CALLS_PER_DAY/сутки/пользователь (Redis,
     атомарный INCR+EXPIRE). Гайд §8 лимиты не публикует — консервативный
     дефолт до первой пробы живым токеном (docs/kaspi-api.md §9).
  5. Circuit breaker: 5xx → контур пользователя закрыт на 30 с (без
     новых запросов — Kaspi деградация не должна нас доламывать).
  6. 429 → KaspiAPIRateLimited с Retry-After; поллинг задачи делает
     backoff (tasks/kaspi_api_tasks.py), роутеры не ретраят.

Деградация: сеть/таймаут/5xx → 503 KASPI_API_UNAVAILABLE / KASPI_API_CB;
файловая полоса Коммита 11 остаётся рабочей всегда (фронт показывает toast
и предлагает прайс-лист).
"""

import json
import logging
from datetime import UTC, datetime
from urllib.parse import quote, urlparse

import httpx

from core.config import settings
from core.exceptions import AppException
from core.redis_client import redis_client

logger = logging.getLogger(__name__)

# ==================== Форматы (гайд §3.1–§3.2) ====================

# Импорт: тело — JSON-массив товаров, Content-Type text/plain (§3.2)
IMPORT_CONTENT_TYPE = "text/plain"
# Штрихкоды НКТ: JSON:API (§4)
NCT_CONTENT_TYPE = "application/vnd.api+json"
# maxItems из JSON-схемы импорта (§3.1)
MAX_IMPORT_ITEMS = 10_000
# Листевые категории — паттерн кода из JSON-схемы (§3.1)
CATEGORY_CODE_RE = r"^Master ?-[a-zA-Z_\s\d-]+$"

REQUEST_TIMEOUT_SEC = 10.0
CIRCUIT_BREAKER_SEC = 30
# Retr-After по умолчанию, если Kaspi не прислал заголовок (гайд §8 молчит)
RETRY_AFTER_DEFAULT_SEC = 60


# ==================== Ошибки контура ====================


def _api_error(code: str, status_code: int, message: str, headers: dict | None = None):
    return AppException(
        message=message, status_code=status_code, error_code=code, details={}, headers=headers
    )


class KaspiAPIDisabled(AppException):
    """Контур выключен конфигурацией (404): ни одного сетевого вызова."""

    def __init__(self):
        super().__init__(
            message=(
                "Kaspi Shop API выключен конфигурацией (KASPI_API_ENABLED=false). "
                "Используйте файловую полосу: прайс-лист и снапшот каталога."
            ),
            status_code=404,
            error_code="KASPI_API_DISABLED",
        )


class KaspiAPIUnavailable(AppException):
    """Сеть/таймаут/5xx — контур деградировал (503), файловая полоса жива."""

    def __init__(self, message: str, code: str = "KASPI_API_UNAVAILABLE"):
        super().__init__(message=message, status_code=503, error_code=code)


def ensure_enabled() -> None:
    """Гейт флага: выключен → 404 KASPI_API_DISABLED ДО любого сетевого вызова."""
    if not settings.KASPI_API_ENABLED:
        raise KaspiAPIDisabled()


# ==================== Whitelist origin (SSRF) ====================


def _allowed_origin() -> tuple[str, str]:
    """(base_url, host) с проверкой: только https и только kaspi.kz-домен.

    KASPI_API_BASE_URL — единственная точка настройки origin; произвольный
    хост (внутренние адреса, localhost) запрещён: контур не должен
    превращаться в SSRF-прокси через .env.
    """
    base = settings.KASPI_API_BASE_URL.strip() or "https://kaspi.kz"
    parsed = urlparse(base)
    if parsed.scheme != "https" or not parsed.hostname:
        raise _api_error(
            "KASPI_API_MISCONFIGURED",
            500,
            "KASPI_API_BASE_URL должен быть https-адресом (например, https://kaspi.kz)",
        )
    host = parsed.hostname.lower()
    if not (host == "kaspi.kz" or host.endswith(".kaspi.kz")):
        raise _api_error(
            "KASPI_API_MISCONFIGURED",
            500,
            "KASPI_API_BASE_URL: допускаются только домены kaspi.kz (whitelist против SSRF)",
        )
    return base.rstrip("/"), host


# ==================== Бюджет и circuit breaker (Redis) ====================

# Тот же приём, что core/rate_limit.py В-6/В-7: атомарный INCR+EXPIRE,
# TTL ставится только при первом инкременте
_INCR_WITH_TTL = """
local c = redis.call('INCR', KEYS[1])
if c == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return c
"""


def _budget_key(user_id: int) -> str:
    day = datetime.now(UTC).strftime("%Y%m%d")
    return f"kaspi:api:budget:{user_id}:{day}"


def _cb_key(user_id: int) -> str:
    return f"kaspi:api:cb:{user_id}"


def _check_budget(user_id: int) -> None:
    """Дневной бюджет вызовов. Превышен → 429 KASPI_API_BUDGET."""
    limit = max(0, int(settings.KASPI_API_CALLS_PER_DAY))
    if limit == 0:
        return
    try:
        used = int(redis_client.get(_budget_key(user_id)) or 0)
    except Exception as e:  # pragma: no cover — Redis недоступен
        raise KaspiAPIUnavailable(
            "Хранилище бюджета Kaspi API недоступно — попробуйте позже"
        ) from e
    if used >= limit:
        raise _api_error(
            "KASPI_API_BUDGET",
            429,
            f"Дневной бюджет вызовов Kaspi API исчерпан ({limit}/день). "
            "Файловая полоса (прайс-лист) работает без ограничений.",
        )


def _spend_budget(user_id: int) -> None:
    try:
        redis_client.eval(_INCR_WITH_TTL, 1, _budget_key(user_id), 2 * 3600)
    except Exception:  # pragma: no cover — бюджет не должен ронять запрос
        logger.warning("kaspi_api: не удалось списать бюджет user=%s", user_id)


def _circuit_open(user_id: int) -> bool:
    try:
        return bool(redis_client.exists(_cb_key(user_id)))
    except Exception:  # pragma: no cover
        return False  # Redis недоступен — не блокируем контур полностью


def _trip_circuit(user_id: int) -> None:
    try:
        redis_client.set(_cb_key(user_id), "1", ex=CIRCUIT_BREAKER_SEC)
    except Exception:  # pragma: no cover
        logger.warning("kaspi_api: не удалось открыть circuit breaker user=%s", user_id)


def circuit_breaker_open(user_id: int) -> bool:
    """Публичная проверка CB (для честного статуса в UI)."""
    return _circuit_open(user_id)


# ==================== Низкоуровневый запрос ====================


def _request(
    user_id: int,
    token: str,
    method: str,
    path: str,
    *,
    content: str | None = None,
    content_type: str = "application/json",
) -> dict | list:
    """Один запрос к Kaspi Shop API со всеми инвариантами контура.

    Вызывается ТОЛЬКО после ensure_enabled() и проверки токена вызывающим
    кодом (vault). Лог — метод+path+status: без заголовков (токен!), без тел.
    """
    # Defence in depth: гейт флага не только в роутерах, но и здесь —
    # выключенный контур не делает сетевых вызовов ни при каком вызывающем
    # (включая отложенные celery-задачи, поставленные до выключения флага)
    if not settings.KASPI_API_ENABLED:
        raise KaspiAPIDisabled()

    base, host = _allowed_origin()
    url = f"{base}{path}"
    # Страховка SSRF на случай склейки кривого path (scheme/host уже валидны)
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != host:
        raise _api_error("KASPI_API_MISCONFIGURED", 500, "Kaspi API: неожиданный origin запроса")

    if _circuit_open(user_id):
        raise KaspiAPIUnavailable(
            f"Kaspi API временно недоступен (сработала защита после ошибки сервера, "
            f"пауза {CIRCUIT_BREAKER_SEC} с)",
            code="KASPI_API_CB",
        )
    _check_budget(user_id)

    headers = {"X-Auth-Token": token, "Accept": "application/json"}
    if content is not None:
        headers["Content-Type"] = content_type

    try:
        # follow_redirects=False — редиректы не следуются (SSRF + гайд не
        # предусматривает); превышение cap ответа обрываем по stream.
        with httpx.Client(
            timeout=REQUEST_TIMEOUT_SEC,
            follow_redirects=False,
            verify=True,
        ) as client, client.stream(
            method, url, headers=headers, content=content
        ) as resp:
            status = resp.status_code
            if status == 429:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                _spend_budget(user_id)
                logger.warning(
                    "kaspi_api: 429 user=%s path=%s retry_after=%ss",
                    user_id,
                    path,
                    retry_after,
                )
                raise AppException(
                    message=(
                        "Kaspi API просит сбавить темп (429). Повтор через "
                        f"{retry_after} с — файловая полоса работает."
                    ),
                    status_code=429,
                    error_code="KASPI_API_RATE_LIMITED",
                    details={"retry_after": retry_after},
                    headers={"Retry-After": str(retry_after)},
                )
            if status in (401, 403):
                _spend_budget(user_id)
                raise _api_error(
                    "KASPI_TOKEN_INVALID",
                    400,
                    "Kaspi отклонил токен (401/403). Сформируйте новый в кабинете: "
                    "Настройки → Токен API — и обновите его здесь.",
                )
            if 300 <= status < 400:
                # follow_redirects=False: редиректы не следуются (SSRF).
                # Kaspi API редиректов не отдаёт — 3xx считаем ошибкой
                # контура, а не «тихим успехом» с HTML-заглушкой в теле.
                _spend_budget(user_id)
                logger.warning("kaspi_api: неожиданный редирект %d user=%s", status, user_id)
                raise KaspiAPIUnavailable(
                    "Kaspi API ответил редиректом — контур редиректы не следует, "
                    "запрос отклонён (защита SSRF)"
                )
            if status >= 500:
                _spend_budget(user_id)
                _trip_circuit(user_id)
                logger.warning("kaspi_api: %d user=%s path=%s", status, user_id, path)
                raise KaspiAPIUnavailable(
                    f"Kaspi API отвечает ошибкой {status} — контур приостановлен "
                    f"на {CIRCUIT_BREAKER_SEC} с, файловая полоса работает"
                )
            if status >= 400:
                _spend_budget(user_id)
                body = _read_capped(resp, settings.KASPI_API_MAX_RESPONSE_BYTES)
                detail = _error_detail(body)
                logger.info("kaspi_api: %d user=%s path=%s", status, user_id, path)
                raise _api_error(
                    "KASPI_API_ERROR",
                    502,
                    f"Kaspi API отклонил запрос ({status})"
                    + (f": {detail}" if detail else ""),
                )

            body = _read_capped(resp, settings.KASPI_API_MAX_RESPONSE_BYTES)
            _spend_budget(user_id)
            logger.info("kaspi_api: %d user=%s path=%s", status, user_id, path)
            return body
    except httpx.TimeoutException as e:
        raise KaspiAPIUnavailable(
            f"Kaspi API не ответил за {REQUEST_TIMEOUT_SEC:.0f} с — попробуйте позже"
        ) from e
    except httpx.HTTPError as e:
        raise KaspiAPIUnavailable(
            "Kaspi API недоступен (сетевая ошибка) — файловая полоса работает"
        ) from e


def _parse_retry_after(raw: str | None) -> int:
    if not raw:
        return RETRY_AFTER_DEFAULT_SEC
    try:
        return max(1, int(float(raw)))
    except (TypeError, ValueError):
        return RETRY_AFTER_DEFAULT_SEC


def _read_capped(resp, cap: int):
    """Прочитать тело с потолком размера (2 МБ): больше — обрыв, не OOM."""
    chunks = []
    total = 0
    for chunk in resp.iter_bytes():
        total += len(chunk)
        if total > cap:
            raise KaspiAPIUnavailable(
                f"Ответ Kaspi API больше {cap // (1024 * 1024)} МБ — обрезан"
            )
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        # Тело не JSON (например, HTML-заглушка) — отдаём как текст-причину
        return {"_raw": raw[:512].decode("utf-8", "replace")}


def _error_detail(body) -> str:
    """Человекочитаемая причина из тела ошибки (если Kaspi её прислал)."""
    if isinstance(body, dict):
        for key in ("message", "description", "error", "_raw"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:300]
    if isinstance(body, str):
        return body[:300]
    return ""


# ==================== Методы API (гайд §2–§4) ====================


def categories(user_id: int, token: str) -> list[dict]:
    """§2.1: плоский список {code, title} — все листевые категории."""
    return _request(user_id, token, "GET", "/shop/api/products/classification/categories")


def attributes(user_id: int, token: str, category: str) -> list[dict]:
    """§2.2: характеристики категории ({code,type,multiValued,mandatory})."""
    return _request(
        user_id,
        token,
        "GET",
        f"/shop/api/products/classification/attributes?c={quote(category, safe='')}",
    )


def attribute_values(user_id: int, token: str, category: str, attribute: str) -> list[dict]:
    """§2.3: возможные значения enum-характеристики ({code,name})."""
    return _request(
        user_id,
        token,
        "GET",
        "/shop/api/products/classification/attribute/values"
        f"?c={quote(category, safe='')}&a={quote(attribute, safe='')}",
    )


def create_import(user_id: int, token: str, items: list[dict]) -> dict:
    """§3.2: импорт товаров. Content-Type text/plain, тело — JSON-массив.

    items ≤ MAX_IMPORT_ITEMS (JSON-схема §3.1); weight — строкой
    (схема кодирует double строкой). Ответ — код загрузки: {code,status}.
    """
    if not items:
        raise _api_error("KASPI_API_ERROR", 400, "Импорт: пустой список товаров")
    if len(items) > MAX_IMPORT_ITEMS:
        raise _api_error(
            "KASPI_API_ERROR",
            400,
            f"Импорт: максимум {MAX_IMPORT_ITEMS} товаров за одну загрузку (гайд §3.1)",
        )
    body = json.dumps(items, ensure_ascii=False)
    return _request(
        user_id,
        token,
        "POST",
        "/shop/api/products/import",
        content=body,
        content_type=IMPORT_CONTENT_TYPE,
    )


def import_status(user_id: int, token: str, import_code: str) -> dict:
    """§3.4: статус обработки загрузки {code,status,description}."""
    return _request(
        user_id, token, "GET", f"/shop/api/products/import?i={quote(import_code, safe='')}"
    )


def import_result(user_id: int, token: str, import_code: str) -> dict:
    """§3.3: детальный результат по SKU {errors,warnings,skipped,total,result}."""
    return _request(
        user_id,
        token,
        "GET",
        f"/shop/api/products/import/result?i={quote(import_code, safe='')}",
    )


def attach_barcodes(user_id: int, token: str, pairs: list[dict]) -> dict:
    """§4: привязка штрихкодов НКТ ({merchantUid, items:[{...,status}]}).

    Статусы per-item — lane.NKT_STATUS_MAP (services/kaspi_file_lane.py).
    """
    if not pairs:
        raise _api_error("KASPI_API_ERROR", 400, "НКТ: пустой список пар masterSku/barcode")
    return _request(
        user_id,
        token,
        "POST",
        "/shop/api/v2/nct",
        content=json.dumps({"items": pairs}, ensure_ascii=False),
        content_type=NCT_CONTENT_TYPE,
    )


def validate_token(user_id: int, token: str) -> bool:
    """Живая проверка токена (1 дешёвый вызов GET categories).

    Возвращает True/False; сетевые проблемы НЕ считаются «токен плохой» —
    поднимают KaspiAPIUnavailable наверх (честная ошибка, а не ложный
    инвалид токена).
    """
    data = categories(user_id, token)
    return isinstance(data, list)


# ==================== Джобы импорта (состояние в Redis) ====================

JOB_TTL_SEC = 72 * 3600  # модерация — до 3 рабочих дней (гайд §6)
JOB_PREFIX = "kaspi:api:job:"


def save_job_state(state: dict) -> None:
    redis_client.set(
        JOB_PREFIX + state["job_id"], json.dumps(state, ensure_ascii=False), ex=JOB_TTL_SEC
    )


def load_job_state(job_id: str) -> dict | None:
    raw = redis_client.get(JOB_PREFIX + job_id)
    return json.loads(raw) if raw else None


def assert_job_owner(state: dict, user_id: int) -> None:
    """IDOR: чужая джоба неотличима от несуществующей — 404."""
    if state.get("user_id") != user_id:
        raise AppException("Задача не найдена", status_code=404, error_code="NOT_FOUND")


def public_job_state(state: dict) -> dict:
    """Ответ без служебных полей (и без токена — его тут и нет)."""
    return {
        "job_id": state["job_id"],
        "status": state.get("status"),
        "import_code": state.get("import_code"),
        "total": state.get("total"),
        "done": state.get("done"),
        "result": state.get("result"),
        "error": state.get("error"),
        "created_at": state.get("created_at"),
        "updated_at": state.get("updated_at"),
    }


# ==================== Polling: расписание backoff ====================

# Раскладка поллинга модерации внутри одной задачи (сек): первые минуты —
# плотно, дальше реже; после окна — почасовой recheck до 3 рабочих дней.
POLL_SCHEDULE_SEC = (5, 15, 30, 60, 120, 300, 600)
RECHECK_INTERVAL_SEC = 3600  # час между recheck-задачами
RECHECK_MAX_HOURS = 72  # 3 рабочих дня (гайд §6)


def backoff_delay(attempt: int) -> float:
    """Задержка перед следующим poll-циклом (сек) по номеру попытки."""
    if attempt < len(POLL_SCHEDULE_SEC):
        return POLL_SCHEDULE_SEC[attempt]
    return POLL_SCHEDULE_SEC[-1]
