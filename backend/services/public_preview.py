"""Публичный превью-контур: анонимная «песочница» до регистрации (Коммит 2).

Полный пользовательский путь: загрузил файл маркетплейса → увидел превью
миграции (категории, валидация, заполненность, правила цен) → зарегистрировался
→ «забрал» товары в аккаунт (claim). Ничего не пишется в БД до claim.

Переиспользуются ТОЛЬКО существующие движки (ТЗ Коммита 2, «сигнатуры из
репо, не выдумывать свои»):
  - parsers.parse_file / parsers.preview_file — парсинг (7 площадок);
  - services.export_validator.validate_products / has_errors /
    FORBIDDEN_PHOTO_HOSTS — валидация карточек;
  - services.analytics.compute_fill / FILL_FIELDS — заполненность;
  - services.category_mapper.CategoryMapper.auto_map_by_text (+ точный
    поиск по спекам auto_map_to_spec) — категории;
  - core.platforms.PRICE_RULES — правила цен целевой площадки;
  - routers.import_router._support._persist_imported_products — запись
    товаров при claim (тот же путь, что у файлового импорта);
  - core.rate_limit.get_client_ip — IP клиента за nginx.

Хранилище сессий — Redis (общий клиент core/redis_client.py), ключ
pubprev:{token}, TTL = PUBLIC_TTL_HOURS. Redis недоступен → 503
PUBLIC_STORE_UNAVAILABLE (fail-closed: анонимный контур без сессий не
работает, авторизованный контур не затрагивается — лимиты/баны там
fail-open и остались как были).
"""

import json
import logging
import re
import secrets
import time
from typing import Any

import redis

from core.config import settings
from core.exceptions import AppException
from core.platforms import PLATFORM_CONFIG, PRICE_RULES, Platform
from core.redis_client import redis_client
from core.time import utcnow
from parsers import parse_file
from parsers.factory._smart import SmartMarketplaceParser, _norm_col
from parsers.tables import read_csv_table, read_excel_table
from services.analytics import compute_fill
from services.category_mapper import CategoryMapper
from services.export_validator import FORBIDDEN_PHOTO_HOSTS, validate_products

logger = logging.getLogger(__name__)

# Порядок детекции источника: «специфичные» парсеры площадок идут раньше
# универсального SmartMarketplaceParser (Мегамаркет/Холодильник/AliExpress
# понимают почти любую таблицу — на равном счёте выигрывает специфичный)
_SPECIFIC_PARSERS = ("ozon", "wildberries", "yandex", "magnit")
_SMART_PARSERS = ("megamarket", "holodilnik", "aliexpress", "uzum")

# Маркеры шапки, характерные для площадки: псевдонимы колонок у парсеров
# пересекаются (find_column ищет и частичные совпадения), и файл Яндекса с
# колонками «Название/Стоимость/Артикул» одинаково парсится WB-парсером.
# Уникальная колонка официального шаблона — весомее совпадения псевдонимов:
# файл с «Баркод» почти наверняка WB, с «Ваш SKU» — Яндекс.
_HEADER_MARKERS: dict[str, tuple[str, ...]] = {
    "ozon": ("ozon product id", "предельная цена без акций"),
    "wildberries": ("баркод",),
    "yandex": ("ваш sku", "артикул товара (sku)", "артикул маркета", "url картинки"),
    "magnit": ("артикул продавца",),
    "megamarket": ("код товара продавца",),
    "aliexpress": ("seller sku id",),
    "holodilnik": ("штрихкод (ean-13)",),
    # Коммит 10: «Группировка SKU» + «ИКПУ» — уникальные колонки шаблона Uzum
    "uzum": ("группировка sku", "икпу"),
}
_MARKER_BONUS = 5

# Короткий код площадки для кодов правил цен (ТЗ: PRICE_WB_X115)
_PLATFORM_CODE = {"wildberries": "WB"}

# Семантические поля unknown-шаблона, которые фронт предложит замапить
COLUMN_MAP_KEYS = (
    "name",
    "price",
    "sku",
    "description",
    "brand",
    "barcode",
    "category",
    "stock",
    "photos",
)

# Сколько строк показываем в превью «до/после» (ТЗ: ровно 3)
PREVIEW_ROWS_COUNT = 3

# Фолбэк обязательных полей цели, если спеки площадки не посеяны в БД
_FALLBACK_REQUIRED_FIELDS = ["Название товара", "Артикул", "Цена"]

_mapper = CategoryMapper()

# Атомарный INCR+EXPIRE (тот же приём, что core/rate_limit.py, В-6/В-7):
# процесс, умерший между INCR и EXPIRE, не оставляет счётчик без TTL
_INCR_WITH_TTL = """
local c = redis.call('INCR', KEYS[1])
if c == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return c
"""


def _atomic_incr_with_ttl(key: str, ttl_seconds: int) -> int:
    """INCR + EXPIRE атомарно. Регистрация скрипта — чистая операция без
    сети, поэтому делаем её на ВЫЗОВЕ (а не на импорте модуля): тесты
    подменяют redis_client целиком, и скрипт должен привязаться к подмене."""
    script = redis_client.register_script(_INCR_WITH_TTL)
    return int(script([key], [ttl_seconds]))


# ==================== Ошибки контура (ТЗ п.6) ====================


def _public_error(
    code: str,
    status_code: int,
    message: str,
    details: dict | None = None,
    headers: dict | None = None,
) -> AppException:
    """Конструктор ошибок публичного контура — конверт {error:{code,message,details}}."""
    return AppException(
        message=message, status_code=status_code, error_code=code, details=details, headers=headers
    )


def ensure_enabled() -> None:
    """PUBLIC_DEMO_ENABLED=false → весь контур 404 PUBLIC_DISABLED."""
    if not settings.PUBLIC_DEMO_ENABLED:
        raise _public_error(
            "PUBLIC_DISABLED", 404, "Публичный превью-контур отключён конфигурацией"
        )


def packs_teaser() -> list[dict]:
    """Публичный доступ к тизеру пакетов (для GET /api/public/config)."""
    return _packs_teaser()


# ==================== Rate limit загрузок (5/day + 1/10sec на IP) ====================


def check_upload_rate_limit(ip: str) -> None:
    """Лимиты анонимных загрузок: PUBLIC_UPLOAD_PER_DAY в сутки + антибурст.

    Считаем КАЖДУЮ попытку (валидную и нет) — аноним не должен бесплатно
    брутфорсить парсер мусорными файлами. Свой счётчик вместо slowapi:
    нужны точные коды RATE_LIMITED + Retry-After и предсказуемые тесты.
    """
    day_key = f"pubprev:rl:day:{ip}"
    day_count = _redis_call(_atomic_incr_with_ttl, day_key, 86400)
    if int(day_count) > settings.PUBLIC_UPLOAD_PER_DAY:
        retry = _ttl_of(day_key, fallback=3600)
        raise _public_error(
            "RATE_LIMITED",
            429,
            f"Лимит загрузок: не более {settings.PUBLIC_UPLOAD_PER_DAY} в сутки с одного IP",
            headers={"Retry-After": str(retry)},
        )

    burst_key = f"pubprev:rl:burst:{ip}"
    burst_count = _redis_call(_atomic_incr_with_ttl, burst_key, 10)
    if int(burst_count) > 1:
        raise _public_error(
            "RATE_LIMITED",
            429,
            "Слишком часто: не чаще одной загрузки в 10 секунд",
            headers={"Retry-After": "10"},
        )


def _ttl_of(key: str, *, fallback: int) -> int:
    try:
        ttl = int(redis_client.ttl(key))
        return ttl if ttl > 0 else fallback
    except redis.RedisError:
        return fallback


# ==================== Rate limit claim (ТЗ: 10/min на ПОЛЬЗОВАТЕЛЯ, ревью M2) ====================

# Ревью Коммита 2 (M2): «10/мин» на claim должно считаться ПО ПОЛЬЗОВАТЕЛЮ,
# а не по IP — офис за одним NAT не должен съедать квоту соседа. Точный
# ТЗ-лимит считаем своим счётчиком (как у загрузок): нужны код RATE_LIMITED
# в конверте, заголовок Retry-After и предсказуемые e2e-тесты (slowapi
# в e2e отключён флагом Limiter.enabled). slowapi-декоратор на роуте
# остаётся внешним грубым рубежом (60/min) против молотилки.
CLAIM_RATE_PER_MINUTE = 10


def check_claim_rate_limit(user_id: int) -> None:
    """Лимит claim на пользователя: CLAIM_RATE_PER_MINUTE в минуту.

    Считается КАЖДАЯ попытка (успешная, идемпотентная, упавшая) —
    повторные клики по кнопке не должны обходить лимит.
    """
    key = f"pubprev:rl:claim:{user_id}"
    count = _redis_call(_atomic_incr_with_ttl, key, 60)
    if int(count) > CLAIM_RATE_PER_MINUTE:
        retry = _ttl_of(key, fallback=60)
        raise _public_error(
            "RATE_LIMITED",
            429,
            f"Лимит переноса: не более {CLAIM_RATE_PER_MINUTE} в минуту с одного аккаунта",
            headers={"Retry-After": str(retry)},
        )


# ==================== Хранилище сессий (Redis) ====================


def _redis_call(fn, *args, **kwargs):
    """Обёртка: недоступность Redis на публичном контуре — 503, не 500."""
    try:
        return fn(*args, **kwargs)
    except redis.RedisError as e:
        logger.warning("public_preview: Redis недоступен: %s", e)
        raise _public_error(
            "PUBLIC_STORE_UNAVAILABLE",
            503,
            "Хранилище сессий превью временно недоступно — попробуйте позже",
        ) from e


def _session_key(token: str) -> str:
    return f"pubprev:{token}"


def _ttl_seconds() -> int:
    return settings.PUBLIC_TTL_HOURS * 3600


def store_session(token: str, data: dict) -> None:
    # R43: setex deprecated в redis-py — используем set(ex=...)
    _redis_call(
        redis_client.set,
        _session_key(token),
        json.dumps(data, ensure_ascii=False),
        ex=_ttl_seconds(),
    )


def load_session(token: str) -> dict | None:
    raw = _redis_call(redis_client.get, _session_key(token))
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def update_session(token: str, data: dict) -> None:
    """Перезапись сессии (target/columns/claim). TTL обновляется целиком —
    окно жизни сессии продлевается активностью, это соответствует ТЗ (24 ч).

    Для claim-флага/результата это НЕ подходит (ревью M1): помечать claimed
    нужно атомарно (CAS) и БЕЗ продления TTL — см. блок «Атомарный claim»
    ниже.
    """
    store_session(token, data)


# ==================== Атомарный claim (ревью M1: Lua compare-and-set) ====================

# Ревью Коммита 2 (M1): «get → проверка claimed → set» в роуте не атомарно —
# два параллельных claim оба видят claimed=False, оба пишут товары (дубль
# событий воронки и двойной счёт в метриках; данные спасает upsert).
# Теперь право на claim захватывается одним Lua-скриптом:
#   - claimed уже стоит → вернём текущий payload (флаг 0);
#   - нет → пометим claimed + claim_user_id и запишем с KEEPTTL
#     (TTL сессии НЕ продлевается — claim не должен продлевать жизнь
#     сессии), вернём помеченный payload (флаг 1).
# Пока победитель переносит товары, проигравший ПОЛЛит payload и ждёт
# появления claim_result (wait_claim_result) — ответ байт-в-байт тот же.
_CLAIM_CAS = """
local payload = redis.call('GET', KEYS[1])
if not payload then
    return {0, ''}
end
local data = cjson.decode(payload)
if data['claimed'] then
    return {0, payload}
end
data['claimed'] = true
data['claim_user_id'] = tonumber(ARGV[1])
local encoded = cjson.encode(data)
redis.call('SET', KEYS[1], encoded, 'KEEPTTL')
return {1, encoded}
"""

# Сколько проигравший ждёт claim_result параллельного победителя.
# Персист ≤50 товаров — секунды; 10 с хватает с запасом, дальше честный 409.
_CLAIM_WAIT_TIMEOUT = 10.0
_CLAIM_POLL_INTERVAL = 0.05


def claim_cas(token: str, user_id: int) -> tuple[bool, dict]:
    """Атомарный захват права на claim (compare-and-set по pubprev:{token}).

    Возвращает (won, session):
      won=True  — право получено, сессия в ответе УЖЕ помечена claimed
                  (claim_user_id записан, TTL не тронут — KEEPTTL);
      won=False — claim уже сделан (повтор или параллельный запрос),
                  session — текущий payload (возможно, с claim_result).
    Сессия истекла/нет ключа → SESSION_EXPIRED 410.
    Redis недоступен → PUBLIC_STORE_UNAVAILABLE 503 (_redis_call).
    """

    def _run() -> tuple[bool, dict | None]:
        script = redis_client.register_script(_CLAIM_CAS)
        won, raw = script([_session_key(token)], [user_id])
        return int(won) == 1, (json.loads(raw) if raw else None)

    won, session = _redis_call(_run)
    if session is None:
        raise _public_error(
            "SESSION_EXPIRED",
            410,
            "Сессия превью истекла или не существует — загрузите файл заново",
        )
    return bool(won), session


def _store_session_keep_ttl(token: str, data: dict) -> None:
    """Запись сессии с сохранением текущего TTL (SET … KEEPTTL).

    В отличие от update_session, окно жизни сессии не продлевается:
    claim-пометки не должны продлевать сессию (ревью M1).
    """
    _redis_call(
        redis_client.set,
        _session_key(token),
        json.dumps(data, ensure_ascii=False),
        keepttl=True,
    )


def save_claim_result(token: str, result: dict) -> None:
    """Дозаписать claim_result победителя в payload (KEEPTTL).

    Повторные и параллельные вызовы возвращают именно это значение —
    ответ байт-в-байт тот же (ревью 3.1). Если сессия истекла, пока
    шёл персист, — молча выходим: результат уже некому возвращать.
    """
    session = load_session(token)
    if session is None:
        return
    session["claim_result"] = result
    _store_session_keep_ttl(token, session)


def release_claim(token: str) -> None:
    """Снять флаг claimed после неудачного персиста — claim можно повторить.

    Вызывается из except-ветки роута: без отката сессия осталась бы
    «занятой» навсегда (claimed без claim_result — каждый повтор ждал бы
    таймаута и получал 409 до самого истечения TTL).
    """
    session = load_session(token)
    if session is None or not session.get("claimed"):
        return
    session.pop("claimed", None)
    session.pop("claim_user_id", None)
    _store_session_keep_ttl(token, session)


def wait_claim_result(token: str) -> dict:
    """Дождаться claim_result от параллельного победителя (BLOCKING — в thread).

    Сценарий: два claim одновременно; проигравший по CAS ждёт, пока
    победитель допишет claim_result в payload. Возвращает сохранённый
    результат (тот же ответ, что и у победителя).
    Ошибки:
      - SESSION_EXPIRED 410 — сессия истекла, пока ждали;
      - CLAIM_FAILED 409 — победитель откатил свой claim (ошибка персиста)
        или не уложился в _CLAIM_WAIT_TIMEOUT — повтор позже.
    """
    deadline = time.monotonic() + _CLAIM_WAIT_TIMEOUT
    while True:
        session = load_session(token)
        if session is None:
            raise _public_error(
                "SESSION_EXPIRED",
                410,
                "Сессия превью истекла или не существует — загрузите файл заново",
            )
        result = session.get("claim_result")
        if result is not None:
            return result
        if not session.get("claimed"):
            # Победитель откатил claim (release_claim) — ждать нечего
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(_CLAIM_POLL_INTERVAL)
    raise _public_error(
        "CLAIM_FAILED",
        409,
        "Перенос выполняется другим запросом или не удался — попробуйте ещё раз",
    )


def load_session_or_410(token: str) -> dict:
    session = load_session(token)
    if session is None:
        raise _public_error(
            "SESSION_EXPIRED",
            410,
            "Сессия превью истекла или не существует — загрузите файл заново",
        )
    return session


# ==================== Валидация файла (ТЗ п.5, шаги 1–2) ====================


def check_file_size(size: int | None) -> None:
    """Размер известен до чтения тела (Starlette спулит multipart на диск) —
    перегруз отклоняем, не загружая файл в память (как R29 С-1 у импорта)."""
    if size is not None and size > settings.PUBLIC_MAX_FILE_SIZE_MB * 1024 * 1024:
        raise _public_error(
            "FILE_TOO_LARGE",
            413,
            f"Файл больше {settings.PUBLIC_MAX_FILE_SIZE_MB} МБ — публичный превью "
            "принимает файлы до этого размера",
        )


def validate_upload(filename: str | None, contents: bytes) -> str:
    """Расширение + magic-bytes + размер. Возвращает file_type (xlsx|csv).

    - .exe и прочие расширения → UNSUPPORTED_FORMAT 400;
    - текст с расширением .xlsx → UNSUPPORTED_FORMAT 400 (magic-bytes);
    - ZIP, выдающий себя за .csv → UNSUPPORTED_FORMAT 400;
    - больше PUBLIC_MAX_FILE_SIZE_MB → FILE_TOO_LARGE 413.
    """
    max_bytes = settings.PUBLIC_MAX_FILE_SIZE_MB * 1024 * 1024
    if len(contents) > max_bytes:
        raise _public_error(
            "FILE_TOO_LARGE",
            413,
            f"Файл больше {settings.PUBLIC_MAX_FILE_SIZE_MB} МБ — публичный превью принимает файлы до этого размера",
        )

    name = (filename or "").lower()
    if name.endswith(".xlsm"):
        # XLSM (шаблон Uzum с VBA-макросами) — тот же ZIP/OOXML, подпись PK
        if not contents.startswith(b"PK\x03\x04"):
            raise _public_error(
                "UNSUPPORTED_FORMAT",
                400,
                "Файл не является XLSM-таблицей (подпись ZIP не найдена)",
            )
        return "xlsx"
    if name.endswith(".xlsx"):
        # XLSX — это ZIP-архив: сигнатура PK\x03\x04. Текст/EXE с расширением
        # .xlsx здесь отсеивается до openpyxl (его ошибки невнятны)
        if not contents.startswith(b"PK\x03\x04"):
            raise _public_error(
                "UNSUPPORTED_FORMAT",
                400,
                "Файл не является XLSX-таблицей (подпись ZIP не найдена)",
            )
        return "xlsx"
    if name.endswith(".csv"):
        # CSV — текст в utf-8 или windows-1251 (то же, что умеет read_csv_table)
        try:
            contents.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                contents.decode("windows-1251")
            except UnicodeDecodeError as e:
                raise _public_error(
                    "UNSUPPORTED_FORMAT", 400, "CSV-файл не является текстом в utf-8/cp1251"
                ) from e
        return "csv"
    raise _public_error("UNSUPPORTED_FORMAT", 400, "Поддерживаются только файлы .xlsx и .csv")


# ==================== Чтение таблицы и лимит строк ====================


def read_table_capped(contents: bytes, file_type: str):
    """Одно чтение таблицы с потолком строк (header + PUBLIC_MAX_ROWS данных).

    Счётчик — по исходным записям файла: 51-я строка данных → TOO_MANY_ROWS.
    Возвращает (columns, rows) для unknown-шаблона.
    """
    limit = settings.PUBLIC_MAX_ROWS + 1  # + строка заголовков
    try:
        if file_type == "csv":
            table = read_csv_table(contents, max_rows=limit)
        else:
            table = read_excel_table(contents, max_rows=limit)
    except ValueError as e:
        if "превышен лимит" in str(e):
            raise _public_error(
                "TOO_MANY_ROWS",
                400,
                f"В файле больше {settings.PUBLIC_MAX_ROWS} строк — публичный превью принимает до "
                f"{settings.PUBLIC_MAX_ROWS} строк. Зарегистрируйтесь и импортируйте файл целиком",
            ) from e
        raise _public_error("PARSE_FAILED", 400, f"Не удалось прочитать файл: {e}") from e
    except Exception as e:  # битый xlsx и т.п.
        raise _public_error("PARSE_FAILED", 400, f"Не удалось прочитать файл: {e}") from e
    rows = []
    for _idx, row in table.iterrows():
        rows.append([("" if v is None else str(v))[:300] for v in row.values])
    return list(table.columns), rows


# ==================== Детекция источника и парсинг ====================


def detect_and_parse(contents: bytes, file_type: str, headers: list[str] | None = None):
    """Определяет площадку-источник и парсит файл её парсером.

    Скоринг: 2 очка за товар с названием и ценой > 0, 1 за любой распарсенный,
    +_MARKER_BONUS за характерную колонку шаблона площадки в шапке (см.
    _HEADER_MARKERS). Равный счёт выигрывает специфичный парсер (порядок
    обхода). Возвращает (platform, ParseResult) или (None, None) — unknown.
    """
    headers_text = " ".join(str(h) for h in (headers or [])).lower()
    best: tuple[int, str, Any] | None = None
    for platform in (*_SPECIFIC_PARSERS, *_SMART_PARSERS):
        try:
            result = parse_file(contents, platform, file_type)
        except Exception:  # чужой шаблон: нет нужных колонок и т.п.
            continue
        products = result.products or []
        strong = sum(
            1 for p in products if (p.get("name") or "").strip() and float(p.get("price") or 0) > 0
        )
        score = strong * 2 + len(products)
        if any(marker in headers_text for marker in _HEADER_MARKERS.get(platform, ())):
            score += _MARKER_BONUS
        if score > 0 and (best is None or score > best[0]):
            best = (score, platform, result)
    if best is None:
        return None, None
    return best[1], best[2]


# ==================== Категории (mapping) ====================

# Лестница уверенности (confidence < 0.5 → needs_review, в automapped_pct не входит):
#   0.3 — категории нет вовсе (пустая/«Не указана») → needs_review;
#   0.6 — совпадение по ключевым словам CategoryMapper.auto_map_by_text;
#   0.9 — имя категории найдено в спеках целевой площадки (auto_map_to_spec).
_CONF_NO_CATEGORY = 0.3
_CONF_KEYWORDS = 0.6
_CONF_SPEC = 0.9
_CONFIDENCE_REVIEW_THRESHOLD = 0.5


def _map_categories(products: list[dict], target: str) -> list[dict]:
    """Категория каждого товара → категория целевой площадки (ТЗ п.5, mapping)."""
    spec_cache: dict[str, str | None] = {}
    mapping = []
    for i, p in enumerate(products, start=1):
        source = (p.get("category") or "").strip()
        if not source or source == "Не указана":
            mapping.append(
                {
                    "row": i,
                    "source_category": source or "—",
                    "target_category_id": None,
                    "target_category_name": None,
                    "confidence": _CONF_NO_CATEGORY,
                    "method": "needs_review",
                }
            )
            continue

        spec_name = spec_cache.get(source)
        if source not in spec_cache:
            try:
                spec_name = _mapper.auto_map_to_spec(source, target)
            except Exception:
                spec_name = None
            spec_cache[source] = spec_name

        if spec_name:
            mapping.append(
                {
                    "row": i,
                    "source_category": source[:120],
                    "target_category_id": None,
                    "target_category_name": spec_name,
                    "confidence": _CONF_SPEC,
                    "method": "auto",
                }
            )
        else:
            res = _mapper.auto_map_by_text(source, target) or {}
            mapping.append(
                {
                    "row": i,
                    "source_category": source[:120],
                    "target_category_id": str(res.get("id")) if res.get("id") is not None else None,
                    "target_category_name": res.get("name"),
                    "confidence": _CONF_KEYWORDS,
                    "method": "auto",
                }
            )
    return mapping


# ==================== Агрегация issues (ТЗ п.5, issues) ====================

# (field, подстрока сообщения) → (код, подсказка). Порядок важен (первое совпадение).
_ISSUE_CODES: tuple[tuple[str, str, str, str], ...] = (
    ("price", "Цена не задана", "PRICE_ZERO", "Задайте цену больше нуля"),
    ("name", "Пустое название", "NAME_EMPTY", "Заполните название товара"),
    ("name", "симв.", "NAME_TOO_LONG", "Сократите название до лимита площадки"),
    (
        "photos",
        "Не указан URL основного фото",
        "PHOTOS_MISSING",
        "Добавьте прямую HTTPS-ссылку на фото",
    ),
    ("photos", "Нет ни одного фото", "PHOTOS_MISSING", "Добавьте прямую HTTPS-ссылку на фото"),
    ("photos", "лимит", "PHOTOS_LIMIT", "Уберите лишние фото сверх лимита площадки"),
    (
        "photos",
        "закрытые облачные хранилища",
        "PHOTO_HOST_FORBIDDEN",
        "Замените ссылки на прямые HTTPS-ссылки на .jpg/.png",
    ),
    ("description", "Пустое описание", "DESCRIPTION_EMPTY", "Добавьте описание товара"),
    ("category", "Категория не указана", "CATEGORY_MISSING", "Укажите категорию товара"),
    ("sku", "запрещены символы", "SKU_INVALID_CHARS", "Уберите символы # и % из артикула"),
    ("sku", "длиннее 50", "SKU_TOO_LONG", "Сократите артикул до 50 символов"),
    (
        "barcode",
        "начинается с «2»",
        "BARCODE_INTERNAL",
        "Запросите GTIN-штрихкод в личном кабинете площадки",
    ),
    ("weight", "Вес не указан", "WEIGHT_MISSING", "Укажите вес и габариты товара"),
    # Коммит 10 (Uzum): специфичные поля официального шаблона Uzum
    (
        "okpd_code",
        "ИКПУ",
        "IKPU_MISSING",
        "Найдите код ИКПУ товара в каталоге tasnif.soliq.uz и добавьте в карточку",
    ),
    (
        "country",
        "Страна производства не указана",
        "COUNTRY_MISSING",
        "Добавьте страну производства (обычно указана на упаковке)",
    ),
    (
        "package",
        "Габариты упаковки не указаны",
        "DIMS_MISSING",
        "Укажите высоту/ширину/длину упаковки в миллиметрах",
    ),
    (
        "name",
        "узбекского текста",
        "UZ_TEXT_MISSING",
        "Переведите название и описание на узбекский — или в выгрузку пойдёт русский текст",
    ),
    (
        "category",
        "фильтры категории Uzum",
        "UZUM_FILTERS_MANUAL",
        "Фильтры категории заполните в кабинете Uzum после загрузки файла",
    ),
    # Коммит 10.1: пост-загрузочный чеклист — НДС в файл не входит
    (
        "vat",
        "Ставку НДС",
        "UZUM_VAT_MANUAL",
        "Ставку НДС выберите в кабинете Uzum после загрузки файла",
    ),
)


def _code_for(field: str, message: str) -> tuple[str, str]:
    for f, fragment, code, hint in _ISSUE_CODES:
        if field == f and fragment in message:
            return code, hint
    return f"{(field or 'item').upper()}_ISSUE", "Проверьте поле по требованиям площадки"


def aggregate_issues(products: list[dict], platform: str) -> list[dict]:
    """Issues → агрегаты по кодам: [{code,severity,field,count,example,fix_hint}].

    Плюс контурная проверка запрещённых фото-хостингов (FORBIDDEN_PHOTO_HOSTS)
    для ЛЮБОЙ площадки: в анониме фото не скачиваем, но честно предупреждаем,
    что облачные ссылки не примет ни один экспорт.
    """
    validation = validate_products(products, platform)
    buckets: dict[str, dict] = {}
    order: list[str] = []

    for block in validation["issues"]:
        for issue in block["issues"]:
            # Коммит 17: preexport-проверки несут свой код (BARCODE_CHECKSUM,
            # TNVED_MISSING_REGULATED, CERT_MISSING...) — не маппим по полю
            code, hint = (
                (issue["code"], issue.get("fix_hint") or "Проверьте по требованиям площадки")
                if issue.get("code")
                else _code_for(issue["field"], issue["message"])
            )
            entry = buckets.get(code)
            if entry is None:
                entry = {
                    "code": code,
                    "severity": issue["level"],
                    "field": issue["field"],
                    "count": 0,
                    "example": block["name"],
                    "fix_hint": hint,
                }
                buckets[code] = entry
                order.append(code)
            entry["count"] += 1
            if issue["level"] == "error":
                entry["severity"] = "error"

    # Запрещённые хостинги: валидатор смотрит их только для Мегамаркета/AliExpress,
    # а в публичном превью это универсальный стоппер — считаем отдельно
    host_hits = 0
    example = ""
    for p in products:
        urls = p.get("photos") or []
        if any(any(host in str(u).lower() for host in FORBIDDEN_PHOTO_HOSTS) for u in urls):
            host_hits += 1
            example = example or (p.get("name") or "")[:60]
    if host_hits:
        entry = buckets.get("PHOTO_HOST_FORBIDDEN")
        if entry is None:
            buckets["PHOTO_HOST_FORBIDDEN"] = {
                "code": "PHOTO_HOST_FORBIDDEN",
                "severity": "warning",
                "field": "photos",
                "count": host_hits,
                "example": example,
                "fix_hint": "Ссылки на Яндекс.Диск/Google Drive/Dropbox не примут площадки — замените на прямые HTTPS-ссылки",
            }
            order.append("PHOTO_HOST_FORBIDDEN")
        else:
            entry["count"] = max(entry["count"], host_hits)

    return [buckets[c] for c in order]


# ==================== Правила цен (rules_applied) ====================


def rules_applied_for(target: str) -> list[dict]:
    """Правила цен целевой площадки из PRICE_RULES — показываем, не применяем.

    Множитель 1.0 («цена как есть») правилом не считаем — список не шумит.
    """
    multiplier = PRICE_RULES.get(target, 1.0)
    if multiplier == 1.0:
        return []
    code = _PLATFORM_CODE.get(target, target.upper())
    return [
        {
            "code": f"PRICE_{code}_X{int(round(multiplier * 100))}",
            "description": (
                f"Цена пересчитывается ×{multiplier} при выгрузке на "
                f"{PLATFORM_CONFIG.get(target, {}).get('name', target)}"
            ),
            "value": multiplier,
            "editable": False,
        }
    ]


# ==================== Обязательные поля цели (unknown-шаблон) ====================


def required_target_fields(target: str) -> list[str]:
    """Обязательные поля целевой площадки — из спеков тем же путём, что
    routers/export/preview.py (запрос PlatformCategorySpec по площадке);
    без посеянных спеков — фолбэк-набор."""
    from database.models import PlatformCategorySpec
    from database.session import SessionLocal

    try:
        with SessionLocal() as db:
            specs = (
                db.query(PlatformCategorySpec)
                .filter(PlatformCategorySpec.platform == target)
                .order_by(PlatformCategorySpec.id)
                .limit(3)
                .all()
            )
    except Exception:
        specs = []

    fields: list[str] = []
    for s in specs:
        for f in (s.spec or {}).get("required_fields") or []:
            if f not in fields:
                fields.append(f)
    return fields[:15] or list(_FALLBACK_REQUIRED_FIELDS)


def suggest_column_map(headers: list[str]) -> dict[str, str]:
    """Подсказка маппинга для unknown-шаблона: нормализованные заголовки
    против ключевых наборов SmartMarketplaceParser (переиспользование,
    не копия)."""
    norm_to_col: dict[str, str] = {}
    for col in headers:
        nc = _norm_col(col)
        if nc:
            norm_to_col.setdefault(nc, str(col))

    def _first(keys) -> str | None:
        for k in keys:
            col = norm_to_col.get(k)
            if col is not None:
                return col
        return None

    suggested: dict[str, str] = {}
    pairs = (
        ("sku", SmartMarketplaceParser.SKU_KEYS),
        ("name", SmartMarketplaceParser.NAME_KEYS),
        ("price", SmartMarketplaceParser.PRICE_KEYS),
        ("description", SmartMarketplaceParser.DESC_KEYS),
        ("brand", SmartMarketplaceParser.BRAND_KEYS),
        ("barcode", SmartMarketplaceParser.BARCODE_KEYS),
        ("category", SmartMarketplaceParser.CATEGORY_KEYS),
        ("stock", SmartMarketplaceParser.STOCK_KEYS),
        ("photos", SmartMarketplaceParser.PHOTO_KEYS),
    )
    for key, candidates in pairs:
        col = _first(candidates)
        if col is not None:
            suggested[key] = col
    return suggested


def apply_column_map(
    headers: list[str], rows: list[list[str]], column_map: dict[str, str]
) -> list[dict]:
    """Собирает товары из unknown-таблицы по пользовательскому маппингу
    {name: «колонка», price: «колонка», …} — та же схема полей, что дают
    парсеры (claim пишет её в БД без преобразований)."""
    products: list[dict] = []
    for i, row in enumerate(rows, start=1):
        by_col = dict(zip(headers, row, strict=False))

        # B023: замыкание НЕ берёт переменную цикла — by_col передаётся явно
        def _pick(key: str, _by_col: dict = by_col) -> str:
            col = (column_map or {}).get(key)
            if not col or col not in _by_col:
                return ""
            return str(_by_col.get(col) or "").strip()

        name = _pick("name")
        sku = _pick("sku")
        if not name and not sku:
            continue

        raw_price = _pick("price")
        price = 0.0
        if raw_price:
            cleaned = re.sub(r"[^\d.,]", "", raw_price).replace(",", ".")
            try:
                price = float(cleaned) if cleaned else 0.0
            except ValueError:
                price = 0.0

        photos = []
        for part in re.split(r"[;,\s]+", _pick("photos")):
            if part.startswith(("http://", "https://")) and part not in photos:
                photos.append(part)

        stock_raw = _pick("stock")
        try:
            stock = int(float(stock_raw.replace(",", "."))) if stock_raw else 10
        except ValueError:
            stock = 10

        sku_val = sku or f"PUB-{i}"
        products.append(
            {
                "external_id": sku_val,
                "sku": sku_val,
                "name": name or f"Товар {sku_val}",
                "price": price,
                "description": _pick("description"),
                "brand": _pick("brand"),
                "barcode": _pick("barcode"),
                "category": _pick("category"),
                "stock": stock,
                "photos": photos,
            }
        )
    return products


# ==================== Сборка payload (ТЗ п.5) ====================


def _enforce_payload_budget(payload: dict) -> dict:
    """Сериализованный размер ≤ PUBLIC_PAYLOAD_MAX_BYTES: сначала режем
    preview_rows, потом mapping; summary/issues остаются полными (ТЗ п.3)."""
    budget = settings.PUBLIC_PAYLOAD_MAX_BYTES

    def _size(obj: dict) -> int:
        return len(json.dumps(obj, ensure_ascii=False).encode())

    if _size(payload) <= budget:
        return payload
    payload = {**payload, "preview_rows": []}
    if _size(payload) <= budget:
        return payload
    payload = {**payload, "mapping": []}
    if _size(payload) <= budget:
        return payload
    # Страховка от патологических issues (summary/issues «полные» по ТЗ,
    # но и их обрезаем, а не отвечаем 500)
    payload = {**payload, "issues": payload.get("issues", [])[:20]}
    return payload


def build_payload(
    *,
    source_platform: str | None,
    target_platform: str,
    products: list[dict],
    unknown: dict | None,
    rows_total: int | None = None,
) -> dict:
    """Полный payload превью по схеме ТЗ п.5 (без token/expires_at — их
    добавляет роутер из служебных полей сессии)."""
    mapping = _map_categories(products, target_platform)
    validation = validate_products(products, target_platform)
    issues = aggregate_issues(products, target_platform)

    # compute_fill ждёт поля уровня БД (photos_count) — добавляем производные
    fill_products = [dict(p, photos_count=len(p.get("photos") or [])) for p in products]
    fill = compute_fill(fill_products)

    automapped = sum(1 for m in mapping if m["method"] == "auto")
    automapped_pct = round(automapped / len(mapping) * 100, 1) if mapping else 0.0

    preview_rows = []
    for i, p in enumerate(products[:PREVIEW_ROWS_COUNT]):
        m = mapping[i] if i < len(mapping) else {}
        before = {
            "name": (p.get("name") or "")[:120],
            "sku": (p.get("sku") or "")[:64],
            "price": float(p.get("price") or 0),
            "category": (p.get("category") or "")[:120],
            "photos_count": len(p.get("photos") or []),
        }
        after = {
            **before,
            "category": m.get("target_category_name") or before["category"],
            "target_category_id": m.get("target_category_id"),
            "needs_review": m.get("method") == "needs_review",
        }
        preview_rows.append({"before": before, "after": after})

    total = rows_total if rows_total is not None else len(products)
    payload = {
        "source_platform": source_platform or "unknown",
        "target_platform": target_platform,
        "summary": {
            "rows_total": total,
            "rows_parsed": len(products),
            "rows_skipped": max(0, total - len(products)),
            "fill_pct": fill["avg_fill_pct"],
            "ready_count": validation["ready"],
            "blocked_count": validation["with_errors"],
            "automapped_pct": automapped_pct,
        },
        "issues": issues,
        "mapping": mapping,
        "rules_applied": rules_applied_for(target_platform),
        "preview_rows": preview_rows,
        "unknown_template": unknown,
        "gate": {
            "free_sku": settings.PUBLIC_FREE_SKU,
            "packs": _packs_teaser(),
        },
    }
    return _enforce_payload_budget(payload)


def _packs_teaser() -> list[dict]:
    try:
        packs = json.loads(settings.PUBLIC_PACKS_TEASER)
        return packs if isinstance(packs, list) else []
    except (ValueError, TypeError):
        logger.warning("PUBLIC_PACKS_TEASER не парсится как JSON — гейт без пакетов")
        return []


def validate_target(target: str) -> str:
    target = (target or "").strip().lower()
    if target not in Platform.all_values():
        raise _public_error(
            "VALIDATION_ERROR",
            400,
            f"Неизвестная целевая площадка: {target!r}. Доступные: {Platform.all_values()}",
        )
    # Коммит 10: фича-флаг uzum — выкл = не предлагаем как цель (парсинг
    # uzum-файлов как ИСТОЧНИКА при этом работает)
    if target == "uzum" and not settings.UZUM_ENABLED:
        raise _public_error(
            "VALIDATION_ERROR",
            400,
            "Площадка 'uzum' временно недоступна — попробуйте позже",
        )
    return target


# ==================== Полный пайплайн загрузки ====================


def process_upload(contents: bytes, file_type: str, target: str) -> tuple[str, dict]:
    """Пайплайн POST /api/public/preview (выполняется в threadpool).

    Возвращает (token, session). Сессия хранит и сырые товары, и последний
    payload — target/columns пересчитывают из товаров без повторного парсинга,
    claim пишет товары в БД тем же персистом, что файловый импорт.
    """
    headers, rows = read_table_capped(contents, file_type)
    platform, result = detect_and_parse(contents, file_type, headers=headers)

    unknown: dict | None = None
    if platform is None:
        # Шаблон не распознан — НЕ ошибка (ТЗ п.6): 201 с unknown_template,
        # пользователь мапит колонки сам через POST /preview/{token}/columns
        unknown = {
            "headers": [str(h) for h in headers],
            "suggested": suggest_column_map([str(h) for h in headers]),
            "required_target_fields": required_target_fields(target),
        }
        products: list[dict] = []
    else:
        products = result.products or []

    payload = build_payload(
        source_platform=platform,
        target_platform=target,
        products=products,
        unknown=unknown,
        # unknown: rows — это строки данных после шапки; известный шаблон —
        # total_rows из ParseResult (парсер мог пропустить строки-подсказки)
        rows_total=(len(rows) if platform is None else result.total_rows),
    )

    token = secrets.token_urlsafe(24)
    now = utcnow()
    session = {
        "created_at": now.isoformat(),
        "expires_at": _expires_at_iso(now),
        "claimed": False,
        "claim_user_id": None,
        "claim_result": None,
        "column_map": None,
        "source_platform": platform,
        "file_type": file_type,
        "target_platform": target,
        "rows_total": len(rows) if platform is None else result.total_rows,
        # для unknown-шаблона храним исходную таблицу (≤50 строк, ячейки ≤300 симв.)
        "unknown_headers": [str(h) for h in headers] if platform is None else None,
        "unknown_rows": rows if platform is None else None,
        "products": _products_for_storage(products),
        "payload": payload,
    }
    store_session(token, session)
    return token, session


def _expires_at_iso(now) -> str:
    from datetime import timedelta

    return (now + timedelta(seconds=_ttl_seconds())).isoformat()


def _products_for_storage(products: list[dict]) -> list[dict]:
    """Товары в сессию: фото-списки ужимаем (payload-бюджет), остальное как есть."""
    stored = []
    for p in products[: settings.PUBLIC_MAX_ROWS]:
        q = dict(p)
        q["photos"] = [str(u)[:500] for u in (p.get("photos") or [])[:30]]
        q["name"] = (p.get("name") or "")[:500]
        q["description"] = (p.get("description") or "")[:2000]
        stored.append(q)
    return stored


def recompute_target(session: dict, target: str) -> dict:
    """POST /preview/{token}/target: пересчёт по новой целевой площадке."""
    payload = build_payload(
        source_platform=session.get("source_platform"),
        target_platform=target,
        products=session.get("products") or [],
        unknown=_unknown_of_session(session) if session.get("unknown_headers") else None,
        rows_total=session.get("rows_total"),
    )
    session = {**session, "target_platform": target, "payload": payload}
    return session


def apply_columns(session: dict, column_map: dict[str, str]) -> dict:
    """POST /preview/{token}/columns: собрать товары из unknown-таблицы."""
    if not session.get("unknown_headers"):
        raise _public_error(
            "VALIDATION_ERROR",
            400,
            "Маппинг колонок применим только к нераспознанному шаблону — этот файл уже разобран",
        )

    unknown_headers = session["unknown_headers"]
    unknown_rows = session.get("unknown_rows") or []
    products = apply_column_map(unknown_headers, unknown_rows, column_map or {})

    # Шаблон теперь распознан пользователем — unknown_template в payload
    # обнуляем (заголовки остаются в сессии для повторного маппинга)
    payload = build_payload(
        source_platform=None,
        target_platform=session.get("target_platform") or "ozon",
        products=products,
        unknown=None,
        rows_total=len(unknown_rows),
    )
    return {
        **session,
        "column_map": column_map,
        "products": _products_for_storage(products),
        "payload": payload,
    }


def _unknown_of_session(session: dict) -> dict | None:
    headers = session.get("unknown_headers")
    if not headers:
        return None
    return {
        "headers": headers,
        "suggested": suggest_column_map(headers),
        "required_target_fields": required_target_fields(session.get("target_platform") or "ozon"),
    }


def public_response(token: str, session: dict) -> dict:
    """Форма ответа ТЗ п.4: 201/200 {token, payload} (token дублируется
    внутри payload — схема ТЗ п.5 включает его в payload)."""
    payload = {**session["payload"], "token": token, "expires_at": session["expires_at"]}
    return {"token": token, "payload": payload}


def claim_products(session: dict, user_id: int) -> dict:
    """Перенос товаров превью в аккаунт (вызывается в threadpool).

    Персист — тот же, что у файлового импорта (_persist_imported_products
    → repo.bulk_import, upsert по external_id/sku в рамках пользователя).
    Источник помечается public_demo — метка для будущего grandfathering.
    """
    from routers.import_router._support import _persist_imported_products

    products = session.get("products") or []
    if not products:
        raise _public_error(
            "CLAIM_FAILED",
            409,
            "В сессии нет распознанных товаров — загрузите файл или замапьте колонки",
        )

    source_platform = session.get("source_platform")
    base_name = PLATFORM_CONFIG.get(source_platform or "", {}).get("name") or "Публичное превью"
    source_label = f"{base_name} (public_demo)"

    try:
        created, updated = _persist_imported_products(user_id, source_label, "upsert", products)
    except Exception as e:
        logger.error("public claim: ошибка записи товаров (user=%s): %s", user_id, e)
        raise _public_error(
            "CLAIM_FAILED", 409, "Не удалось перенести товары в аккаунт — попробуйте позже"
        ) from e
    return {"products_created": created, "products_updated": updated}
