"""Конструктор карточки товара (Коммит 16): spec-driven формы, карточки,
валидация и мост к существующему экспорту.

Продукт: пользователь выбирает маркетплейс и категорию → сайт строит форму
из спецификаций площадки (platform_category_specs) → карточка сохраняется
как обычный товар (source='manual', status='draft') со спец-словарём
в колонке products.constructor → валидация → выгрузка официального
шаблона через СУЩЕСТВУЮЩИЙ контур экспорта (квота, formula-guard,
macro-integrity Uzum).

Переиспользуются только существующие движки (принцип проекта, как у
публичного превью Коммита 2):
  - services/export_validator.validate_products — валидация карточек;
  - services/spec_validator.validate_product_by_spec — атрибуты по спеку;
  - services/xlsx_generator (generate_export) + routers/export/_queries —
    сборка файла (квота export_quota, макро-гейт Uzum — внутри);
  - services/funnel — события воронки;
  - core/rate_limit.get_user_identifier / лимитер SlowAPI.

Площадки конструктора: ozon, wildberries, yandex (формы из спеков),
uzum (форма из структуры официального .xlsm-шаблона, флаг UZUM_ENABLED).
Kaspi.kz — цель отключена до релиза прямой выгрузки (Коммит 11): показываем
в списке с enabled=False и честным тултипом, операции — 404.

Отклонение от черновика ТЗ (п. «структура constructor»): вместо
{platform: {…}} колонка хранит ПЛОСКИЙ словарь
  {platform, category_code, category_name, attributes, attr_names, overrides}
— карточка конструктора создаётся ПОД конкретную площадку (эндпоинт
экспорта принимает {ids, platform} и сверяет платформу карточки),
мультиплатформенные переопределения останутся полем overrides на будущее.
"""

import json
import logging
import re
import secrets
import time
from typing import Any

import redis
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.exceptions import AppException
from core.platforms import PLATFORM_CONFIG
from core.redis_client import redis_client
from core.time import utcnow
from database.models import Product, ProductAttribute
from services.export_validator import VALIDATION_RULES, validate_product

logger = logging.getLogger(__name__)

# ==================== Площадки конструктора ====================

CONSTRUCTOR_PLATFORMS = ("ozon", "wildberries", "yandex", "uzum")

# Kaspi до Коммита 11: видим в списке, операции запрещены (честный тултип)
KASPI_PLACEHOLDER = {
    "id": "kaspi",
    "name": "Kaspi.kz",
    "enabled": False,
    "reason": "Прямая выгрузка в Kaspi появится после релиза интеграции — "
    "пока конструктор готовит карточки для остальных площадок",
}

# Лимиты карточек и сессий (ТЗ Коммита 16)
MAX_CARDS_ANON = 3            # карточек в анонимной сессии
SESSIONS_PER_DAY_PER_IP = 5   # новых сессий в сутки с одного IP
CONSTRUCTOR_TTL_HOURS = 24    # время жизни анонимной сессии
MAX_ATTRIBUTES = 100          # атрибутов в карточке
MAX_ATTR_KEY_LEN = 128
MAX_ATTR_VALUE_LEN = 2000
MAX_CARD_JSON_BYTES = 64 * 1024   # сессия целиком (3 карточки + метаданные)
MAX_PHOTOS = 15
MAX_PHOTO_URL_LEN = 2048
MAX_CATEGORIES_RESULT = 50
MAX_CARDS_PER_REQUEST = 100   # validate/export за один запрос
# Словари атрибутов в форме: Ozon «Цвет» — сотни значений, отдаём целиком,
# но сверх потолка помечаем truncated (фронт показывает подсказку)
MAX_VALUES_IN_FORM = 2000


def constructor_platforms() -> list[dict]:
    """Список площадок для селектора конструктора (Kaspi — disabled)."""
    result = []
    for p in CONSTRUCTOR_PLATFORMS:
        cfg = PLATFORM_CONFIG.get(p) or {}
        result.append({"id": p, "name": cfg.get("name", p), "enabled": True})
    # uzum под фича-флагом (как в публичном конфиге Коммита 10)
    for entry in result:
        if entry["id"] == "uzum" and not settings.UZUM_ENABLED:
            entry["enabled"] = False
            entry["reason"] = "Выгрузка Uzum временно отключена настройкой сервиса"
    result.append(dict(KASPI_PLACEHOLDER))
    return result


def guard_platform(platform: str) -> None:
    """Площадка доступна конструктору? Kaspi/неизвестная — 404 с текстом."""
    if platform == "kaspi":
        raise HTTPException(status_code=404, detail=KASPI_PLACEHOLDER["reason"])
    if platform == "uzum" and not settings.UZUM_ENABLED:
        raise HTTPException(status_code=404, detail="Платформа 'uzum' временно недоступна")
    if platform not in CONSTRUCTOR_PLATFORMS:
        raise HTTPException(
            status_code=404,
            detail=f"Платформа '{platform}' не поддерживается конструктором. "
            f"Доступны: {', '.join(CONSTRUCTOR_PLATFORMS)}",
        )


# ==================== Канонические поля формы ====================

_VAT_VALUES = ["none", "10", "22"]

# Спец-подсказки UZ-полей: генератор подставит русский текст (реестр
# отклонений №3, Коммит 10.1) — в форме честно помечаем «необязательно».
_UZUM_FALLBACK_HINT = (
    "Необязательно: без узбекского текста в шаблон подставится русский "
    "(в отчёте выгрузки будет пометка «переведите»)"
)


def _rules(platform: str) -> dict:
    return VALIDATION_RULES.get(platform, VALIDATION_RULES["ozon"])


def _canonical_fields(platform: str) -> list[dict]:
    """Канонические поля карточки (колонки Product) — единые для площадок,
    с обязательностью/лимитами по требованиям шаблона конкретной площадки."""
    r = _rules(platform)
    is_uzum = platform == "uzum"
    fields = [
        {
            "code": "name",
            "label": "Название товара (RU)" if is_uzum else "Название товара",
            "type": "string",
            "mandatory": True,
            "maxlen": r["name_max"],
            "group": "basic",
        },
        {
            "code": "price",
            "label": "Цена продажи (сум)" if is_uzum else "Цена, ₽",
            "type": "number",
            "mandatory": True,
            "group": "basic",
        },
        {
            "code": "sku",
            "label": "Артикул продавца (SKU)",
            "type": "string",
            "maxlen": 100,
            "group": "basic",
        },
        {
            "code": "brand",
            "label": "Бренд",
            "type": "string",
            "maxlen": 256,
            "mandatory": is_uzum,
            "hint": "Указан «Отсутствует бренд» будет подставлен автоматически"
            if is_uzum
            else None,
            "group": "basic",
        },
        {
            "code": "description",
            "label": "Описание товара (RU)" if is_uzum else "Описание",
            "type": "string",
            "mandatory": True,
            "maxlen": r["desc_max"],
            "group": "basic",
        },
        {
            "code": "photos",
            "label": "Ссылки на фото",
            "type": "multi",
            "mandatory": True,
            "max_count": r["photos_max"],
            "item": "url",
            "hint": "По одной ссылке на строку; первое фото — главное",
            "group": "basic",
        },
        {
            "code": "barcode",
            "label": "Штрихкод",
            "type": "string",
            "maxlen": 32,
            "group": "logistics",
        },
    ]
    if not is_uzum:
        fields.append(
            {
                "code": "vat_rate",
                "label": "НДС",
                "type": "enum",
                "values": list(_VAT_VALUES),
                "group": "logistics",
            }
        )
        fields.append(
            {
                "code": "weight_grams",
                "label": "Вес товара, г",
                "type": "number",
                "group": "logistics",
            }
        )
    fields.append(
        {
            "code": "okpd_code",
            "label": "ИКПУ (классификатор tasnif.soliq.uz)"
            if is_uzum
            else "ТН ВЭД / ОКПД",
            "type": "string",
            "mandatory": is_uzum,
            "maxlen": 32,
            "hint": "16–18 цифр" if is_uzum else None,
            "group": "logistics",
        }
    )
    # Логистика упаковки: у Uzum обязательна (шаблон помечает *), у остальных — нет
    fields.extend(
        [
            {
                "code": "package_weight_grams",
                "label": "Вес в упаковке, г",
                "type": "number",
                "mandatory": is_uzum,
                "group": "package",
            },
            {
                "code": "package_height_mm",
                "label": "Высота упаковки, мм",
                "type": "number",
                "mandatory": is_uzum,
                "group": "package",
            },
            {
                "code": "package_width_mm",
                "label": "Ширина упаковки, мм",
                "type": "number",
                "mandatory": is_uzum,
                "group": "package",
            },
            {
                "code": "package_length_mm",
                "label": "Длина упаковки, мм",
                "type": "number",
                "mandatory": is_uzum,
                "group": "package",
            },
        ]
    )
    return [f for f in fields if f.get("hint") is not None or True]


# ==================== Атрибуты Uzum (структура шаблона) ====================
# Спеков API у Uzum нет — форму строим из UZUM_COLUMNS официального шаблона
# (services/xlsx_generator/uzum.py): label совпадает с именами, по которым
# генератор ищет значения в атрибутах товара (country_of/color_of/…).

UZUM_ATTRIBUTE_FIELDS = [
    {"code": "name_uz", "label": "Название товара UZ", "type": "string", "hint": _UZUM_FALLBACK_HINT},
    {"code": "short_ru", "label": "Краткое описание RU", "type": "string", "maxlen": 500},
    {"code": "short_uz", "label": "Краткое описание UZ", "type": "string", "hint": _UZUM_FALLBACK_HINT},
    {"code": "model", "label": "Модель", "type": "string", "maxlen": 256},
    {"code": "country", "label": "Страна производства", "type": "string", "mandatory": True},
    {"code": "price_old", "label": "Цена до скидки (сум)", "type": "number"},
    {"code": "color", "label": "Цвет", "type": "string", "maxlen": 128},
    {"code": "size", "label": "Размер", "type": "string", "maxlen": 128},
    {"code": "composition_ru", "label": "Состав RU", "type": "string", "maxlen": 1000},
    {"code": "composition_uz", "label": "Состав UZ", "type": "string", "hint": _UZUM_FALLBACK_HINT},
    {"code": "grouping", "label": "Группировка SKU (до 100 символов)", "type": "string", "maxlen": 100,
     "hint": "Объединяет вариации в одну карточку; по умолчанию — артикул"},
]

# Типы атрибутов спеков → типы формы (ТЗ: string|number|boolean|enum|multi)
_SPEC_TYPE_MAP = {
    "number": "number",
    "text": "string",
    "select": "enum",
    "multiselect": "multi",
    "boolean": "boolean",
}


def _spec_to_fields(spec: dict | None) -> tuple[list[dict], bool]:
    """Атрибуты спека → поля формы. Возвращает (fields, truncated)."""
    fields: list[dict] = []
    truncated = False
    for attr in (spec or {}).get("attributes") or []:
        a_type = _SPEC_TYPE_MAP.get(str(attr.get("type") or "text"), "string")
        values = attr.get("values") or []
        if len(values) > MAX_VALUES_IN_FORM:
            values = values[:MAX_VALUES_IN_FORM]
            truncated = True
        field = {
            "code": str(attr.get("id") or attr.get("name") or ""),
            "label": str(attr.get("name") or attr.get("id") or ""),
            "type": a_type,
            "mandatory": bool(attr.get("required")),
            "group": "attributes",
        }
        if values:
            field["values"] = [str(v) for v in values]
        if attr.get("unit"):
            field["unit"] = str(attr["unit"])
        if a_type == "string":
            field["maxlen"] = MAX_ATTR_VALUE_LEN
        if attr.get("max_count"):
            field["max_count"] = int(attr["max_count"])
        if field["code"]:
            fields.append(field)
    return fields, truncated


async def resolve_category(db: AsyncSession, platform: str, category: str) -> tuple[str, str]:
    """Категория → (category_code, category_name) с проверкой существования.

    Используется и формой (get_form), и сохранением карточки: карточка не
    может ссылаться на категорию, которой нет в спеках/дереве площадки.
    404 — категория не найдена.
    """
    category = (category or "").strip()
    if not category:
        raise HTTPException(status_code=400, detail="Укажите категорию")

    if platform == "uzum":
        from services.xlsx_generator.uzum import load_uzum_categories, resolve_uzum_category

        try:
            path, cat_id = resolve_uzum_category(category)
            return cat_id, path
        except ValueError:
            index = load_uzum_categories()
            by_id = {pair[1]: pair for pair in index["path"].values()}
            if category in by_id:
                return category, by_id[category][0]
            raise HTTPException(
                status_code=404,
                detail="Категория Uzum не найдена — выберите категорию из списка",
            ) from None

    from database.models import PlatformCategorySpec

    stmt = select(PlatformCategorySpec).where(
        PlatformCategorySpec.platform == platform,
        PlatformCategorySpec.category_id == category
        if _looks_like_spec_id(platform, category)
        else PlatformCategorySpec.category_name == category,
    )
    row = (await db.execute(stmt)).scalars().first()
    # category_id мог не совпасть — пробуем по имени (и наоборот)
    if row is None:
        row = (
            (
                await db.execute(
                    select(PlatformCategorySpec).where(
                        PlatformCategorySpec.platform == platform,
                        PlatformCategorySpec.category_name == category,
                    )
                )
            )
            .scalars()
            .first()
        )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=f"Категория «{category}» не найдена в спецификациях {platform}. "
            "Загрузите спеки площадки или выберите другую категорию",
        )
    return row.category_id, row.category_name


async def get_form(db: AsyncSession, platform: str, category: str) -> dict:
    """Форма карточки: канонические поля + атрибуты категории.

    category — category_id ИЛИ category_name (как в GET /api/specs/…).
    """
    guard_platform(platform)
    category = (category or "").strip()
    if not category:
        raise HTTPException(status_code=400, detail="Укажите категорию (?category=)")

    notes: list[str] = []
    if platform == "uzum":
        attr_fields = [dict(f, group="attributes") for f in UZUM_ATTRIBUTE_FIELDS]
        category, category_name = await resolve_category(db, platform, category)
        truncated = False
    else:
        from database.models import PlatformCategorySpec

        category, category_name = await resolve_category(db, platform, category)
        row = (
            (
                await db.execute(
                    select(PlatformCategorySpec).where(
                        PlatformCategorySpec.platform == platform,
                        PlatformCategorySpec.category_id == category,
                    )
                )
            )
            .scalars()
            .first()
        )
        attr_fields, truncated = _spec_to_fields(row.spec if row else None)
        if not attr_fields:
            notes.append("У категории нет обязательных атрибутов — заполните базовые поля")
        if truncated:
            notes.append(
                f"Словарь значений сокращён до {MAX_VALUES_IN_FORM} — "
                "начните вводить значение, чтобы найти нужное"
            )

    return {
        "platform": platform,
        "category_code": category,
        "category_name": category_name,
        "fields": _canonical_fields(platform) + attr_fields,
        "notes": notes,
    }


def _looks_like_spec_id(platform: str, value: str) -> bool:
    """category_id спеков — числовые id (ozon/wb) или пути-слаги (yandex)."""
    return value.isdigit() if platform in ("ozon", "wildberries") else bool(value)


async def get_categories(db: AsyncSession, platform: str, q: str, limit: int = MAX_CATEGORIES_RESULT) -> dict:
    """Категории для селектора: только листовые (с формой атрибутов).

    ozon/wb/yandex — строки platform_category_specs (каждая = листовая
    категория со своим набором атрибутов); uzum — дерево эталонного
    шаблона (Лист2, 5,3 тыс. листьев).
    """
    guard_platform(platform)
    q = (q or "").strip()
    limit = max(1, min(int(limit or MAX_CATEGORIES_RESULT), MAX_CATEGORIES_RESULT))

    if platform == "uzum":
        from services.xlsx_generator.uzum import load_uzum_categories

        index = load_uzum_categories()
        needle = q.lower()
        entries = sorted(index["path"].values())
        if needle:
            entries = [pair for pair in entries if needle in pair[0].lower()]
        total = len(entries)
        cats = [
            {"code": cat_id, "name": path.split(" > ")[-1], "path": path}
            for path, cat_id in entries[:limit]
        ]
        return {"platform": platform, "q": q, "total": total, "categories": cats}

    from database.models import PlatformCategorySpec

    stmt = select(PlatformCategorySpec).where(PlatformCategorySpec.platform == platform)
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(PlatformCategorySpec.category_name.ilike(f"%{escaped}%"))
    stmt = stmt.order_by(PlatformCategorySpec.category_name).limit(limit)
    rows = (await db.execute(stmt)).scalars().all()
    # полный счётчик — отдельным запросом без limit (для «показано N из M»)
    from sqlalchemy import func

    cnt = select(func.count()).select_from(PlatformCategorySpec).where(
        PlatformCategorySpec.platform == platform
    )
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        cnt = cnt.where(PlatformCategorySpec.category_name.ilike(f"%{escaped}%"))
    total = (await db.execute(cnt)).scalar() or 0
    cats = [
        {"code": row.category_id, "name": row.category_name, "path": row.category_name}
        for row in rows
    ]
    return {"platform": platform, "q": q, "total": int(total), "categories": cats}


# ==================== Карточка: payload → данные ====================

_ALLOWED_CANONICAL = {
    "name",
    "price",
    "sku",
    "brand",
    "description",
    "photos",
    "barcode",
    "vat_rate",
    "okpd_code",
    "weight_grams",
    "package_weight_grams",
    "package_height_mm",
    "package_width_mm",
    "package_length_mm",
}

_PHOTO_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.IGNORECASE)


def sanitize_card_payload(payload: dict, *, partial: bool = False) -> dict:
    """Нормализация и проверки лимитов payload'а карточки.

    partial=True (autosave PATCH) — обязательность name/price не проверяем:
    черновик может быть недозаполнен, валидация отловит при экспорте.
    Возвращает ОЧИЩЕННЫЙ словарь только с известными ключами.
    """
    cleaned: dict[str, Any] = {}

    if "platform" in payload and payload["platform"] is not None:
        guard_platform(str(payload["platform"]))
        cleaned["platform"] = str(payload["platform"])
    if "category_code" in payload and payload["category_code"] is not None:
        cleaned["category_code"] = str(payload["category_code"])[:256]
    if "category_name" in payload and payload["category_name"] is not None:
        cleaned["category_name"] = str(payload["category_name"])[:512]

    for key in _ALLOWED_CANONICAL:
        if key not in payload or payload[key] is None:
            continue
        value = payload[key]
        if key == "price":
            try:
                value = round(float(value), 2)
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail="Цена должна быть числом") from None
            if value < 0:
                raise HTTPException(status_code=422, detail="Цена не может быть отрицательной")
            cleaned[key] = value
        elif key == "photos":
            if isinstance(value, str):
                value = [value]
            if not isinstance(value, list):
                raise HTTPException(status_code=422, detail="photos — список ссылок")
            photos = []
            for url in value[: MAX_PHOTOS * 2]:
                url = str(url).strip()[:MAX_PHOTO_URL_LEN]
                if not url:
                    continue
                if not _PHOTO_URL_RE.match(url):
                    raise HTTPException(
                        status_code=422,
                        detail=f"Некорректная ссылка на фото: {url[:80]}… (нужен http/https URL)",
                    )
                photos.append(url)
            if len(photos) > MAX_PHOTOS:
                raise HTTPException(
                    status_code=422, detail=f"Не больше {MAX_PHOTOS} ссылок на фото"
                )
            cleaned[key] = photos
        elif key in ("weight_grams", "package_weight_grams", "package_height_mm",
                     "package_width_mm", "package_length_mm"):
            try:
                ivalue = int(value)
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail=f"{key} — целое число") from None
            if ivalue < 0 or ivalue > 10_000_000:
                raise HTTPException(status_code=422, detail=f"{key} вне допустимого диапазона")
            cleaned[key] = ivalue
        elif key == "vat_rate":
            vat = str(value).strip()
            if vat not in _VAT_VALUES:
                raise HTTPException(
                    status_code=422, detail=f"НДС: одно из {', '.join(_VAT_VALUES)}"
                )
            cleaned[key] = vat
        else:
            text = str(value)
            maxlen = {
                "name": 1024,
                "sku": 100,
                "brand": 256,
                "description": 10000,
                "barcode": 32,
                "okpd_code": 32,
            }.get(key, 2000)
            if len(text) > maxlen:
                raise HTTPException(
                    status_code=422, detail=f"Поле «{key}» длиннее {maxlen} символов"
                )
            cleaned[key] = text

    if "attributes" in payload and payload["attributes"] is not None:
        raw_attrs = payload["attributes"]
        if not isinstance(raw_attrs, dict):
            raise HTTPException(status_code=422, detail="attributes — словарь {код: значение}")
        if len(raw_attrs) > MAX_ATTRIBUTES:
            raise HTTPException(
                status_code=422, detail=f"Не больше {MAX_ATTRIBUTES} атрибутов в карточке"
            )
        attrs: dict[str, Any] = {}
        for code, value in raw_attrs.items():
            code = str(code).strip()[:MAX_ATTR_KEY_LEN]
            if not code:
                continue
            if isinstance(value, list):
                # multi-атрибут: значения через «;» — формат шаблонов площадок
                items = [str(v).strip()[:MAX_ATTR_VALUE_LEN] for v in value[:50] if str(v).strip()]
                value = ";".join(items)
            else:
                # нормализация по словарю спека — не здесь: ей нужен спек
                # категории, она выполняется в валидации/экспорте
                # (validate_product_by_spec); здесь только лимит длины
                value = str(value).strip()[:MAX_ATTR_VALUE_LEN]
            attrs[code] = value
        cleaned["attributes"] = attrs

    # Метки атрибутов (код → человекочитаемое имя) — нужны экспорту и
    # странице «Атрибуты»: генераторы ищут значения по ИМЕНАМ колонок
    # шаблона (Uzum: country_of, «Название UZ»…), а не по кодам спека.
    if "attr_names" in payload and payload["attr_names"] is not None:
        raw_names = payload["attr_names"]
        if not isinstance(raw_names, dict):
            raise HTTPException(status_code=422, detail="attr_names — словарь {код: метка}")
        names: dict[str, str] = {}
        for code, label in list(raw_names.items())[:MAX_ATTRIBUTES]:
            code = str(code).strip()[:MAX_ATTR_KEY_LEN]
            if code:
                names[code] = str(label).strip()[:500]
        cleaned["attr_names"] = names

    if not partial:
        name = str(cleaned.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="Укажите название товара")
        try:
            price = float(cleaned.get("price") or 0)
        except (TypeError, ValueError):
            price = 0
        if price <= 0:
            raise HTTPException(status_code=422, detail="Укажите цену больше нуля")

    # страховка от раздувания JSON-сессии/колонки
    if len(json.dumps(cleaned, ensure_ascii=False, default=str).encode()) > MAX_CARD_JSON_BYTES:
        raise HTTPException(status_code=422, detail="Карточка слишком большая")
    return cleaned


def constructor_json_of(payload: dict, previous: dict | None = None) -> dict:
    """Собрать/обновить спец-словарь products.constructor из payload."""
    data: dict[str, Any] = dict(previous or {})
    for key in ("platform", "category_code", "category_name", "overrides"):
        if key in payload:
            data[key] = payload[key]
    if "attributes" in payload:
        attrs = dict(data.get("attributes") or {})
        attrs.update(payload["attributes"] or {})
        # удаляем пустые значения (очистка поля в форме)
        data["attributes"] = {k: v for k, v in attrs.items() if str(v).strip()}
    if "attr_names" in payload:
        names = dict(data.get("attr_names") or {})
        names.update(payload["attr_names"] or {})
        data["attr_names"] = {k: v for k, v in names.items() if str(v).strip()}
    return data


def apply_card_to_product(product: Product, payload: dict, constructor: dict) -> None:
    """Записать канонические поля карточки в ORM-товар + materialize атрибутов."""
    column_map = {
        "name": "name",
        "price": "price",
        "sku": "sku",
        "brand": "brand",
        "description": "description",
        "barcode": "barcode",
        "vat_rate": "vat_rate",
        "okpd_code": "okpd_code",
        "weight_grams": "weight_grams",
        "package_weight_grams": "package_weight_grams",
        "package_height_mm": "package_height_mm",
        "package_width_mm": "package_width_mm",
        "package_length_mm": "package_length_mm",
    }
    for key, column in column_map.items():
        if key in payload:
            setattr(product, column, payload[key])
    if "photos" in payload:
        product.photos = payload["photos"]
        product.photos_count = len(payload["photos"] or [])

    product.constructor = constructor
    product.mapped_category = constructor.get("category_name") or product.mapped_category
    product.source = "manual"
    product.status = "draft"

    # Атрибуты — в product_attributes (name=метка): так их видят страницы
    # «Товары»/«Атрибуты» и экспорт. Метки берём из attr_names, если фронт
    # прислал форму; иначе код = метка (uzum-коды совпадают с метками
    # только частично — поэтому attr_names важен).
    attrs_meta = constructor.get("attr_names") or {}
    product.attributes.clear()
    for code, value in (constructor.get("attributes") or {}).items():
        label = attrs_meta.get(code) or code
        product.attributes.append(
            ProductAttribute(name=str(label)[:500], value=str(value)[:2000], sort_order=0)
        )


def card_to_export_dict(card: dict) -> dict:
    """Карточка (ORM-словарь или анонимная из сессии) → dict для
    validate_products/generate_export (форма product_to_dict).

    Атрибуты разворачиваются из constructor.attributes через attr_names
    (метки), чтобы генераторы находили их по именам (Uzum: country_of,
    color_of, «Название UZ»…; Ozon/WB/Yandex — колонки-имена атрибутов).
    """
    constructor = card.get("constructor") or card
    attrs_meta = constructor.get("attr_names") or {}
    attributes = [
        {"name": attrs_meta.get(code) or code, "value": value}
        for code, value in (constructor.get("attributes") or {}).items()
        if str(value or "").strip()
    ]
    # ИКПУ Uzum кладём и в okpd_code-слот (генератор читает оба места)
    okpd = card.get("okpd_code")
    return {
        "id": card.get("id"),
        "name": card.get("name") or "",
        "sku": card.get("sku"),
        "price": card.get("price") or 0,
        "brand": card.get("brand"),
        "description": card.get("description") or "",
        "category": card.get("category_name") or "",
        "mapped_category": card.get("category_name") or "",
        "barcode": card.get("barcode"),
        "vat_rate": card.get("vat_rate"),
        "okpd_code": okpd,
        "weight_grams": card.get("weight_grams"),
        "package_weight_grams": card.get("package_weight_grams"),
        "package_height_mm": card.get("package_height_mm"),
        "package_width_mm": card.get("package_width_mm"),
        "package_length_mm": card.get("package_length_mm"),
        "photos": card.get("photos") or [],
        "attributes": attributes,
        "variants": [],
    }


def orm_to_card(p: Product) -> dict:
    """ORM-товар → карточка API (плоская, с constructor-данными)."""
    c = p.constructor or {}
    return {
        "id": p.id,
        "platform": c.get("platform"),
        "category_code": c.get("category_code"),
        "category_name": c.get("category_name") or p.mapped_category,
        "name": p.name,
        "price": float(p.price or 0),
        "sku": p.sku,
        "brand": p.brand,
        "description": p.description or "",
        "photos": p.photos or [],
        "barcode": p.barcode,
        "vat_rate": p.vat_rate,
        "okpd_code": p.okpd_code,
        "weight_grams": p.weight_grams,
        "package_weight_grams": p.package_weight_grams,
        "package_height_mm": p.package_height_mm,
        "package_width_mm": p.package_width_mm,
        "package_length_mm": p.package_length_mm,
        "attributes": c.get("attributes") or {},
        # метки кодов атрибутов — без них валидация/экспорт ищут каноны
        # («Тип», «Бренд»…) по кодам спека и не находят
        "attr_names": c.get("attr_names") or {},
        "status": p.status,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


# ==================== Валидация карточек ====================


async def validate_cards(db: AsyncSession, cards: list[dict], platform: str) -> dict:
    """Валидация карточек перед экспортом: существующий validate_products
    (+ атрибуты по спеку для ozon/wb/yandex, uzum — заглушки-плейсхолдеры).

    cards — список словарей формы orm_to_card/анонимная карточка.
    """
    guard_platform(platform)
    from services.spec_validator import validate_product_by_spec

    # Спеки по категориям карточек (одним запросом)
    specs_by_category: dict[str, dict | None] = {}
    if platform in ("ozon", "wildberries", "yandex"):
        from database.models import PlatformCategorySpec

        cat_names = {
            c.get("category_name")
            for c in cards
            if c.get("category_name")
        }
        if cat_names:
            stmt = select(PlatformCategorySpec).where(
                PlatformCategorySpec.platform == platform,
                PlatformCategorySpec.category_name.in_(cat_names),
            )
            rows = (await db.execute(stmt)).scalars().all()
            specs_by_category = {r.category_name: r.spec for r in rows}

    def _norm(issue: dict) -> dict:
        """validate_product отдаёт level, validate_product_by_spec — severity:
        приводим к общему level (error блокирует экспорт, warning — нет)."""
        level = issue.get("level") or issue.get("severity") or "warning"
        return {**issue, "level": level}

    # Коммит 17: preexport-проверки (EAN/GTIN checksum + чеклист ТН ВЭД)
    # по всей партии карточек — батчевые проверки (дубли штрихкодов)
    # требуют весь список; issues дописываются к каждой карточке.
    # Анонимные карточки (id=None) получают синтетический ключ anon-N,
    # иначе все их issues склеились бы в один ключ "None".
    from services import preexport_checks

    preexport_keys: dict[int, str] = {}
    export_dicts_all = []
    for idx, card in enumerate(cards):
        if str(card.get("platform") or platform) != platform:
            continue
        export_dict = card_to_export_dict(card)
        key = str(card.get("id")) if card.get("id") is not None else f"anon-{idx}"
        export_dict["id"] = key
        preexport_keys[idx] = key
        export_dicts_all.append(export_dict)
    try:
        preexport = preexport_checks.run(export_dicts_all, platform)
    except Exception:  # noqa: BLE001 — справочный блок, не роняет валидацию
        preexport = {"issues_by_product": {}, "checklist": [], "barcode_strict": False}

    results = []
    ready_count = 0
    for loop_idx, card in enumerate(cards):
        if str(card.get("platform") or platform) != platform:
            results.append(
                {
                    "id": card.get("id"),
                    "name": card.get("name") or "",
                    "issues": [
                        {
                            "field": "platform",
                            "level": "error",
                            "message": f"Карточка создана для «{card.get('platform')}», "
                            f"а экспортируется в «{platform}»",
                        }
                    ],
                    "ready": False,
                }
            )
            continue
        export_dict = card_to_export_dict(card)
        # канонические правила площадки (те же, что у файлового экспорта)
        issues = [_norm(i) for i in validate_product(export_dict, platform)]
        # атрибуты по спеку категории (там же, что использует экспорт)
        spec = specs_by_category.get(card.get("category_name") or "")
        if spec is not None:
            issues = issues + [
                _norm(i) for i in validate_product_by_spec(export_dict, spec, platform)
            ]
        # Uzum: UZ-плейсхолдеры — предупреждение о переводе (Коммит 10.1)
        if platform == "uzum":
            from services.xlsx_generator.uzum import uz_placeholder_columns

            placeholders = uz_placeholder_columns(export_dict)
            if placeholders:
                issues = issues + [
                    {
                        "field": field,
                        "level": "warning",
                        "message": "Узбекский текст не указан — в шаблон подставится русский",
                    }
                    for field in placeholders
                ]
        # Коммит 17: справочные проверки партии (ключ карточки — id или anon-N)
        issues = issues + preexport["issues_by_product"].get(
            preexport_keys.get(loop_idx, ""), []
        )
        has_errors = any(i.get("level") == "error" for i in issues)
        if not has_errors:
            ready_count += 1
        results.append(
            {
                "id": card.get("id"),
                "name": card.get("name") or "",
                "issues": issues,
                "ready": not has_errors,
            }
        )
    return {
        "platform": platform,
        "total": len(results),
        "ready": ready_count,
        "results": results,
        # Коммит 17: чеклист требуемых документов для блока в UI
        "preexport": {
            "checklist": preexport["checklist"],
            "barcode_strict": preexport["barcode_strict"],
        },
    }


# ==================== Анонимные сессии (Redis, Коммит 16) ====================
# Модель — публичный превью-контур (services/public_preview.py): Redis-сессия
# с TTL, атомарный INCR+EXPIRE для суточных лимитов, claim через Lua-CAS.
# Свой префикс ключей pubconstr:* — контуры не пересекаются.

SESSION_PREFIX = "pubconstr"

_INCR_WITH_TTL = """
local c = redis.call('INCR', KEYS[1])
if c == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return c
"""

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

_CLAIM_WAIT_TIMEOUT = 10.0
_CLAIM_POLL_INTERVAL = 0.05
CLAIM_RATE_PER_MINUTE = 10  # claim на пользователя (как у превью, M2)


def _public_error(code: str, status_code: int, message: str, headers: dict | None = None) -> AppException:
    return AppException(
        message=message, status_code=status_code, error_code=code, headers=headers
    )


def _redis_call(fn, *args, **kwargs):
    """Redis недоступен на анонимном контуре — 503, не 500 (как pubprev)."""
    try:
        return fn(*args, **kwargs)
    except redis.RedisError as e:
        logger.warning("constructor: Redis недоступен: %s", e)
        raise _public_error(
            "CONSTRUCTOR_STORE_UNAVAILABLE",
            503,
            "Хранилище конструктора временно недоступно — попробуйте позже",
        ) from e


def _atomic_incr_with_ttl(key: str, ttl_seconds: int) -> int:
    script = redis_client.register_script(_INCR_WITH_TTL)
    return int(script([key], [ttl_seconds]))


def _ttl_of(key: str, *, fallback: int) -> int:
    try:
        ttl = int(redis_client.ttl(key))
        return ttl if ttl > 0 else fallback
    except redis.RedisError:
        return fallback


def check_session_rate_limit(ip: str) -> None:
    """5 новых сессий в сутки с одного IP (каждая попытка считается)."""
    key = f"{SESSION_PREFIX}:rl:day:{ip}"
    count = _redis_call(_atomic_incr_with_ttl, key, 86400)
    if int(count) > SESSIONS_PER_DAY_PER_IP:
        retry = _ttl_of(key, fallback=3600)
        raise _public_error(
            "RATE_LIMITED",
            429,
            f"Лимит сессий конструктора: не более {SESSIONS_PER_DAY_PER_IP} в сутки с одного IP",
            headers={"Retry-After": str(retry)},
        )


def check_claim_rate_limit(user_id: int) -> None:
    """Claim — 10/мин на пользователя (считается каждая попытка)."""
    key = f"{SESSION_PREFIX}:rl:claim:{user_id}"
    count = _redis_call(_atomic_incr_with_ttl, key, 60)
    if int(count) > CLAIM_RATE_PER_MINUTE:
        retry = _ttl_of(key, fallback=60)
        raise _public_error(
            "RATE_LIMITED",
            429,
            f"Лимит переноса: не более {CLAIM_RATE_PER_MINUTE} в минуту с одного аккаунта",
            headers={"Retry-After": str(retry)},
        )


def _session_key(token: str) -> str:
    return f"{SESSION_PREFIX}:{token}"


def _ttl_seconds() -> int:
    return CONSTRUCTOR_TTL_HOURS * 3600


def create_session(ip: str) -> dict:
    """Новая анонимная сессия: token + пустой список карточек, TTL 24 ч."""
    token = secrets.token_urlsafe(24)
    payload = {
        "cards": [],
        "created_at": utcnow().isoformat(),
        "ip_hash": None,  # не храним сырой IP в сессии (152-ФЗ)
    }
    _redis_call(
        redis_client.set,
        _session_key(token),
        json.dumps(payload, ensure_ascii=False),
        ex=_ttl_seconds(),
    )
    return {"token": token, "cards": [], "limits": session_limits()}


def session_limits() -> dict:
    return {
        "max_cards": MAX_CARDS_ANON,
        "ttl_hours": CONSTRUCTOR_TTL_HOURS,
        "sessions_per_day": SESSIONS_PER_DAY_PER_IP,
    }


def load_session(token: str) -> dict | None:
    raw = _redis_call(redis_client.get, _session_key(token))
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def load_session_or_410(token: str) -> dict:
    session = load_session(token)
    if session is None:
        raise _public_error(
            "SESSION_EXPIRED",
            410,
            "Сессия конструктора истекла или не существует — начните заново",
        )
    return session


def save_cards(token: str, cards: list[dict]) -> dict:
    """Autosave карточек анонимной сессии (≤3, размер ≤64 КБ).

    TTL сессии продлевается активностью (как у превью) — пользователь,
    который заполняет карточку час, не должен терять её посередине.
    """
    session = load_session_or_410(token)
    if not isinstance(cards, list):
        raise _public_error("VALIDATION_ERROR", 422, "cards — список карточек")
    if len(cards) > MAX_CARDS_ANON:
        raise _public_error(
            "VALIDATION_ERROR",
            422,
            f"В анонимной сессии не больше {MAX_CARDS_ANON} карточек — "
            "зарегистрируйтесь, чтобы создавать без ограничений",
        )
    # каждая карточка проходит санитайз (лимиты полей как у авторизованных)
    session["cards"] = [sanitize_card_payload(c, partial=True) for c in cards]
    encoded = json.dumps(session, ensure_ascii=False)
    if len(encoded.encode()) > MAX_CARD_JSON_BYTES:
        raise _public_error(
            "VALIDATION_ERROR", 422, "Карточки слишком большие для анонимной сессии"
        )
    _redis_call(
        redis_client.set,
        _session_key(token),
        encoded,
        ex=_ttl_seconds(),
    )
    return {"token": token, "cards": session["cards"], "limits": session_limits()}


# ---------- Атомарный claim (CAS, по образцу public_preview) ----------


def claim_cas(token: str, user_id: int) -> tuple[bool, dict]:
    """Захват права на перенос карточек (compare-and-set, KEEPTTL)."""

    def _run():
        script = redis_client.register_script(_CLAIM_CAS)
        won, raw = script([_session_key(token)], [user_id])
        return int(won) == 1, (json.loads(raw) if raw else None)

    won, session = _redis_call(_run)
    if session is None:
        raise _public_error(
            "SESSION_EXPIRED",
            410,
            "Сессия конструктора истекла или не существует — начните заново",
        )
    return bool(won), session


def _store_session_keep_ttl(token: str, data: dict) -> None:
    _redis_call(
        redis_client.set,
        _session_key(token),
        json.dumps(data, ensure_ascii=False),
        keepttl=True,
    )


def save_claim_result(token: str, result: dict) -> None:
    session = load_session(token)
    if session is None:
        return
    session["claim_result"] = result
    _store_session_keep_ttl(token, session)


def release_claim(token: str) -> None:
    session = load_session(token)
    if session is None or not session.get("claimed"):
        return
    session.pop("claimed", None)
    session.pop("claim_user_id", None)
    _store_session_keep_ttl(token, session)


def wait_claim_result(token: str) -> dict:
    """Проигравший в параллельном claim ждёт результат победителя."""
    deadline = time.monotonic() + _CLAIM_WAIT_TIMEOUT
    while True:
        session = load_session(token)
        if session is None:
            raise _public_error(
                "SESSION_EXPIRED",
                410,
                "Сессия конструктора истекла или не существует — начните заново",
            )
        result = session.get("claim_result")
        if result is not None:
            return result
        if not session.get("claimed"):
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(_CLAIM_POLL_INTERVAL)
    raise _public_error(
        "CLAIM_FAILED",
        409,
        "Перенос выполняется другим запросом или не удался — попробуйте ещё раз",
    )


def claim_cards(session: dict, user_id: int, token: str = "") -> dict:
    """Перенос карточек сессии в аккаунт: создание товаров (source='manual').

    Синхронная функция — вызывается из роута через asyncio.to_thread
    (как claim_products превью). Идемпотентность по CAS + уникальный
    external_id вида constructor:{token}:{key} — повторный claim того же
    пользователя не дублирует карточки (upsert-подобное поведение через
    проверку существования).
    """
    from database.session import SessionLocal

    cards = session.get("cards") or []
    created = 0
    skipped = 0
    with SessionLocal() as db:
        for card in cards:
            name = str(card.get("name") or "").strip()
            if not name:
                skipped += 1
                continue
            # ключ идемпотентности: стабильный id карточки (фронт) или имя
            external_id = f"constructor:{token}:{card.get('id') or name[:100]}"
            exists = (
                db.query(Product)
                .filter(Product.user_id == user_id, Product.external_id == external_id)
                .first()
            )
            if exists is not None:
                skipped += 1
                continue
            constructor = constructor_json_of(card)
            constructor.setdefault("attributes", card.get("attributes") or {})
            constructor["attr_names"] = card.get("attr_names") or {}
            product = Product(
                user_id=user_id,
                name=name,
                source="manual",
                status="draft",
                price=card.get("price") or 0,
                external_id=external_id,
            )
            apply_card_to_product(product, card, constructor)
            db.add(product)
            created += 1
        db.commit()
    return {"cards_created": created, "cards_skipped": skipped}
