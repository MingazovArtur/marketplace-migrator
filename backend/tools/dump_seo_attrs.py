#!/usr/bin/env python3
"""Дампер снапшота обязательных атрибутов площадок для SEO-страниц (Коммит 6).

    cd backend && python tools/dump_seo_attrs.py

Пишет ../frontend/content/seo/attrs/<platform>.json — снапшот, из которого
tools/seo/build.mjs рендерит таблицы обязательных полей на статических
страницах направлений (/perenos-…, /shablon-…). Билд читает снапшот
БЕЗ сети и БД: содержимое фиксируется в репо и обновляется этим скриптом.

Два источника (объединяются):
  1. Базовые колонки экспортных шаблонов из КОДА (xlsx_generator/columns) —
     обязательные поля, без которых файл площадки не примет кабинет. Работает
     всегда (bootstrap-режим, source: "code").
  2. Спецификации категорий из БД (platform_category_specs) — обязательные
     атрибуты конкретных категорий, если спеки загружены (source: "db").

После правки шаблонов/спеков — перегенерируйте и закоммитьте снапшоты
(как static/samples, round 40): страницы фактов, а не воды.
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from services.xlsx_generator.columns._ozon import OZON_BASE_COLUMNS  # noqa: E402
from services.xlsx_generator.columns._yandex import YANDEX_TEMPLATE_COLUMNS  # noqa: E402
from services.xlsx_generator.uzum import UZUM_COLUMNS  # noqa: E402

OUT_DIR = BACKEND.parent / "frontend" / "content" / "seo" / "attrs"

# Базовые обязательные колонки простого шаблона (WB, Магнит — simple.py):
# Артикул / Название / Цена обязательны, остальные зависят от спека категории
SIMPLE_BASE_REQUIRED = [
    ("Артикул", "Уникальный артикул товара в вашей базе"),
    ("Название", "Название товара по требованиям площадки"),
    ("Цена", "Цена до скидки, в рублях"),
]

MAX_CATEGORIES = 6  # категорий на площадку в снапшоте (верх сайта, не весь каталог)
MAX_ATTRS = 12  # обязательных атрибутов на категорию


def base_required_from_code(platform: str) -> list[dict]:
    """Обязательные колонки экспортного шаблона — из кода генератора."""
    if platform == "ozon":
        return [
            {"name": h, "hint": (hint or "").split("\n")[0][:180]}
            for h, _key, required, _type, hint, _group in OZON_BASE_COLUMNS
            if required
        ]
    if platform == "yandex":
        return [
            {"name": h, "hint": (hint or "").split("\n")[0][:180]}
            for h, _key, required, is_info, _group, hint in YANDEX_TEMPLATE_COLUMNS
            if required and not is_info
        ]
    if platform == "uzum":
        # Коммит 10: структура — UZUM_COLUMNS (снапшет эталонного .xlsm-шаблона
        # Uzum: 30 колонок A:AD, RU/UZ-пары, ИКПУ, цены в сумах)
        uzum_hints = {
            "name_ru": "Название товара на русском",
            "name_uz": "Название на узбекском (при переносе из RU подставим русский текст)",
            "grouping": "Одинаковое значение связывает SKU в один товар (цвета/размеры)",
            "category_name": "Категория из дерева Uzum — один файл = одна категория",
            "category_id": "id категории из справочника шаблона",
            "brand": "Бренд из справочника Uzum или «Отсутствует бренд»",
            "country": "Страна производства",
            "desc_ru": "Описание на русском",
            "desc_uz": "Описание на узбекском",
            "short_ru": "Короткое описание на русском",
            "short_uz": "Короткое описание на узбекском",
            "photos": "Ссылки на фото через «; », первое — главное (JPEG/PNG/WebP, до 5 МБ)",
            "ikpu": "Код ИКПУ из классификатора tasnif.soliq.uz (16–18 цифр)",
            "price": "Цена продажи в целых сумах UZS",
            "price_old": "Цена до скидки в целых сумах (для процента скидки на витрине)",
            "weight": "Вес в упаковке в граммах",
            "height": "Высота упаковки в миллиметрах",
            "width": "Ширина упаковки в миллиметрах",
            "length": "Длина упаковки в миллиметрах",
        }
        return [
            {"name": header.rstrip("*"), "hint": uzum_hints.get(key, "")}
            for header, key, required in UZUM_COLUMNS
            if required
        ]
    return [{"name": n, "hint": h} for n, h in SIMPLE_BASE_REQUIRED]


def categories_from_db(platform: str) -> list[dict] | None:
    """Обязательные атрибуты категорий из platform_category_specs (если есть)."""
    try:
        from database.models import PlatformCategorySpec
        from database.session import SessionLocal
    except Exception:
        return None

    try:
        with SessionLocal() as db:
            rows = (
                db.query(PlatformCategorySpec)
                .filter(PlatformCategorySpec.platform == platform)
                .order_by(PlatformCategorySpec.category_name)
                .limit(MAX_CATEGORIES)
                .all()
            )
            cats = []
            for r in rows:
                spec = r.spec or {}
                required_fields = (spec.get("required_fields") or [])[:MAX_ATTRS]
                required_attrs = [
                    a.get("name") for a in (spec.get("attributes") or []) if a.get("required")
                ][:MAX_ATTRS]
                cats.append(
                    {
                        "category": r.category_name,
                        "required_fields": required_fields,
                        "required_attributes": required_attrs,
                    }
                )
            return cats or None
    except Exception:
        return None


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(UTC).isoformat(timespec="seconds")

    for platform in ("ozon", "wildberries", "yandex", "magnit", "uzum"):
        base = base_required_from_code(platform)
        cats = categories_from_db(platform)
        snapshot = {
            "platform": platform,
            "generated_at": generated_at,
            "source": "db" if cats else "code",
            "note": (
                "Обязательные поля базового шаблона площадки из кода экспорта; "
                "запустите скрипт на стенде с загруженными спеками — таблицы "
                "дополнятся обязательными атрибутами категорий (source: db)."
            ),
            "base_required": base,
            "categories": cats or [],
        }
        out = OUT_DIR / f"{platform}.json"
        out.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(
            f"  {out.relative_to(BACKEND.parent)}: {len(base)} базовых, "
            f"{len(cats or [])} категорий (source: {snapshot['source']})"
        )


if __name__ == "__main__":
    main()
