"""
Генератор XLSX v2: файлы, СТРУКТУРНО идентичные реальным шаблонам Ozon и Яндекс Маркета.

✅ v9 (приоритет эталонных шаблонов для ВСЕХ площадок):
  - Если для площадки (Яндекс Маркет, Ozon, Wildberries, Магнит) загружен эталонный
    шаблон в разделе «Шаблоны», выгрузка собирается напрямую в оригинальном файле
    площадки через fill_official_template (удаляется строка-пример и дописываются товары).
  - Если эталон ещё не загружен — используется резервная генерация книги по структуре площадки.

E-7 (неделя 4): монолит xlsx_generator.py (1455 строк) разбит на пакет:
  - columns — константы структуры и стили
  - common — общие хелперы
  - yandex / ozon / simple / aliexpress / megamarket — билдеры книг по площадкам
  - generate_export (здесь) — точка входа с приоритетом эталонных шаблонов

Резервные книги AliExpress и Мегамаркета собираются в структуре официальных
шаблонов площадок (блоки/подсказки/заголовки — aliexpress.py, шапка — megamarket.py).

Публичный API сохранён: `from services.xlsx_generator import generate_export`.
"""

import io
import zipfile

from services.xlsx_generator.aliexpress import build_aliexpress_workbook
from services.xlsx_generator.common import _slug
from services.xlsx_generator.megamarket import build_megamarket_workbook
from services.xlsx_generator.ozon import build_ozon_workbook
from services.xlsx_generator.simple import build_simple_workbook
from services.xlsx_generator.uzum import build_uzum_workbook
from services.xlsx_generator.yandex import build_yandex_workbook

__all__ = [
    "generate_export",
    "build_yandex_workbook",
    "build_ozon_workbook",
    "build_simple_workbook",
    "build_aliexpress_workbook",
    "build_megamarket_workbook",
    "build_uzum_workbook",
]


def generate_export(products: list, specs_by_category: dict, platform: str, user_id=None):
    """
    Возвращает (bytes, filename).
    ✅ Приоритет 1: шаблон площадки (Яндекс Маркет, Ozon, WB, Магнит) — R58:
       личный шаблон пользователя (если есть) приоритетнее общего эталона;
       каркас открывается, зачищается пример, заполняется товарами
       (формат 1:1 с кабинетом площадки).
    ✅ Приоритет 2 (если шаблона нет): генерация книги по структуре площадки.

    user_id (R58) — чья выгрузка: от него зависит, какое хранилище шаблонов
    спрашивать (личное users/{id}/ → общие эталоны). None — только общие
    (обратная совместимость: фоновые/сервисные вызовы без контекста).
    """
    from services.template_filler import fill_official_template, has_official_template

    # Яндекс Маркет принимает все товары разных категорий на одном листе «Список товаров»
    if platform == "yandex":
        first_cat = (
            (products[0].get("mapped_category") or products[0].get("category") or "")
            if products
            else ""
        )
        if has_official_template(first_cat, platform="yandex", user_id=user_id):
            data = fill_official_template(
                first_cat, products, spec=None, platform="yandex", user_id=user_id
            )
            return data, "yandex_market_assortment.xlsx"

        wb = build_yandex_workbook(products)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue(), "yandex_market_assortment.xlsx"

    # Uzum Market (Коммит 10): официальный .xlsm-шаблон — один файл = одна
    # категория (требование шаблона), поэтому группируем по категориям и
    # собираем каждую группу в отдельный файл (несколько категорий → ZIP).
    # Коммит 10.1: расширение следует ФАКТИЧЕСКОМУ формату — эталон на месте
    # → .xlsm с VBA; эталон недоступен → fallback-книга без макросов, это
    # честный .xlsx (MIME отдачи строится по тому же правилу, export_mime).
    if platform == "uzum":
        from services.xlsx_generator.uzum import UZUM_TEMPLATE_PATH

        groups = {}
        for p in products:
            cat = p.get("mapped_category") or p.get("category") or ""
            groups.setdefault(cat, []).append(p)

        ext = ".xlsm" if UZUM_TEMPLATE_PATH.is_file() else ".xlsx"
        files = []
        for cat, prods in groups.items():
            slug = _slug(cat or "no_category")
            files.append((f"uzum_{slug}", build_uzum_workbook(prods)))

        if len(files) == 1:
            return files[0][1], f"{files[0][0]}{ext}"

        zipbuf = io.BytesIO()
        with zipfile.ZipFile(zipbuf, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in files:
                z.writestr(f"{name}{ext}", data)
        return zipbuf.getvalue(), f"uzum_export_{len(files)}_categories.zip"

    groups = {}
    for p in products:
        cat = p.get("mapped_category") or p.get("category") or "Без категории"
        groups.setdefault(cat, []).append(p)

    files = []
    for cat, prods in groups.items():
        if has_official_template(cat, platform=platform, user_id=user_id):
            files.append(
                (
                    f"{platform}_{_slug(cat)}",
                    fill_official_template(
                        cat,
                        prods,
                        specs_by_category.get(cat),
                        platform=platform,
                        user_id=user_id,
                    ),
                )
            )
            continue
        spec = specs_by_category.get(cat)
        if platform == "ozon":
            wb = build_ozon_workbook(prods, spec)
        elif platform == "aliexpress":
            wb = build_aliexpress_workbook(prods, spec)
        elif platform == "megamarket":
            wb = build_megamarket_workbook(prods, spec)
        else:
            wb = build_simple_workbook(platform, prods, spec)
        buf = io.BytesIO()
        wb.save(buf)
        files.append((f"{platform}_{_slug(cat)}", buf.getvalue()))

    if len(files) == 1:
        return files[0][1], f"{files[0][0]}.xlsx"

    zipbuf = io.BytesIO()
    with zipfile.ZipFile(zipbuf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files:
            z.writestr(f"{name}.xlsx", data)
    return zipbuf.getvalue(), f"{platform}_export_{len(files)}_categories.zip"
