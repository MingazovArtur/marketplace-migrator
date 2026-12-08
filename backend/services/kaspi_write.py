"""Kaspi write-контур (Коммит 13): dry-run, ledger, guards, rollback.

Слои (ТЗ H4): routers/kaspi_write.py — HTTP-обвязка; здесь — вся логика.

Поток: preview (dry-run, НОЛЬ write-вызовов) → commit {job_id,
confirm_guards[]} → джоба через клиент Коммита 12 (create_import §3.2) →
поллинг модерации до 3 раб. дней (§6) → итог {ok, failed, skipped,
blocked, pending} → при необходимости retry (только failed, ≤5, backoff)
и rollback (API не удаляет карточки — инструкция ручной деактивации).

Guard'ы (гайд §3.1/§5/§6, ничего не выдумано):
  blocking (чините данные, отправка невозможна):
    BAD_PRICE      — цена ≤ 0 или нецелые тенге (прайс-лист — целые, §5.1);
    NEGATIVE_STOCK — остаток < 0;
    NO_CATEGORY    — у товара нет категории Kaspi (конструктор/выбор).
  non-confirmable (подтвердить НЕЛЬЗЯ — исправьте товар):
    DUPLICATE_BARCODE — один штрихкод на два+ товара партии (НКТ, §4);
    DUPLICATE_CARD    — товар уже привязан к карточке снапшота (§6: дубль
                        и так привязывается автоматически — новую создавать
                        не нужно, обновите её прайс-листом);
    BAD_CATEGORY      — категории нет в справочнике §2.1 (импорт принимает
                        только листевые, §3.1);
    MANDATORY_MISSING — не заполнена обязательная характеристика категории;
    ENUM_INVALID      — значение enum-характеристики вне справочника §2.3;
    BAD_SKU           — SKU: цифры+латиница, ≤20 символов (§5.2/§3.1);
    BAD_PHOTOS        — нет фото или ссылка не https (§3.1: валидна =
                        скачиваемая картинка; http для карточек не даём).
  confirmable (осознанное подтверждение продавцом):
    PRICE_DEVIATION   — цена отличается >30% от карточки снапшота (цена
                        ошибки — деньги; подтверждается явно).

Ledger kaspi_write_ops: идемпотентность sha256(user, sku, barcode,
body-hash, UTC-день) — повтор → skipped БЕЗ вызова; аудит всех операций
включая skipped/blocked; ретеншн 180 дней (purge_old_ops); в error —
только санитизированные сообщения (без токена и тел ответов).

Прайс-лист: методы цен/остатков в API НЕТ (гайд §5) — дифф-предпросмотр
против последнего собранного нами файла (kaspi_pricelist_state) живёт
в файловой полосе (kaspi_file_lane.pricelist_diff_preview).
"""

import asyncio
import hashlib
import json
import logging
import secrets
import time
from datetime import timedelta
from decimal import ROUND_HALF_UP

from sqlalchemy import select

from core.exceptions import AppException
from core.redis_client import redis_client
from core.time import utcnow
from database.models import KaspiWriteOp, Product
from database.session import SessionLocal
from services import export_quota, kaspi_credentials, kaspi_specs
from services import kaspi_api_client as api
from services import kaspi_file_lane as lane

logger = logging.getLogger(__name__)

# ==================== Константы контура ====================

MAX_WRITE_PRODUCTS = 200          # одна партия джобы (как file lane)
WRITE_JOB_TTL_SEC = 72 * 3600     # модерация — до 3 раб. дней (§6)
USER_LOCK_TTL_SEC = 300           # per-user лок: SET NX EX 300
RETRY_MAX_ATTEMPTS = 5            # retry только failed, максимум 5
RETRY_BACKOFF_MIN = 5             # первая пауза retry, минуты (×2 рост)
PRICE_DEVIATION_PCT = 0.30        # >30% — подтверждаемый guard
OP_RETENTION_DAYS = 180           # аудит ledger: 180 дней, потом purge

# Коммит 15.1 (F1): purge удаляет ТОЛЬКО терминальные операции —
# pending/failed переживают чистку (retry-цепочка + аудит незавершённых)
TERMINAL_OP_STATUSES = ("ok", "skipped", "blocked", "rolled_back")

GUARD_BLOCKING = "blocking"
GUARD_NON_CONFIRMABLE = "non_confirmable"
GUARD_CONFIRMABLE = "confirmable"

GUARD_LEVELS = {
    "BAD_PRICE": GUARD_BLOCKING,
    "NEGATIVE_STOCK": GUARD_BLOCKING,
    "NO_CATEGORY": GUARD_BLOCKING,
    "DUPLICATE_BARCODE": GUARD_NON_CONFIRMABLE,
    "DUPLICATE_CARD": GUARD_NON_CONFIRMABLE,
    "BAD_CATEGORY": GUARD_NON_CONFIRMABLE,
    "MANDATORY_MISSING": GUARD_NON_CONFIRMABLE,
    "ENUM_INVALID": GUARD_NON_CONFIRMABLE,
    "BAD_SKU": GUARD_NON_CONFIRMABLE,
    "BAD_PHOTOS": GUARD_NON_CONFIRMABLE,
    "PRICE_DEVIATION": GUARD_CONFIRMABLE,
}

WRITE_JOB_PREFIX = "kaspi:write:job:"
USER_LOCK_PREFIX = "kaspi:write:lock:"

# Rollback: у Kaspi НЕТ метода удаления/деактивации карточки (гайд §8) —
# честная инструкция вместо «магии». Barcode-привязка (НКТ §4) требует
# masterSku из кабинета, которого в результатах импорта нет — откат
# привязки невозможен, тоже инструкция.
ROLLBACK_INSTRUCTION = (
    "Kaspi API не удаляет карточки. Деактивируйте товар вручную: кабинет → "
    "Управление товарами → найдите карточку по SKU «{sku}» → снять с продажи "
    "(или удалить черновик в «Нераспознанные товары»). История операции "
    "сохранена в аудите (номер джобы {job_id})."
)
ROLLBACK_BARCODE_NOTE = (
    "Штрихкод: привязка НКТ не откатывается через API (нужен masterSku из "
    "кабинета) — если привязывали вручную, удалите привязку в карточке товара."
)


class KaspiWriteBusy(AppException):
    """Per-user лок: уже идёт commit этого пользователя (409)."""

    def __init__(self):
        super().__init__(
            message=(
                "Уже идёт отправка в Kaspi (не более одной одновременно) — "
                "повторите через минуту"
            ),
            status_code=409,
            error_code="KASPI_WRITE_BUSY",
        )


class KaspiWriteGuard(AppException):
    """Есть guard'ы, требующие явного подтверждения (409 KASPI_WRITE_GUARD)."""

    def __init__(self, pending: list[str], details: dict):
        super().__init__(
            message=(
                "Есть предупреждения, требующие подтверждения: "
                + ", ".join(pending)
                + ". Отметьте их в форме (confirm_guards) или исправьте товары."
            ),
            status_code=409,
            error_code="KASPI_WRITE_GUARD",
            details=details,
        )


# ==================== Тело импорта (гайд §3.1–§3.2) ====================


def build_import_item(product: Product, category: str, attributes: dict) -> dict:
    """Товар → тело импорта Kaspi (строго по JSON-схеме §3.1).

    weight НЕ отправляем: поле optional, а единицы измерения в снапшоте
    гида не указаны — не выдумываем (добавим после пробы §9.1
    docs/kaspi-api.md). images — {url}; attributes — [{code, value}].
    """
    photos = [str(u) for u in (product.photos or []) if u]
    items = {
        "sku": (product.sku or "").strip(),
        "title": (product.name or "").strip()[:1024],
        "brand": (product.brand or "").strip() or lane.NO_BRAND,
        "category": (category or "").strip(),
        "images": [{"url": u} for u in photos],
    }
    description = (product.description or "").strip()
    if description:
        items["description"] = description[:1024]
    attrs = []
    for code, value in (attributes or {}).items():
        # §3.1: value — string | number | boolean | массив строк (multiValued)
        if isinstance(value, (list, tuple)):
            attrs.append({"code": str(code), "value": [str(v) for v in value]})
        elif isinstance(value, bool):
            attrs.append({"code": str(code), "value": value})
        else:
            attrs.append({"code": str(code), "value": str(value)})
    if attrs:
        items["attributes"] = attrs
    return items


def idempotency_key(user_id: int, item: dict, barcode: str | None) -> str:
    """sha256(user, sku, barcode, body-hash, UTC-день).

    Один день в ключе: повторная отправка того же тела на следующий день
    — осознанное действие (карточка могла не пройти модерацию), а в тот
    же день — защита от дабл-клика/дубля (гайд §6: дубль привяжется к
    существующей карточке автоматически, нам это не нужно).
    """
    body_hash = hashlib.sha256(
        json.dumps(item, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    day = utcnow().strftime("%Y-%m-%d")
    material = f"{user_id}|{item.get('sku', '')}|{barcode or ''}|{body_hash}|{day}"
    return hashlib.sha256(material.encode()).hexdigest()


# ==================== Guards ====================


def _price_tenge(product: Product) -> int | None:
    """Цена в целых тенге или None (нецелая — guard BAD_PRICE)."""
    if product.price is None:
        return None
    try:
        value = product.price
        cents = value - value.to_integral_value(rounding=ROUND_HALF_UP)
        if cents != 0:
            return None  # нецелые тенге — прайс Kaspi целые (§5.1)
        return int(value)
    except AttributeError:  # float (легаси-строки) — округляем
        return int(round(float(product.price)))


def evaluate_row_guards(
    product: Product,
    item: dict,
    *,
    category: str | None,
    categories_ref: list[dict],
    attributes_ref: list[dict],
    enum_values: dict[str, list[str]],
    matched_snapshot_sku: str | None,
    matched_snapshot_price: int | None,
    barcode_counts: dict[str, int],
) -> list[dict]:
    """Все guard'ы одного товара. Чистая функция (тестируется напрямую)."""
    guards: list[dict] = []

    def _add(code: str, message: str, **extra):
        guards.append({"code": code, "level": GUARD_LEVELS[code], "message": message, **extra})

    # --- blocking ---
    price = _price_tenge(product)
    if product.price is None or (price is not None and price <= 0):
        _add("BAD_PRICE", "Цена должна быть больше нуля (тенге)")
    elif price is None:
        _add("BAD_PRICE", "Цена должна быть целым числом тенге (без копеек)")
    if product.stock is not None and product.stock < 0:
        _add("NEGATIVE_STOCK", "Остаток не может быть отрицательным")
    if not category:
        _add(
            "NO_CATEGORY",
            "Не выбрана категория Kaspi — заполните карточку в конструкторе "
            "или выберите категорию для партии",
        )

    # --- non-confirmable ---
    barcode = (product.barcode or "").strip()
    if barcode and barcode_counts.get(barcode, 0) > 1:
        _add("DUPLICATE_BARCODE", f"Штрихкод {barcode} указан у нескольких товаров партии")
    if matched_snapshot_sku:
        _add(
            "DUPLICATE_CARD",
            f"Товар совпадает с карточкой {matched_snapshot_sku} вашего каталога "
            "Kaspi — обновите её прайс-листом, новая карточка создаст дубль",
            matched_sku=matched_snapshot_sku,
        )
    if category and categories_ref and not any(
        str(c.get("code")) == category for c in categories_ref
    ):
        _add(
            "BAD_CATEGORY",
            "Категории нет в справочнике Kaspi (импорт принимает только листевые "
            "категории из справочника, гайд §3.1)",
        )

    sku_check = lane.validate_sku(product.sku)
    if not sku_check["valid"]:
        _add("BAD_SKU", sku_check["reason"])

    photos = [str(u) for u in (product.photos or []) if u]
    if not photos:
        _add("BAD_PHOTOS", "У товара нет фото — импорт требует минимум одно (гайд §3.1)")
    else:
        bad = [u for u in photos if not u.lower().startswith("https://")]
        if bad:
            _add(
                "BAD_PHOTOS",
                f"Ссылки на фото должны быть https ({bad[0][:80]}…) — скачиваемая "
                "картинка по защищённому адресу",
            )

    # mandatory/enum по справочнику характеристик категории
    if attributes_ref:
        filled = {
            str(a["code"]): a["value"]
            for a in item.get("attributes", [])
            if isinstance(a, dict) and a.get("code")
        }
        for attr in attributes_ref:
            code = str(attr.get("code") or "")
            if not code:
                continue
            value = filled.get(code)
            if attr.get("mandatory") and (value is None or value == "" or value == []):
                _add(
                    "MANDATORY_MISSING",
                    f"Обязательная характеристика не заполнена: {code}",
                    attribute=code,
                )
                continue
            if attr.get("type") == "enum" and value is not None:
                allowed = enum_values.get(code) or []
                if allowed:
                    values = value if isinstance(value, list) else [value]
                    for v in values:
                        if str(v) not in allowed:
                            _add(
                                "ENUM_INVALID",
                                f"Значение «{v}» вне справочника характеристики {code}",
                                attribute=code,
                            )
                            break

    # --- confirmable ---
    if (
        matched_snapshot_price
        and price
        and matched_snapshot_price > 0
        and abs(price - matched_snapshot_price) / matched_snapshot_price > PRICE_DEVIATION_PCT
    ):
        _add(
            "PRICE_DEVIATION",
            f"Цена отличается от карточки каталога больше чем на 30% "
            f"({matched_snapshot_price} → {price} тенге)",
            old_price=matched_snapshot_price,
            new_price=price,
        )
    return guards


# ==================== Dry-run preview (ноль write-вызовов) ====================


async def _load_products(db, user_id: int, product_ids: list[int]) -> list[Product]:
    rows = (
        await db.execute(
            select(Product).where(Product.user_id == user_id, Product.id.in_(product_ids))
        )
    ).scalars().all()
    by_id = {p.id: p for p in rows}
    return [by_id[i] for i in product_ids if i in by_id]


def _product_category(product: Product, fallback: str | None) -> tuple[str | None, dict]:
    """Категория Kaspi товара: конструктор (platform=kaspi) → fallback партии."""
    constructor = product.constructor if isinstance(product.constructor, dict) else {}
    if constructor.get("platform") == "kaspi" and constructor.get("category_code"):
        return str(constructor["category_code"]), constructor
    return (fallback or None), constructor


async def preview(db, user_id: int, product_ids: list[int], category_fallback: str | None) -> dict:
    """Dry-run: тела + дифф old→new + guard'ы. НОЛЬ write-вызовов.

    Читаются только справочники (кэш 24 ч, Коммит 12) и снапшот каталога.
    """
    api.ensure_enabled()
    token = kaspi_credentials.get_active_token(user_id)
    if not token:
        raise AppException(
            message="Сначала сохраните токен Kaspi API (карточка «Токен» выше)",
            status_code=409,
            error_code="KASPI_TOKEN_MISSING",
        )

    if not product_ids:
        raise AppException(
            message="Не выбраны товары", status_code=400, error_code="VALIDATION_ERROR"
        )
    if len(product_ids) > MAX_WRITE_PRODUCTS:
        raise AppException(
            message=f"Максимум {MAX_WRITE_PRODUCTS} товаров за одну отправку",
            status_code=400,
            error_code="VALIDATION_ERROR",
        )

    products = await _load_products(db, user_id, product_ids)
    if not products:
        raise AppException(
            message="Товары не найдены", status_code=404, error_code="NOT_FOUND"
        )

    snapshot = await lane._catalog_items(db, user_id)
    categories_ref = await _maybe(kaspi_specs.get_categories, user_id, token)

    # справочники характеристик по уникальным категориям партии
    attrs_by_category: dict[str, list[dict]] = {}
    enum_values: dict[str, list[str]] = {}
    for p in products:
        cat, _ = _product_category(p, category_fallback)
        if cat and cat not in attrs_by_category:
            attrs_by_category[cat] = await _maybe(kaspi_specs.get_attributes, user_id, token, cat)
    for cat, attrs in attrs_by_category.items():
        for attr in attrs:
            if attr.get("type") == "enum" and attr.get("mandatory"):
                values = await _maybe(
                    kaspi_specs.get_attribute_values, user_id, token, cat, str(attr.get("code"))
                )
                enum_values[str(attr.get("code"))] = [str(v.get("code")) for v in values if v.get("code")]

    # дубли штрихкодов в партии
    barcode_counts: dict[str, int] = {}
    for p in products:
        bc = (p.barcode or "").strip()
        if bc:
            barcode_counts[bc] = barcode_counts.get(bc, 0) + 1

    rows = []
    for p in products:
        cat, constructor = _product_category(p, category_fallback)
        attributes = constructor.get("attributes") or {}
        item = build_import_item(p, cat or "", attributes)

        # матчинг к снапшоту (анти-дубль + old price): точный SKU, иначе скор
        matched_sku, matched_price = None, None
        best, best_score = None, 0.0
        for snap in snapshot:
            if p.sku and snap.get("sku") and p.sku.strip() == str(snap["sku"]).strip():
                best, best_score = snap, 1.0
                break
            s = lane.match_score(p, snap)
            if s > best_score:
                best, best_score = snap, s
        if best and best_score >= lane.settings.KASPI_MATCH_AUTO_THRESHOLD:
            matched_sku = str(best["sku"])
            matched_price = best.get("price")

        guards = evaluate_row_guards(
            p,
            item,
            category=cat,
            categories_ref=categories_ref or [],
            attributes_ref=attrs_by_category.get(cat or "", []),
            enum_values=enum_values,
            matched_snapshot_sku=matched_sku,
            matched_snapshot_price=matched_price,
            barcode_counts=barcode_counts,
        )
        blocking = [g for g in guards if g["level"] == GUARD_BLOCKING]
        rows.append(
            {
                "product_id": p.id,
                "name": p.name,
                "sku": (p.sku or "").strip(),
                "barcode": (p.barcode or "").strip() or None,
                "category": cat,
                "old_price": matched_price,
                "new_price": _price_tenge(p),
                "guards": guards,
                # dry-run таблица old→new: строка пойдёт в отправку?
                "would": "blocked" if blocking or any(g["level"] == GUARD_NON_CONFIRMABLE for g in guards) else "create",
                "item": item,
            }
        )

    job = {
        "job_id": secrets.token_urlsafe(12),
        "user_id": user_id,
        "status": "dryrun",
        "created_at": time.time(),
        "category_fallback": category_fallback,
        "product_ids": [p.id for p in products],
        "rows": rows,
        # Коммит 17: справочные проверки перед выгрузкой (EAN checksum,
        # чеклист сертификатов по ТН ВЭД) — warning-и, НЕ guard'ы: dry-run
        # не блокируется, решения остаёт за продавцом. Ключ — product_id.
        "preexport": _preexport_for_products(products),
    }
    _save_job(job)

    from services import funnel

    funnel.emit(
        "kaspi_write_dryrun",
        user_id=user_id,
        props={
            "products": len(products),
            "blocked": sum(1 for r in rows if r["would"] == "blocked"),
        },
    )
    # Полная джоба (с телами импорта) — роутер отдаёт public_job()
    return job


def _preexport_for_products(products) -> dict:
    """Коммит 17: preexport-проверки для dry-run payload (см. services/
    preexport_checks.py). Сбой проверок не роняет dry-run — пустой ответ."""
    try:
        from services import preexport_checks

        dicts = [
            {
                "id": p.id,
                "name": p.name,
                "category": p.category,
                "barcode": p.barcode,
                "okpd_code": p.okpd_code,
            }
            for p in products
        ]
        result = preexport_checks.run(dicts, "kaspi")
        return {
            "issues_by_product": result["issues_by_product"],
            "checklist": result["checklist"],
            "barcode_strict": result["barcode_strict"],
        }
    except Exception as e:  # noqa: BLE001 — справочный блок, не роняет dry-run
        logger.warning("kaspi_write: preexport-проверки пропущены: %s", e)
        return {"issues_by_product": {}, "checklist": [], "barcode_strict": False}


async def _maybe(fn, *args):
    """Справочник (sync: Redis + httpx) в треде; недоступен (Kaspi
    деградировал) → guard'ы по нему не проверяем, но и отправку не делаем:
    commit потребует свежий preview. Здесь (preview) честно отдаём
    None-справочник — commit пересчитает."""
    try:
        return await asyncio.to_thread(fn, *args)
    except AppException as e:
        logger.warning("kaspi_write: справочник недоступен: %s", e.message)
        return None


# ==================== Commit: ledger + отправка ====================


def _save_job(job: dict) -> None:
    redis_client.set(
        WRITE_JOB_PREFIX + job["job_id"], json.dumps(job, ensure_ascii=False), ex=WRITE_JOB_TTL_SEC
    )


def load_job(job_id: str) -> dict | None:
    raw = redis_client.get(WRITE_JOB_PREFIX + job_id)
    return json.loads(raw) if raw else None


def assert_job_owner(job: dict, user_id: int) -> None:
    if job.get("user_id") != user_id:
        raise AppException("Задача не найдена", status_code=404, error_code="NOT_FOUND")


def public_job(job: dict) -> dict:
    """Ответ без тел импорта (тела — только внутри сервиса/воркера)."""
    rows = [
        {k: v for k, v in r.items() if k != "item"}
        for r in job.get("rows", [])
    ]
    return {
        "job_id": job["job_id"],
        "status": job.get("status"),
        "created_at": job.get("created_at"),
        "rows": rows,
        "summary": job_summary(job),
        # Коммит 17: справочные проверки (EAN/TN ВЭД/сертификаты) — warning-и
        "preexport": job.get("preexport") or {
            "issues_by_product": {},
            "checklist": [],
            "barcode_strict": False,
        },
    }


def job_summary(job: dict) -> dict:
    rows = job.get("rows", [])
    ops = job.get("ops") or []
    if ops:
        # после commit считаем по ledger-операциям джобы
        counts = dict.fromkeys(("ok", "failed", "skipped", "blocked", "pending", "rolled_back"), 0)
        for op in ops:
            counts[op.get("status")] = counts.get(op.get("status"), 0) + 1
        return counts
    return {
        "total": len(rows),
        "would_create": sum(1 for r in rows if r.get("would") == "create"),
        "blocked": sum(1 for r in rows if r.get("would") == "blocked"),
        "confirmable": sorted(
            {
                g["code"]
                for r in rows
                for g in r.get("guards", [])
                if g["level"] == GUARD_CONFIRMABLE
            }
        ),
    }


class _UserLock:
    """Per-user лок: SET NX EX 300 (одна отправка одновременно).

    acquire/release вместо контекст-менеджера: лок живёт через await
    (пересчёт preview) — with-блок вокруг async-кода не работает.
    """

    def __init__(self, user_id: int):
        self.key = f"{USER_LOCK_PREFIX}{user_id}"

    def acquire(self) -> None:
        got = redis_client.set(self.key, "1", nx=True, ex=USER_LOCK_TTL_SEC)
        if not got:
            raise KaspiWriteBusy()

    def release(self) -> None:
        try:
            redis_client.delete(self.key)
        except Exception:  # pragma: no cover
            logger.warning("kaspi_write: не удалось снять лок user=%s", self.key)


async def commit(db, user_id: int, job_id: str, confirm_guards: list[str]) -> dict:
    """Подтверждение: guards пересчитываются на свежих данных → ledger →
    отправка через клиента Коммита 12 (очередь kaspi_api) → квота.
    """
    api.ensure_enabled()
    job = load_job(job_id)
    if job is None:
        raise AppException(
            message="Задача не найдена или истекла (72 часа) — сделайте новый dry-run",
            status_code=404,
            error_code="NOT_FOUND",
        )
    assert_job_owner(job, user_id)

    confirmable = set(confirm_guards or [])

    # НЕподтверждённые подтверждаемые guard'ы → 409 (осознанность)
    need_confirm = _unconfirmed_guards(job, confirmable)
    if need_confirm:
        raise KaspiWriteGuard(need_confirm, {"guards": need_confirm})

    lock = _UserLock(user_id)
    lock.acquire()
    try:
        # Пересчитать guards на свежих данных: товар могли поправить после
        # preview (тела и справочники могли измениться)
        fresh = await _revalidate(db, user_id, job)
        need_confirm = _unconfirmed_guards(fresh, confirmable)
        if need_confirm:
            _save_job(fresh)
            raise KaspiWriteGuard(need_confirm, {"guards": need_confirm})

        summary, status = await asyncio.to_thread(
            _commit_sync, user_id, job_id, fresh, confirmable
        )
    finally:
        lock.release()

    from services import funnel

    funnel.emit(
        "kaspi_write_ok" if summary.get("pending") else "kaspi_write_fail",
        user_id=user_id,
        props={
            "pending": summary.get("pending", 0),
            "skipped": summary.get("skipped", 0),
            "blocked": summary.get("blocked", 0),
        },
    )
    if summary.get("blocked"):
        funnel.emit(
            "kaspi_write_guard_blocked", user_id=user_id, props={"blocked": summary["blocked"]}
        )
    return {
        "job_id": job_id,
        "status": status,
        "summary": summary,
        "quota": await asyncio.to_thread(export_quota.get_quota_usage, user_id, "kaspi"),
    }


def _unconfirmed_guards(job: dict, confirmable: set) -> list[str]:
    """Подтверждаемые guard'ы джобы, которых нет в списке подтверждённых."""
    return sorted(
        {
            g["code"]
            for r in job.get("rows", [])
            for g in r.get("guards", [])
            if g["level"] == GUARD_CONFIRMABLE and g["code"] not in confirmable
        }
    )


def _commit_sync(user_id: int, job_id: str, fresh: dict, confirmable: set) -> tuple[dict, str]:
    """Ledger + идемпотентность + отправка (sync: SessionLocal/Redis/celery).

    После session.commit() объекты отсоединяются — наружу собираем
    ПЛОСКИЕ dict (op_id/sku/статус), не ORM-инстансы.
    """
    now = utcnow()
    ops_payload = []
    with SessionLocal() as session:
        for row in fresh["rows"]:
            guards = row.get("guards", [])
            non_ok = [g for g in guards if g["level"] != GUARD_CONFIRMABLE]
            key = idempotency_key(user_id, row["item"], row.get("barcode"))

            if non_ok:
                # blocked: аудит обязателен, отправки нет
                op = _upsert_op(
                    session, user_id, job_id, row, key,
                    status="blocked",
                    error="; ".join(g["message"] for g in non_ok)[:512],
                    confirmed=sorted(confirmable & {g["code"] for g in guards}),
                )
                ops_payload.append(
                    {"op_id": op.id, "product_id": op.product_id, "sku": op.sku,
                     "status": "blocked", "item": None}
                )
                continue

            # идемпотентность: тот же товар тем же телом в тот же день
            existing = (
                session.query(KaspiWriteOp)
                .filter(KaspiWriteOp.idempotency_key == key)
                .one_or_none()
            )
            if existing is not None and existing.status in ("ok", "pending", "skipped"):
                existing.job_id = job_id
                existing.confirmed_guards = sorted(confirmable & {g["code"] for g in guards})
                ops_payload.append(
                    {"op_id": existing.id, "product_id": existing.product_id,
                     "sku": existing.sku, "status": "skipped", "item": None}
                )
                continue
            if existing is not None and existing.status == "failed":
                # retry-кандидат: failed + attempts < 5 + backoff прошёл
                if existing.attempts >= RETRY_MAX_ATTEMPTS:
                    op = _upsert_op(
                        session, user_id, job_id, row, key,
                        status="blocked",
                        error="Превышен лимит попыток (5)",
                        confirmed=[], attempts=existing.attempts,
                    )
                    ops_payload.append(
                        {"op_id": op.id, "product_id": op.product_id, "sku": op.sku,
                         "status": "blocked", "item": None}
                    )
                    continue
                if existing.next_retry_at and existing.next_retry_at > now:
                    ops_payload.append(
                        {"op_id": existing.id, "product_id": existing.product_id,
                         "sku": existing.sku, "status": "skipped", "item": None}
                    )
                    continue

            op = _upsert_op(
                session, user_id, job_id, row, key,
                status="pending", error=None,
                confirmed=sorted(confirmable & {g["code"] for g in guards}),
            )
            ops_payload.append(
                {"op_id": op.id, "product_id": op.product_id, "sku": op.sku,
                 "status": "pending", "item": row["item"]}
            )
        session.commit()

    pending = [p for p in ops_payload if p["status"] == "pending"]

    summary = {"ok": 0, "failed": 0, "skipped": 0, "blocked": 0, "pending": 0}
    for p in ops_payload:
        summary[p["status"]] = summary.get(p["status"], 0) + 1

    if pending:
        # Квота: как в файловой полосе — платформа 'kaspi', дедуп пар
        # (товар, площадка) в месяце; списание после успешной постановки
        products_for_quota = [
            {"id": p["product_id"]} for p in pending if p["product_id"]
        ]
        export_quota.check_quota(user_id, "kaspi", products_for_quota)

        items = [p["item"] for p in pending]
        from tasks import kaspi_api_import_task

        kaspi_api_import_task.apply_async((user_id, items, job_id), queue="kaspi_api")
        with SessionLocal() as session:
            for p in pending:
                db_op = session.get(KaspiWriteOp, p["op_id"])
                db_op.attempts = (db_op.attempts or 0) + 1
            session.commit()
        export_quota.consume_quota(user_id, "kaspi", products_for_quota)

    fresh["status"] = "committed" if pending else "nothing_to_send"
    fresh["ops"] = [
        {k: v for k, v in p.items() if k != "item"} for p in ops_payload
    ]
    _save_job(fresh)
    return summary, fresh["status"]


def _upsert_op(
    session,
    user_id: int,
    job_id: str,
    row: dict,
    key: str,
    *,
    status: str,
    error: str | None,
    confirmed: list[str],
    attempts: int | None = None,
) -> KaspiWriteOp:
    """Создать/обновить операцию ledger (аудит каждой, включая blocked)."""
    existing = (
        session.query(KaspiWriteOp).filter(KaspiWriteOp.idempotency_key == key).one_or_none()
    )
    if existing is not None:
        existing.job_id = job_id
        existing.status = status
        existing.error = error
        existing.confirmed_guards = confirmed
        existing.updated_at = utcnow()
        if attempts is not None:
            existing.attempts = attempts
        return existing
    op = KaspiWriteOp(
        user_id=user_id,
        job_id=job_id,
        product_id=row.get("product_id"),
        sku=row.get("sku") or "",
        barcode=row.get("barcode"),
        idempotency_key=key,
        status=status,
        confirmed_guards=confirmed,
        error=error,
        attempts=attempts or 0,
    )
    session.add(op)
    session.flush()
    return op


async def _revalidate(db, user_id: int, job: dict) -> dict:
    """Пересчитать preview джобы на свежих данных (тела + guards).

    Возвращает ПОЛНУЮ джобу (с телами импорта) — commit/retry отправляют
    тела в Kaspi; наружу роутер отдаёт public_job() без тел.
    """
    fresh = await preview(db, user_id, job.get("product_ids", []), job.get("category_fallback"))
    fresh["job_id"] = job["job_id"]  # та же джоба, новый снимок
    fresh["created_at"] = job.get("created_at")
    return fresh


# ==================== Результат модерации → ledger ====================


def apply_import_result(user_id: int, state: dict) -> None:
    """Финал импорта (вызывается задачей Коммита 12): per-SKU state → ops.

    state: {job_id, import_code, result: {total, errors, result: {sku: {state}}}}.
    Джоба retry суффиксируется («{job}#r{n}») — базовый job_id = до «#».
    """
    base_job = str(state.get("job_id", "")).split("#")[0]
    result = (state.get("result") or {}).get("result") or {}
    with SessionLocal() as session:
        ops = (
            session.query(KaspiWriteOp)
            .filter(
                KaspiWriteOp.user_id == user_id,
                KaspiWriteOp.job_id == base_job,
                KaspiWriteOp.status.in_(("pending", "failed")),
            )
            .all()
        )
        for op in ops:
            per_sku = result.get(op.sku)
            if per_sku is None:
                continue
            sku_state = str(per_sku.get("state") or per_sku or "")
            op.import_code = state.get("import_code")
            op.import_state = sku_state[:32] or None
            if sku_state.upper() == "FINISHED":
                op.status = "ok"
                op.error = None
            else:
                op.status = "failed"
                # Санитизация: только state-код, без тел ответов
                op.error = f"Модерация Kaspi: {sku_state[:200]}" if sku_state else "Модерация Kaspi: без статуса"
            op.next_retry_at = utcnow() + timedelta(minutes=RETRY_BACKOFF_MIN)
        session.commit()

    job = load_job(base_job)
    if job is not None:
        with SessionLocal() as session:
            ops = (
                session.query(KaspiWriteOp)
                .filter(KaspiWriteOp.user_id == user_id, KaspiWriteOp.job_id == base_job)
                .all()
            )
            job["ops"] = [
                {"op_id": o.id, "product_id": o.product_id, "sku": o.sku, "status": o.status}
                for o in ops
            ]
        job["status"] = "finished"
        _save_job(job)
    logger.info("kaspi_write: результат модерации применён user=%s job=%s", user_id, base_job)

    # Коммит 15: смена статуса модерации — уведомление продавцу (TG opt-in)
    try:
        from services import sync_scheduler

        with SessionLocal() as session:
            ops = (
                session.query(KaspiWriteOp)
                .filter(KaspiWriteOp.user_id == user_id, KaspiWriteOp.job_id == base_job)
                .all()
            )
        ok_count = sum(1 for o in ops if o.status == "ok")
        failed_count = sum(1 for o in ops if o.status == "failed")
        if ok_count or failed_count:
            sync_scheduler.notify_moderation_result(user_id, base_job, ok_count, failed_count)
    except Exception:  # noqa: BLE001 — уведомление не роняет фиксацию ledger
        logger.warning("kaspi_write: уведомление о модерации не отправлено", exc_info=True)


# ==================== Retry / Rollback / Ledger ====================


async def retry(db, user_id: int, job_id: str) -> dict:
    """Повтор ТОЛЬКО failed операций: attempts < 5, backoff выдержан."""
    api.ensure_enabled()
    job = load_job(job_id)
    if job is None:
        raise AppException(message="Задача не найдена", status_code=404, error_code="NOT_FOUND")
    assert_job_owner(job, user_id)

    lock = _UserLock(user_id)
    lock.acquire()
    try:
        # тела из свежего preview (данные могли поправить — это честно:
        # retry с новым телом = новая запись ledger по body-hash)
        fresh = await _revalidate(db, user_id, job)
        result = await asyncio.to_thread(_retry_sync, user_id, job_id, fresh)
    finally:
        lock.release()
    return result


def _retry_sync(user_id: int, job_id: str, fresh: dict) -> dict:
    """Синхронная часть retry: ledger failed → новая отправка."""
    now = utcnow()
    rows_by_pid = {r["product_id"]: r for r in fresh["rows"] if r.get("product_id")}
    with SessionLocal() as session:
        failed = (
            session.query(KaspiWriteOp)
            .filter(
                KaspiWriteOp.user_id == user_id,
                KaspiWriteOp.job_id == job_id,
                KaspiWriteOp.status == "failed",
            )
            .all()
        )
        retryable = [
            op
            for op in failed
            if op.attempts < RETRY_MAX_ATTEMPTS
            and (op.next_retry_at is None or op.next_retry_at <= now)
        ]
        exhausted = [op for op in failed if op.attempts >= RETRY_MAX_ATTEMPTS]
        for op in exhausted:
            op.status = "blocked"
            op.error = (op.error or "") + " — превышен лимит попыток (5)"

        if not retryable:
            session.commit()
            return {
                "job_id": job_id,
                "retried": 0,
                "exhausted": len(exhausted),
                "message": "Нет операций для повтора (только failed с непревышенным лимитом)",
            }

        items, op_ids, product_ids = [], [], []
        for op in retryable:
            row = rows_by_pid.get(op.product_id)
            if row is None or row.get("would") != "create":
                continue  # товар стал невалидным — остаётся failed
            items.append(row["item"])
            op_ids.append(op.id)
            if op.product_id:
                product_ids.append(op.product_id)

        if not items:
            session.commit()
            return {
                "job_id": job_id,
                "retried": 0,
                "exhausted": len(exhausted),
                "message": "Товары больше не проходят guard'ы — исправьте и сделайте новый dry-run",
            }

        products_for_quota = [{"id": pid} for pid in product_ids]
        export_quota.check_quota(user_id, "kaspi", products_for_quota)

        from tasks import kaspi_api_import_task

        retry_import_id = f"{job_id}#r{len(op_ids)}-{secrets.token_hex(3)}"
        kaspi_api_import_task.apply_async(
            (user_id, items, retry_import_id), queue="kaspi_api"
        )
        for op in retryable:
            if op.id in set(op_ids):
                op.status = "pending"
                op.attempts = (op.attempts or 0) + 1
                op.error = None
        session.commit()
        export_quota.consume_quota(user_id, "kaspi", products_for_quota)

    return {
        "job_id": job_id,
        "retried": len(op_ids),
        "exhausted": len(exhausted),
        "retry_import": retry_import_id,
    }


def rollback(user_id: int, job_id: str) -> dict:
    """Rollback созданных карточек: метода удаления в API НЕТ (гайд §8) —
    статус rolled_back + инструкция ручной деактивации + аудит-цепочка."""
    job = load_job(job_id)
    if job is None:
        raise AppException(message="Задача не найдена", status_code=404, error_code="NOT_FOUND")
    assert_job_owner(job, user_id)

    with SessionLocal() as session:
        ops = (
            session.query(KaspiWriteOp)
            .filter(KaspiWriteOp.user_id == user_id, KaspiWriteOp.job_id == job_id)
            .all()
        )
        now = utcnow()
        rolled, instructions = [], []
        for op in ops:
            if op.status in ("ok", "failed", "pending"):
                op.status = "rolled_back"
                op.rolled_back_at = now
                rolled.append(op.sku)
                instructions.append(
                    {
                        "sku": op.sku,
                        "instruction": ROLLBACK_INSTRUCTION.format(sku=op.sku, job_id=job_id),
                    }
                )
        session.commit()

    if rolled:
        job["status"] = "rolled_back"
        _save_job(job)
        from services import funnel

        funnel.emit("kaspi_write_rollback", user_id=user_id, props={"ops": len(rolled)})

    return {
        "job_id": job_id,
        "rolled_back": len(rolled),
        "barcode_note": ROLLBACK_BARCODE_NOTE,
        "instructions": instructions,
        "honest_note": (
            "Kaspi API не даёт удалить карточку — деактивация вручную в кабинете "
            "(инструкции выше). Статус операции и история сохранены в аудите."
        ),
    }


def list_ops(user_id: int, skip: int = 0, limit: int = 50) -> dict:
    """Ledger пользователя (ownership: только свои операции)."""
    with SessionLocal() as session:
        query = (
            session.query(KaspiWriteOp)
            .filter(KaspiWriteOp.user_id == user_id)
            .order_by(KaspiWriteOp.id.desc())
        )
        total = query.count()
        ops = query.offset(skip).limit(min(limit, 200)).all()
        return {
            "total": total,
            "items": [
                {
                    "id": op.id,
                    "job_id": op.job_id,
                    "product_id": op.product_id,
                    "sku": op.sku,
                    "barcode": op.barcode,
                    "status": op.status,
                    "attempts": op.attempts,
                    "import_code": op.import_code,
                    "import_state": op.import_state,
                    "error": op.error,
                    "confirmed_guards": op.confirmed_guards or [],
                    "rolled_back_at": op.rolled_back_at.isoformat() if op.rolled_back_at else None,
                    "created_at": op.created_at.isoformat() if op.created_at else None,
                    "updated_at": op.updated_at.isoformat() if op.updated_at else None,
                }
                for op in ops
            ],
        }


def purge_old_ops() -> int:
    """Ретеншн аудита: ТЕРМИНАЛЬНЫЕ операции старше 180 дней удаляются.

    152-ФЗ баланс: аудит нужен для разбора инцидентов, вечное хранение —
    не нужно. Коммит 15.1 (F1): незавершённые операции (pending/failed)
    не удаляются НИКОГДА — иначе теряем retry-цепочку и доказательство
    «что было с незавершённой отправкой» (модерация Kaspi до 3 раб. дней:
    операция легко живёт дольше 180 дней и после purge обязана быть
    доступной для retry и разбора). Терминальные статусы — ok/skipped/
    blocked/rolled_back: по ним все решения уже зафиксированы.
    """
    cutoff = utcnow() - timedelta(days=OP_RETENTION_DAYS)
    with SessionLocal() as session:
        removed = (
            session.query(KaspiWriteOp)
            .filter(
                KaspiWriteOp.created_at < cutoff,
                KaspiWriteOp.status.in_(TERMINAL_OP_STATUSES),
            )
            .delete(synchronize_session=False)
        )
        session.commit()
    if removed:
        logger.info(
            "kaspi_write: purge_old_ops удалил %d терминальных операций (ретеншн %d дн.)",
            removed,
            OP_RETENTION_DAYS,
        )
    return removed
