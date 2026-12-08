"""Файловая полоса Kaspi (Коммит 11): прайс-лист и привязка карточек.

Честная рамка (по снапшоту гида docs/kaspi-api.md):
  - API Магазина Kaspi НЕ имеет методов цен/остатков (§5) — только
    прайс-лист: Excel (PP1–PP5, обновление ~15 минут) или XML
    kaspiShopping (автозагрузка каждые 60 минут);
  - прайс-лист ОБНОВЛЯЕТ существующие карточки продавца: новые карточки
    создаются в кабинете (ZIP-шаблоны, проверка до 3 рабочих дней, §6) —
    API-создание появится в Коммите 12/13, здесь честно говорим об этом;
  - товары, ранее загруженные, но отсутствующие в прайс-листе, СНЯЛИСЬ
    с продажи (§5.2) — delist-guard: частичный файл требует явного
    подтверждения или merge полного каталога;
  - Excel-прайс-лист недоступен при >5 складах или ценах/сроках предзаказа
    по городам (§5.1) — тогда файл только XML.

Слои (ТЗ H4): вся логика — здесь; routers/kaspi.py — только HTTP-обвязка.

Матчинг (анти-дубли, гайд §6/§7.2): наш товар сопоставляется со снапшотом
каталога продавца (Excel-прайс-лист из кабинета): точное совпадение SKU
или токенный скоринг model+brand; пороги auto/review — из конфига
(KASPI_MATCH_AUTO_THRESHOLD / KASPI_MATCH_REVIEW_THRESHOLD).

Штрихкоды: services/barcode.py (8–14 символов НКТ, GS1-контрольная цифра).
Отображение статусов НКТ (для Коммитов 12/13): NKT_STATUS_MAP.

Квота: export_quota, платформа 'kaspi' (KASPI_FREE_SKU_PER_MONTH=50,
дедуп по парам товар+платформа, списание после успешной генерации).

Джобы: Redis (kaspi:job:{id}, TTL 24 ч) — как сессии конструктора;
файлы: {media_dir}/kaspi/, чистка по TTL при каждой генерации.
"""

import json
import logging
import re
import secrets
import time
from decimal import ROUND_HALF_UP
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.exceptions import AppException
from core.redis_client import redis_client
from core.time import utcnow
from database.models import KaspiCatalogItem, Product
from parsers.tables import open_safe_workbook
from services import barcode as barcode_service
from services import export_quota
from services.xlsx_safe import safe_append

logger = logging.getLogger(__name__)

# ==================== Форматы (гайд §5) ====================

# Excel-прайс-лист: заголовки менять нельзя (§5.1), все 5 PP-столбцов
# обязательны, лишние склады — пустыми
EXCEL_COLUMNS = ("SKU", "model", "brand", "price", "PP1", "PP2", "PP3", "PP4", "PP5", "preorder")
PP_COLUMNS = ("PP1", "PP2", "PP3", "PP4", "PP5")
NO_BRAND = "Без бренда"  # §5.1: «Без бренда» — если не нужно разрешение на торговлю

# Excel недоступен при >5 складах или ценах/сроках предзаказа по городам (§5.1)
MAX_EXCEL_WAREHOUSES = 5
MAX_PREORDER_DAYS = 30
# offer@sku (§5.2): цифры и латиница, макс 20 символов, уникален
SKU_MAX_LEN = 20
_SKU_RE = re.compile(r"^[0-9A-Za-z]+$")

MAX_JOB_PRODUCTS = 200
MAX_WAREHOUSES = 20
MAX_STOCK = 1_000_000
MAX_CATALOG_ROWS = 10_000
MAX_CATALOG_FILE_BYTES = 5 * 1024 * 1024
JOB_TTL_SEC = 24 * 3600
FILES_TTL_SEC = 24 * 3600
MAX_DELIST_SAMPLE = 10
MAX_SEARCHKEYS_ROWS = 1000

# Коды городов для cityprice@cityId (§5.3 — честный топ-20 из гида;
# полный список — по ссылке из гида, в кабинете)
CITY_CODES = {
    "Актау": "471010000",
    "Актобе": "151010000",
    "Алматы": "750000000",
    "Астана": "710000000",
    "Атырау": "231010000",
    "Жезказган": "351810000",
    "Караганда": "351010000",
    "Кокшетау": "111010000",
    "Конаев": "191610000",
    "Костанай": "391010000",
    "Кызылорда": "431010000",
    "Павлодар": "551010000",
    "Петропавловск": "591010000",
    "Семей": "632810000",
    "Талдыкорган": "191010000",
    "Тараз": "311010000",
    "Туркестан": "512610000",
    "Уральск": "271010000",
    "Усть-Каменогорск": "631010000",
    "Шымкент": "511010000",
}

# ==================== НКТ: статусы привязки штрихкодов (гайд §4) ====================
# Используются Коммитами 12/13 (attach_barcode); в файловой полосе по ним
# размечается локальная валидация (INCORRECT_BARCODE-аналог из barcode.py).

NKT_STATUS_MAP = {
    "OK": {"level": "ok", "hint": "Штрихкод привязан к карточке"},
    "ALREADY_ADDED": {"level": "ok", "hint": "Штрихкод уже привязан к этой карточке"},
    "FOUND_MULTIPLE": {
        "level": "warn",
        "hint": "К штрихкоду привязано несколько товаров НКТ — карточку выбирают вручную",
    },
    "INCORRECT_BARCODE": {
        "level": "error",
        "hint": "Штрихкод вне диапазона 8–14 символов — НКТ его не примет",
    },
    "EMPTY_MASTER_SKU": {"level": "error", "hint": "Неверный код товара (masterSku)"},
    "NOT_FOUND": {
        "level": "warn",
        "hint": "Штрихкода нет в НКТ — будет присвоен временный код",
    },
    "MASTER_SKU_NOT_FOUND": {
        "level": "error",
        "hint": "Код товара не найден в каталоге продавца Kaspi",
    },
    "NON_UNIQUE_MASTER_SKU": {
        "level": "error",
        "hint": "Отправлен неуникальный код товара",
    },
}
NKT_STATUSES = frozenset(NKT_STATUS_MAP)


class KaspiLaneError(AppException):
    """Некорректные данные файловой полосы (400 KASPI_LANE_ERROR)."""

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message=message, status_code=400, error_code="KASPI_LANE_ERROR", details=details)


class KaspiDelistGuardError(AppException):
    """Delist-guard: частичный прайс-лист без явного подтверждения (409).

    Гайд §5.2: товары, ранее загруженные, но отсутствующие в прайс-листе,
    снимаются с продажи. Подтверждение — либо флаг
    require_full_catalog_confirm («понимаю и подтверждаю»), либо
    full_catalog=True (merge со снапшотом каталога — файл полный).
    """

    def __init__(self, would_delist: int, snapshot_total: int, sample: list[str]):
        super().__init__(
            message=(
                f"Частичный прайс-лист: {would_delist} из {snapshot_total} товаров вашего "
                "каталога Kaspi не попадут в файл и будут сняты с продажи. Подтвердите "
                "осознанно (require_full_catalog_confirm) или соберите полный каталог "
                "(full_catalog=true — недостающие товары войдут в файл с текущими ценами)"
            ),
            status_code=409,
            error_code="KASPI_DELIST_GUARD",
            details={
                "would_delist": would_delist,
                "snapshot_total": snapshot_total,
                "sample_skus": sample,
            },
        )


# ==================== SKU (§5.2) ====================


def validate_sku(sku: str | None) -> dict:
    """Артикул прайс-листа: цифры и латиница, до 20 символов."""
    value = (sku or "").strip()
    if not value:
        return {"valid": False, "value": "", "reason": "Артикул (SKU) не указан"}
    if len(value) > SKU_MAX_LEN:
        return {
            "valid": False,
            "value": value,
            "reason": f"SKU длиннее {SKU_MAX_LEN} символов — Kaspi не примет",
        }
    if not _SKU_RE.match(value):
        return {
            "valid": False,
            "value": value,
            "reason": "SKU может содержать только цифры и латиницу (требование Kaspi)",
        }
    return {"valid": True, "value": value, "reason": ""}


# ==================== Матчинг: наш товар ↔ карточка снапшота ====================

_TOKEN_RE = re.compile(r"[^0-9a-zа-яё]+")


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.split((text or "").lower()) if len(t) >= 2}


def match_score(product: Product, item: dict) -> float:
    """Скор совпадения товара и карточки снапшота: 0..1.

    Точное совпадение SKU — 1.0 (авто-привязка без вопросов). Иначе —
    взвешенный Жаккар токенов «name+brand» ↔ «model+brand» с бонусом
    за совпадающий бренд. Пороги: auto/review — в конфиге.
    """
    if product.sku and item.get("sku") and product.sku.strip() == str(item["sku"]).strip():
        return 1.0

    a = _tokens(f"{product.name or ''} {product.brand or ''}")
    b = _tokens(f"{item.get('model') or ''} {item.get('brand') or ''}")
    if not a or not b:
        return 0.0
    score = len(a & b) / len(a | b)
    p_brand = (product.brand or "").strip().lower()
    i_brand = (item.get("brand") or "").strip().lower()
    if p_brand and i_brand and p_brand == i_brand:
        score = min(1.0, score + 0.15)
    return round(score, 3)


def decision_for_score(score: float) -> str | None:
    """"auto" | "review" | None — по порогам из конфига."""
    if score >= settings.KASPI_MATCH_AUTO_THRESHOLD:
        return "auto"
    if score >= settings.KASPI_MATCH_REVIEW_THRESHOLD:
        return "review"
    return None


async def _load_products(db: AsyncSession, user_id: int, product_ids: list[int]) -> list[Product]:
    """Товары пользователя по id (IDOR: фильтр user_id, порядок сохраняем)."""
    if not product_ids:
        return []
    rows = (
        await db.execute(
            select(Product).where(Product.user_id == user_id, Product.id.in_(product_ids))
        )
    ).scalars().all()
    by_id = {p.id: p for p in rows}
    return [by_id[i] for i in product_ids if i in by_id]


async def _catalog_items(db: AsyncSession, user_id: int) -> list[dict]:
    rows = (
        await db.execute(
            select(KaspiCatalogItem)
            .where(KaspiCatalogItem.user_id == user_id)
            .order_by(KaspiCatalogItem.sku)
        )
    ).scalars().all()
    return [
        {
            "sku": r.sku,
            "model": r.model or "",
            "brand": r.brand or "",
            "price": r.price,
            "pp": dict(r.pp or {}),
            "preorder": r.preorder,
        }
        for r in rows
    ]


async def match_products(db: AsyncSession, user_id: int, product_ids: list[int]) -> list[dict]:
    """Матчинг выбранных товаров к снапшоту каталога Kaspi.

    На каждый товар: штрихкод (НКТ-валидация) + лучший кандидат снапшота
    (score + decision auto/review/None). Потребуется для очереди прайс-листа:
    карточки с decision auto/review обновляются по SKU снапшота.
    """
    products = await _load_products(db, user_id, product_ids)
    items = await _catalog_items(db, user_id)

    result = []
    for p in products:
        best, best_score = None, 0.0
        for item in items:
            s = match_score(p, item)
            if s > best_score:
                best, best_score = item, s
        result.append(
            {
                "product_id": p.id,
                "name": p.name,
                "sku": p.sku,
                "brand": p.brand,
                "price": float(p.price) if p.price is not None else None,
                "stock": p.stock,
                "barcode": barcode_service.validate_barcode(p.barcode),
                "match": (
                    {
                        "sku": best["sku"],
                        "model": best["model"],
                        "brand": best["brand"],
                        "score": best_score,
                        "decision": decision_for_score(best_score),
                    }
                    if best
                    else None
                ),
            }
        )
    return result


# ==================== Снапшот каталога (upload/replace) ====================


def parse_catalog_xlsx(content: bytes) -> list[dict]:
    """Разбор Excel-прайс-листа, выгруженного из кабинета Kaspi.

    Ожидаем колонки §5.1 (SKU/model/brand/price/PP1–PP5/preorder);
    обязательна хотя бы SKU, остальные — как есть. Значения PP — остаток
    (число) или yes/no; preorder — дни (≤30). Лимит строк — 10 000.
    """
    if len(content) > MAX_CATALOG_FILE_BYTES:
        raise KaspiLaneError(
            f"Файл больше {MAX_CATALOG_FILE_BYTES // (1024 * 1024)} МБ — "
            "прайс-лист Kaspi столько весить не должен"
        )

    try:
        wb = open_safe_workbook(content)
    except ValueError as e:  # zip-бомба/битый архив — уже человекочитаемо
        raise KaspiLaneError(str(e)) from e

    ws = wb.worksheets[0] if wb.worksheets else None
    if ws is None:
        raise KaspiLaneError("В файле нет листов")

    rows_iter = ws.iter_rows(values_only=True)
    header = None
    col_idx: dict[str, int] = {}
    for row in rows_iter:
        cells = [str(c).strip() if c is not None else "" for c in row]
        col_idx = {name: i for i, name in enumerate(cells) if name}
        if "SKU" in col_idx:
            header = cells
            break
    if header is None:
        raise KaspiLaneError(
            "Не найдена строка заголовков: ожидаем колонки прайс-листа Kaspi "
            "(SKU, model, brand, price, PP1–PP5, preorder) — скачайте файл в кабинете: "
            "Управление товарами → Прайс-лист → Скачать в Excel"
        )

    def _int(value, field: str):
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            raise KaspiLaneError(f"Колонка {field}: ожидалось число")
        try:
            return int(round(float(value)))
        except (TypeError, ValueError) as e:
            raise KaspiLaneError(f"Колонка {field}: «{value}» — не число") from e

    parsed: list[dict] = []
    for row in rows_iter:
        if len(parsed) >= MAX_CATALOG_ROWS:
            raise KaspiLaneError(f"Больше {MAX_CATALOG_ROWS} строк — файл не похож на прайс-лист")
        sku = str(row[col_idx["SKU"]]).strip() if col_idx["SKU"] < len(row) and row[col_idx["SKU"]] else ""
        if not sku:
            continue  # пустые строки хвоста — пропускаем

        item = {"sku": sku[:64]}
        for field in ("model", "brand"):
            i = col_idx.get(field)
            item[field] = str(row[i]).strip()[:512] if i is not None and i < len(row) and row[i] else ""
        item["price"] = _int(row[col_idx["price"]] if "price" in col_idx and col_idx["price"] < len(row) else None, "price")
        pp = {}
        for col in PP_COLUMNS:
            i = col_idx.get(col)
            raw = row[i] if i is not None and i < len(row) else None
            if raw is None or raw == "":
                continue
            if isinstance(raw, str) and raw.strip().lower() in ("yes", "no"):
                pp[col] = raw.strip().lower()
            else:
                stock = _int(raw, col)
                if stock is not None and stock < 0:
                    raise KaspiLaneError(f"Колонка {col}: остаток не может быть отрицательным ({stock})")
                pp[col] = stock
        item["pp"] = pp
        preorder = _int(row[col_idx["preorder"]] if "preorder" in col_idx and col_idx["preorder"] < len(row) else None, "preorder")
        if preorder is not None and not (0 <= preorder <= MAX_PREORDER_DAYS):
            raise KaspiLaneError(f"preorder «{preorder}» вне диапазона 0–{MAX_PREORDER_DAYS} дней")
        item["preorder"] = preorder
        parsed.append(item)

    if not parsed:
        raise KaspiLaneError("В файле нет ни одной строки с SKU — снапшот пуст")
    return parsed


async def replace_catalog(db: AsyncSession, user_id: int, rows: list[dict]) -> dict:
    """Снапшот каталога: одна актуальная версия — upload заменяет целиком."""
    await db.execute(sa_delete(KaspiCatalogItem).where(KaspiCatalogItem.user_id == user_id))
    now = utcnow()
    for r in rows:
        db.add(
            KaspiCatalogItem(
                user_id=user_id,
                sku=r["sku"],
                model=r.get("model", ""),
                brand=r.get("brand", ""),
                price=r.get("price"),
                pp=r.get("pp") or {},
                preorder=r.get("preorder"),
                uploaded_at=now,
            )
        )
    await db.commit()
    warehouses = sorted({k for r in rows for k in (r.get("pp") or {})})
    return {"items": len(rows), "warehouses": warehouses, "uploaded_at": now.isoformat()}


async def get_catalog(db: AsyncSession, user_id: int, limit: int = 500) -> dict:
    items = await _catalog_items(db, user_id)
    return {
        "count": len(items),
        "items": items[:limit],
        "warehouses": sorted({k for r in items for k in (r.get("pp") or {})}),
    }


# ==================== Джобы (Redis, TTL 24 ч — как сессии конструктора) ====================


def _validate_warehouses(warehouses: list[dict]) -> list[dict]:
    if not isinstance(warehouses, list) or not (1 <= len(warehouses) <= MAX_WAREHOUSES):
        raise KaspiLaneError(f"Склады: список из 1–{MAX_WAREHOUSES} записей {{store_id, stock}}")
    seen: set[str] = set()
    clean = []
    for w in warehouses:
        store_id = str((w or {}).get("store_id", "")).strip()
        stock = (w or {}).get("stock")
        if not store_id or len(store_id) > 64 or any(ord(c) < 32 for c in store_id):
            raise KaspiLaneError("store_id: непустая строка до 64 печатных символов (код склада из кабинета)")
        if store_id in seen:
            raise KaspiLaneError(f"Склад {store_id} указан дважды")
        seen.add(store_id)
        try:
            stock_i = int(stock) if stock is not None else 0
        except (TypeError, ValueError) as e:
            raise KaspiLaneError(f"Остаток склада {store_id}: не число") from e
        if not (0 <= stock_i <= MAX_STOCK):
            raise KaspiLaneError(f"Остаток склада {store_id}: 0–{MAX_STOCK}")
        clean.append({"store_id": store_id, "stock": stock_i})
    return clean


def create_job(user_id: int, product_ids: list[int], warehouses: list[dict], options: dict | None = None) -> dict:
    options = options or {}
    preorder = options.get("preorder_days")
    if preorder is not None:
        try:
            preorder = int(preorder)
        except (TypeError, ValueError) as e:
            raise KaspiLaneError("preorder_days: целое 0–30") from e
        if not (0 <= preorder <= MAX_PREORDER_DAYS):
            raise KaspiLaneError(f"preorder_days: 0–{MAX_PREORDER_DAYS} дней (гайд Kaspi)")

    job = {
        "job_id": secrets.token_urlsafe(12),
        "user_id": user_id,
        "product_ids": [int(i) for i in product_ids],
        "warehouses": _validate_warehouses(warehouses),
        "preorder_days": preorder,
        "company": str(options.get("company") or "")[:256],
        "merchantid": str(options.get("merchantid") or "")[:64],
        "created_at": time.time(),
        "status": "queued",
    }
    _save_job(job)
    return job


def _save_job(job: dict) -> None:
    try:
        redis_client.set(f"kaspi:job:{job['job_id']}", json.dumps(job, ensure_ascii=False), ex=JOB_TTL_SEC)
    except Exception as e:  # pragma: no cover — Redis недоступен
        raise AppException(
            "Хранилище задач недоступно — попробуйте ещё раз через минуту",
            status_code=503,
            error_code="KASPI_STORE_UNAVAILABLE",
        ) from e


def load_job(job_id: str) -> dict | None:
    try:
        raw = redis_client.get(f"kaspi:job:{job_id}")
    except Exception as e:  # pragma: no cover
        raise AppException(
            "Хранилище задач недоступно — попробуйте ещё раз через минуту",
            status_code=503,
            error_code="KASPI_STORE_UNAVAILABLE",
        ) from e
    return json.loads(raw) if raw else None


def assert_job_owner(job: dict, user_id: int) -> None:
    """IDOR: чужая джоба неотличима от несуществующей — 404."""
    if job.get("user_id") != user_id:
        raise AppException("Задача не найдена", status_code=404, error_code="NOT_FOUND")


# ==================== Строки прайс-листа, delist, merge ====================


def resolve_bindings(products: list[Product], catalog_items: list[dict]) -> dict[int, str | None]:
    """product_id → SKU снапшота для решений auto/review (иначе None).

    Считается на предпросмотре и на подтверждении из свежих данных БД —
    снапшот мог обновиться между постановкой в очередь и подтверждением.
    """
    bindings: dict[int, str | None] = {}
    for p in products:
        best, best_score = None, 0.0
        for item in catalog_items:
            s = match_score(p, item)
            if s > best_score:
                best, best_score = item, s
        bindings[p.id] = (
            str(best["sku"]) if best and decision_for_score(best_score) in ("auto", "review") else None
        )
    return bindings


def build_rows(products: list[Product], job: dict, bindings: dict[int, str | None] | None = None) -> dict:
    """Строки прайс-листа из товаров джобы + список «нужна карточка».

    Строка (обновление существующей карточки):
      sku   — SKU снапшота (матч auto/review) либо собственный SKU товара
              (тогда в кабинете товар попадёт в «Без привязки» — честно
              помечаем unmatched);
      model/brand — имя товара / бренд («Без бренда» — по гайду §5.1);
      price — целые тенге (округление HALF_UP);
      pp    — остатки по складам (product.stock, иначе дефолт склада);
      preorder — дни предзаказа джобы.
    Товары без валидного SKU/цены — в need_card с причиной (файл их не
    содержит: прайс-лист не создаёт карточки).
    """
    rows: list[dict] = []
    need_card: list[dict] = []
    for p in products:
        price = None
        if p.price is not None:
            try:
                price = int(p.price.to_integral_value(rounding=ROUND_HALF_UP))  # Decimal (MONEY)
            except AttributeError:
                price = int(round(float(p.price)))
        if price is None or price <= 0:
            need_card.append({"product_id": p.id, "name": p.name, "reason": "Нет цены (цена должна быть в тенге, больше нуля)"})
            continue

        sku = validate_sku(p.sku)
        matched_sku = (bindings or {}).get(p.id)
        final_sku = matched_sku or (sku["value"] if sku["valid"] else None)
        if not final_sku:
            need_card.append(
                {
                    "product_id": p.id,
                    "name": p.name,
                    "reason": "Нет SKU: карточку нужно создать в кабинете Kaspi (ZIP-шаблон) — прайс-лист только обновляет цены",
                }
            )
            continue

        stock = p.stock if p.stock is not None and p.stock >= 0 else None
        rows.append(
            {
                "product_id": p.id,
                "sku": final_sku,
                "unmatched": matched_sku is None,
                "model": (p.name or "")[:1024],
                "brand": (p.brand or NO_BRAND)[:256],
                "price": price,
                "stock": stock,
                "preorder": job.get("preorder_days"),
            }
        )
    return {"rows": rows, "need_card": need_card}


def delist_analysis(file_skus: set[str], catalog_items: list[dict]) -> dict:
    """Гайд §5.2: чего нет в файле — снимется с продажи."""
    snapshot_skus = {str(i["sku"]) for i in catalog_items}
    would_delist = sorted(snapshot_skus - file_skus)
    return {
        "snapshot_total": len(snapshot_skus),
        "would_delist": len(would_delist),
        "sample_skus": would_delist[:MAX_DELIST_SAMPLE],
    }


def merge_full_catalog(rows: list[dict], catalog_items: list[dict], job: dict) -> list[dict]:
    """Merge со снапшотом: недостающие карточки — с их текущими ценами.

    Никто не снимается с продажи: строки снапшота сохраняют свои
    price/pp/preorder, остатки берём из снапшота (наш товар их не знает).
    """
    covered = {r["sku"] for r in rows}
    warehouses = job.get("warehouses") or []
    default_stock = next((int(w.get("stock") or 0) for w in warehouses), 0)
    for item in catalog_items:
        sku = str(item["sku"])
        if sku in covered:
            continue
        pp = item.get("pp") or {}
        stock = next(
            (v for v in (pp.get(c) for c in PP_COLUMNS) if isinstance(v, int)),
            default_stock,
        )
        rows.append(
            {
                "product_id": None,
                "sku": sku,
                "unmatched": False,
                "model": (item.get("model") or "")[:1024],
                "brand": (item.get("brand") or NO_BRAND)[:256],
                "price": item.get("price") if item.get("price") and item["price"] > 0 else None,
                "stock": stock,
                "preorder": item.get("preorder"),
            }
        )
    return rows


def excel_available(warehouses: list[dict], city_prices: dict | None = None) -> bool:
    """Excel-прайс-лист недоступен при >5 складах или ценах по городам (§5.1)."""
    if len(warehouses or []) > MAX_EXCEL_WAREHOUSES:
        return False
    return not city_prices


# ==================== Генераторы файлов ====================


def _stock_for(row: dict, wh: dict, idx: int) -> int:
    """Остаток строки на складе: остаток товара, иначе дефолт склада."""
    if row.get("stock") is not None:
        return int(row["stock"])
    return int(wh.get("stock") or 0)


def build_pricelist_xlsx(rows: list[dict], warehouses: list[dict]) -> bytes:
    """Excel-прайс-лист §5.1: заголовки неизменны, все 5 PP-столбцов на месте."""
    from openpyxl import Workbook

    if not excel_available(warehouses):
        raise KaspiLaneError(
            "Excel недоступен: складов больше 5 (или заданы цены по городам) — файл нужно собрать в XML"
        )

    wb = Workbook()
    ws = wb.active
    ws.title = "Прайс-лист"
    # R56 (аудит 08.12): safe_append — model/brand из чужого каталога,
    # formula-injection гвардится (как во всех writer'ах выгрузок)
    safe_append(ws, list(EXCEL_COLUMNS))
    for row in rows:
        pp_cells = []
        for i in range(MAX_EXCEL_WAREHOUSES):
            if i < len(warehouses):
                pp_cells.append(_stock_for(row, warehouses[i], i))
            else:
                pp_cells.append(None)  # лишние склады — пустыми (§5.1)
        preorder = row.get("preorder")
        safe_append(
            ws,
            [
                row["sku"],
                row["model"],
                row.get("brand") or NO_BRAND,  # страховка: пустой бренд → «Без бренда» (§5.1)
                row["price"],
                *pp_cells,
                preorder if preorder else None,  # пусто = без предзаказа
            ],
        )
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


_KASPI_NS = "kaspiShopping"
_XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"


def build_pricelist_xml(
    rows: list[dict],
    warehouses: list[dict],
    company: str = "",
    merchantid: str = "",
    date: str | None = None,
    city_prices: dict[str, dict] | None = None,
) -> bytes:
    """XML-прайс-лист схемы kaspiShopping (§5.2, XSD kaspi.kz/kaspishopping.xsd).

    city_prices (опционально): {city_code: {"markup_pct": int}} — цена по
    городу = базовая цена ± проценты, НДС уже включён (целые тенге).
    """
    ET.register_namespace("", _KASPI_NS)
    ET.register_namespace("xsi", _XSI_NS)
    root = ET.Element(
        f"{{{_KASPI_NS}}}kaspi_catalog",
        {
            "date": date or utcnow().strftime("%Y-%m-%d %H:%M"),
            f"{{{_XSI_NS}}}schemaLocation": f"{_KASPI_NS} http://kaspi.kz/kaspishopping.xsd",
        },
    )
    ET.SubElement(root, f"{{{_KASPI_NS}}}company").text = company or ""
    ET.SubElement(root, f"{{{_KASPI_NS}}}merchantid").text = merchantid or ""
    offers = ET.SubElement(root, f"{{{_KASPI_NS}}}offers")

    for row in rows:
        offer = ET.SubElement(offers, f"{{{_KASPI_NS}}}offer", {"sku": str(row["sku"])})
        ET.SubElement(offer, f"{{{_KASPI_NS}}}model").text = row["model"]
        ET.SubElement(offer, f"{{{_KASPI_NS}}}brand").text = row["brand"]
        availabilities = ET.SubElement(offer, f"{{{_KASPI_NS}}}availabilities")
        preorder = row.get("preorder")
        for wh in warehouses:
            stock = _stock_for(row, wh, 0)
            attrs = {
                "available": "yes" if stock > 0 else "no",
                "storeId": str(wh["store_id"]),
            }
            if preorder:  # атрибут не передаётся, если предзаказа нет (§5.2)
                attrs["preOrder"] = str(preorder)
            attrs["stockCount"] = str(stock)
            ET.SubElement(availabilities, f"{{{_KASPI_NS}}}availability", attrs)

        per_city = None
        if city_prices:
            base = row["price"] or 0
            per_city = {}
            for city_code, conf in city_prices.items():
                markup = int(conf.get("markup_pct") or 0)
                per_city[city_code] = int(base * (100 + markup) / 100)

        if per_city:
            cityprices = ET.SubElement(offer, f"{{{_KASPI_NS}}}cityprices")
            for city_code, price in sorted(per_city.items()):
                cp = ET.SubElement(cityprices, f"{{{_KASPI_NS}}}cityprice", {"cityId": str(city_code)})
                cp.text = str(price)
        else:
            ET.SubElement(offer, f"{{{_KASPI_NS}}}price").text = str(row["price"] or 0)

    body = ET.tostring(root, encoding="unicode")
    return ('<?xml version="1.0" encoding="utf-8"?>\n' + body).encode("utf-8")


def kaspi_files_dir() -> Path:
    d = Path(settings.media_dir) / "kaspi"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cleanup_old_files(ttl_sec: int = FILES_TTL_SEC) -> int:
    """Чистка просроченных файлов (как _cleanup_old_exports в export_tasks)."""
    removed = 0
    try:
        for f in kaspi_files_dir().glob("*"):
            if f.is_file() and time.time() - f.stat().st_mtime > ttl_sec:
                f.unlink(missing_ok=True)
                removed += 1
    except OSError:  # pragma: no cover — чистка не должна ронять генерацию
        logger.warning("kaspi: cleanup_old_files — ошибка удаления, пропускаем", exc_info=True)
    return removed


def generate_file(rows: list[dict], job: dict) -> dict:
    """Сборка файла джобы: формат по правилам §5.1, путь — media/kaspi/."""
    warehouses = job.get("warehouses") or []
    fmt = "xlsx" if excel_available(warehouses) else "xml"
    if fmt == "xlsx":
        content = build_pricelist_xlsx(rows, warehouses)
    else:
        content = build_pricelist_xml(rows, warehouses, job.get("company"), job.get("merchantid"))
    cleanup_old_files()
    path = kaspi_files_dir() / f"{job['job_id']}_kaspi_pricelist.{fmt}"
    path.write_bytes(content)
    return {"format": fmt, "file": path.name, "rows": len(rows)}


# ==================== Search keys (вспомогательный артефакт) ====================


def build_searchkeys_xlsx(products: list[Product]) -> bytes:
    """SKU + поисковый запрос по каждому товару (имя + бренд + категория).

    Наш вспомогательный артефакт для ручной загрузки поисковых запросов в
    кабинете: гайд не фиксирует формат файла запросов — сверяйте колонки
    с шаблоном кабинета перед загрузкой.
    """
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Поисковые запросы"
    safe_append(ws, ["SKU", "Поисковый запрос"])
    count = 0
    for p in products:
        sku = validate_sku(p.sku)
        if not sku["valid"]:
            continue
        parts = [p.name or "", p.brand or "", p.category if p.category and p.category != "Не указана" else ""]
        query = " ".join(x.strip() for x in parts if x and x.strip())
        if not query:
            continue
        safe_append(ws, [sku["value"], query[:512]])
        count += 1
        if count >= MAX_SEARCHKEYS_ROWS:
            break
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ==================== Оркестрация: предпросмотр и подтверждение джобы ====================


async def _job_state(db: AsyncSession, user_id: int, job: dict) -> dict:
    """Общее состояние джобы: строки, «нужна карточка», delist, формат, квота."""
    products = await _load_products(db, user_id, job.get("product_ids") or [])
    catalog_items = await _catalog_items(db, user_id)
    bindings = resolve_bindings(products, catalog_items)
    built = build_rows(products, job, bindings)
    file_skus = {r["sku"] for r in built["rows"]}
    delist = delist_analysis(file_skus, catalog_items)
    warehouses = job.get("warehouses") or []
    return {
        "products_total": len(products),
        "rows": built["rows"],
        "need_card": built["need_card"],
        "delist": delist,
        "catalog_items": catalog_items,
        "excel_available": excel_available(warehouses),
        "format": "xlsx" if excel_available(warehouses) else "xml",
    }


async def job_preview(db: AsyncSession, user_id: int, job: dict) -> dict:
    """Предпросмотр без побочных эффектов: что войдёт в файл и что снимется."""
    state = await _job_state(db, user_id, job)
    rows = state["rows"]
    prev_state = await get_pricelist_state(db, user_id)
    return {
        "job_id": job["job_id"],
        "status": job["status"],
        "created_at": job["created_at"],
        "warehouses": job.get("warehouses") or [],
        "preorder_days": job.get("preorder_days"),
        "products_total": state["products_total"],
        "rows_count": len(rows),
        "rows_sample": [
            {k: r[k] for k in ("sku", "model", "brand", "price", "unmatched")}
            for r in rows[:20]
        ],
        "unmatched_count": sum(1 for r in rows if r.get("unmatched")),
        "need_card": state["need_card"],
        "excel_available": state["excel_available"],
        "format": state["format"],
        "delist": state["delist"],
        "quota": quota_usage(user_id),
        # Коммит 13: дифф против последнего собранного нами файла
        "diff": pricelist_diff(rows, prev_state),
    }


async def confirm_job(
    db: AsyncSession,
    user_id: int,
    job: dict,
    require_full_catalog_confirm: bool = False,
    full_catalog: bool = False,
) -> dict:
    """Подтверждение: delist-guard → (merge) → квота → генерация → списание.

    Порядок важен: квота проверяется ДО генерации и списывается ПОСЛЕ
    успешной записи файла (ошибка генерации не съедает лимит — контракт
    export_quota). Delist-guard — до всего остального: частичный файл
    без явного подтверждения не собираем вовсе.
    """
    state = await _job_state(db, user_id, job)
    rows = state["rows"]
    if not rows:
        raise KaspiLaneError(
            "Нет товаров для прайс-листа: у выбранных товаров нет цены или SKU. "
            "Прайс-лист обновляет существующие карточки — новые создаются в кабинете Kaspi"
        )

    delist = state["delist"]
    if delist["would_delist"] > 0 and not (require_full_catalog_confirm or full_catalog):
        raise KaspiDelistGuardError(delist["would_delist"], delist["snapshot_total"], delist["sample_skus"])

    if full_catalog and delist["snapshot_total"] > 0:
        rows = merge_full_catalog(rows, state["catalog_items"], job)

    # Квота — по нашим товарам в файле (merge со снапшотом — механизм
    # защиты, карточки снапшота лимит не тратят)
    quota_products = [{"id": r["product_id"]} for r in rows if r.get("product_id")]
    export_quota.check_quota(user_id, "kaspi", quota_products)

    generated = generate_file(rows, job)

    consumed = export_quota.consume_quota(user_id, "kaspi", quota_products)
    job.update(status="confirmed", file=generated["file"], format=generated["format"], confirmed_at=time.time())
    _save_job(job)

    # Коммит 13: дифф считаем ДО записи нового состояния (иначе diff
    # всегда пустой), затем фиксируем «последний собранный нами файл»
    prev_state = await get_pricelist_state(db, user_id)
    diff_vs_previous = pricelist_diff(rows, prev_state)
    await record_pricelist_state(db, user_id, rows)

    file_skus = {r["sku"] for r in rows}
    after = delist_analysis(file_skus, state["catalog_items"])
    return {
        "job_id": job["job_id"],
        "status": "confirmed",
        "format": generated["format"],
        "file": generated["file"],
        "rows": generated["rows"],
        "delist_after": after["would_delist"],
        "download_url": f"/api/kaspi/pricelist/{job['job_id']}/download",
        "quota": quota_usage(user_id),
        "consumed": consumed,
        "diff": diff_vs_previous,
        "upload_instruction": (
            "Загрузите файл в кабинете: Управление товарами → Прайс-лист → "
            "«Загрузить прайс-лист» (обновление ~15 минут). Для автоматической "
            "загрузки используйте авто-feed (обновление каждые 60 минут)."
        ),
    }


# ==================== Квота (export_quota, платформа 'kaspi') ====================


def quota_usage(user_id: int) -> dict:
    return export_quota.get_quota_usage(user_id, "kaspi")


# ==================== Дифф против последнего собранного нами файла (Коммит 13) ====================


def pricelist_diff(rows: list[dict], state_rows: list[dict]) -> dict:
    """Дифф нового прайс-листа против последнего СОБРАННОГО НАМИ файла.

    state_rows — kaspi_pricelist_state.rows ([{sku, price, product_id}]).
    Показываем: что добавится, что сменит цену (old→new), что не войдёт
    (= delist по §5.2 — их уже считает delist_analysis, здесь дублируем
    только «исчезающие из НАШИХ файлов» для наглядности таблицы).
    """
    old_by_sku = {str(r.get("sku")): r.get("price") for r in state_rows or []}
    new_by_sku = {str(r.get("sku")): r.get("price") for r in rows or []}

    added = sorted(set(new_by_sku) - set(old_by_sku))
    changed = [
        {"sku": sku, "old": old_by_sku[sku], "new": new_by_sku[sku]}
        for sku in sorted(set(new_by_sku) & set(old_by_sku))
        if old_by_sku[sku] != new_by_sku[sku]
    ]
    removed = sorted(set(old_by_sku) - set(new_by_sku))
    return {
        "added": added,
        "added_count": len(added),
        "changed": changed,
        "changed_count": len(changed),
        "unchanged_count": sum(
            1
            for sku in set(new_by_sku) & set(old_by_sku)
            if old_by_sku[sku] == new_by_sku[sku]
        ),
        "removed_from_our_files": removed,
        "has_previous_file": bool(old_by_sku),
    }


async def get_pricelist_state(db: AsyncSession, user_id: int) -> list[dict]:
    from database.models import KaspiPricelistState

    row = (
        await db.execute(
            select(KaspiPricelistState).where(KaspiPricelistState.user_id == user_id)
        )
    ).scalar_one_or_none()
    return (row.rows if row else []) or []


async def record_pricelist_state(db: AsyncSession, user_id: int, rows: list[dict]) -> None:
    """Зафиксировать «последний собранный нами файл» (база диффа)."""
    from database.models import KaspiPricelistState

    payload = [
        {"sku": r["sku"], "price": r.get("price"), "product_id": r.get("product_id")}
        for r in rows
    ]
    row = (
        await db.execute(
            select(KaspiPricelistState).where(KaspiPricelistState.user_id == user_id)
        )
    ).scalar_one_or_none()
    if row is None:
        db.add(KaspiPricelistState(user_id=user_id, rows=payload))
    else:
        row.rows = payload
    await db.commit()
