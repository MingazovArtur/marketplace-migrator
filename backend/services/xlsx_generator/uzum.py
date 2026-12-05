"""Генератор выгрузки Uzum Market: заполнение официального .xlsm-шаблона.

Коммит 10 «Uzum Market». Приоритет — ЭТАЛОН: закоммиченный официальный
шаблон Uzum (static/templates/uzum_official.xlsm, .xlsm с VBA-макросами
подгрузки фильтров). Мы открываем его как каркас (keep_vba=True — макросы,
выпадающие списки, скрытые словари и инструкции остаются 100%
оригинальными), выставляем селектор категории в C1 и дописываем товары
в строки 4+. Одна выгрузка = одна категория (требование шаблона Uzum,
инструкция п. 4.1) — группировку по категориям делает generate_export.

Резерв (эталон недоступен в рантайме): книга по структуре снапшота
(frontend/content/seo/attrs/uzum.json + UZUM_COLUMNS) без VBA — .xlsx.

Особенности шаблона Uzum (из эталона, НЕ выдумано):
  - строка 2 — шапка (30 колонок A:AD), строка 3 — подсказки, данные с 4-й;
  - RU+UZ пары полей (название/описание/краткое/состав): UZ обязательны,
    при переносе из RU-каталогов подставляем RU-текст (warning валидатора);
  - ИКПУ — классификационный код Узбекистана (tasnif.soliq.uz), 16–18 цифр;
  - цены — целые сумы UZS без множителя (PRICE_RULES["uzum"] = 1.0);
  - фото — ссылки через «; » (первое — главное), JPEG/PNG/WebP до 5 МБ;
  - вес в граммах, габариты в миллиметрах — обязательны;
  - фильтры категории (колонки AE+) подгружает макрос при выборе категории
    в кабинете — их НЕ заполняем (warning валидатора с fix_hint).

Все строки из пользовательских данных пишутся через safe_cell (Коммит 8,
F1: formula-injection guard).
"""

import hashlib
import io
import logging
import re
import zipfile
from pathlib import Path

from openpyxl import Workbook, load_workbook

from services.xlsx_safe import safe_cell

logger = logging.getLogger(__name__)

# Эталон официального шаблона Uzum (.xlsm с VBA-макросами фильтров):
# backend/static/templates/uzum_official.xlsm
UZUM_TEMPLATE_PATH = (
    Path(__file__).resolve().parent.parent.parent / "static" / "templates" / "uzum_official.xlsm"
)

# Данные в эталоне начинаются с этой строки (1 — селектор, 2 — шапка, 3 — подсказки)
UZUM_FIRST_DATA_ROW = 4

# Шапка листа «Лист1» эталона (строка 2): (заголовок, ключ, обязателен)
UZUM_COLUMNS = [
    ("Название товара RU*", "name_ru", True),
    ("Идентификатор от продавца", "seller_id", False),
    ("Название товара UZ*", "name_uz", True),
    ("Группировка SKU (до 100 символов)*", "grouping", True),
    ("Название категории*", "category_name", True),
    ("id категории*", "category_id", True),
    ("Бренд*", "brand", True),
    ("Модель", "model", False),
    ("Страна производства*", "country", True),
    ("Описание товара RU*", "desc_ru", True),
    ("Описание товара UZ*", "desc_uz", True),
    ("Краткое описание RU*", "short_ru", True),
    ("Краткое описание UZ*", "short_uz", True),
    ("Состав RU", "composition_ru", False),
    ("Состав UZ", "composition_uz", False),
    ("Инструкция по уходу и эксплуатации RU", "care_ru", False),
    ("Инструкция по уходу и эксплуатации UZ", "care_uz", False),
    ("Размерная сетка RU", "size_grid_ru", False),
    ("Размерная сетка UZ", "size_grid_uz", False),
    ("Ссылки на фото*", "photos", True),
    ("Штрихкод", "barcode", False),
    ("ИКПУ*", "ikpu", True),
    ("Цвет", "color", False),
    ("Размер", "size", False),
    ("Цена продажи (som)*", "price", True),
    ("Цена до скидки (som)*", "price_old", True),
    ("Вес (г)*", "weight", True),
    ("Высота (мм)*", "height", True),
    ("Ширина (мм)*", "width", True),
    ("Длина (мм)*", "length", True),
]

# Индексы колонок эталона (A=1 … AD=30), ключ → номер колонки
_COL_INDEX = {key: i + 1 for i, (_h, key, _r) in enumerate(UZUM_COLUMNS)}

# Бренд «без бренда» из словаря эталона (Лист3, колонка «Бренды»)
UZUM_NO_BRAND = "Отсутствует бренд"

# ИКПУ: классификатор tasnif.soliq.uz — 16–18 цифр (подсказка шаблона
# говорит «16 символов», реальные коды классификатора — 17; берём диапазон)
IKPU_RE = re.compile(r"^\d{16,18}$")


def ikpu_of(product: dict) -> str:
    """ИКПУ товара: окпд-слот (куда парсер кладёт ИКПУ) или атрибут «ИКПУ»."""
    direct = str(product.get("okpd_code") or "").strip()
    if direct:
        return direct
    for a in product.get("attributes") or []:
        if str(a.get("name", "")).strip().upper() in ("ИКПУ", "IKPU", "SPIC"):
            return str(a.get("value") or "").strip()
    return ""


def country_of(product: dict) -> str:
    for a in product.get("attributes") or []:
        if str(a.get("name", "")).strip().lower().startswith("страна"):
            return str(a.get("value") or "").strip()
    return ""


def color_of(product: dict) -> str:
    for a in product.get("attributes") or []:
        if str(a.get("name", "")).strip().lower() == "цвет":
            return str(a.get("value") or "").strip()
    return ""


# ------------------------- Коммит 10.1: принятые отклонения -------------------------

# UZ-поля шаблона, куда при отсутствии перевода подставляется русский текст
# (_ru_fallback). Ключ = колонка UZUM_COLUMNS, атрибут — имя атрибута товара.
UZ_PLACEHOLDER_FIELDS = (
    ("name_uz", "название uz"),
    ("desc_uz", "описание uz"),
    ("short_uz", "краткое описание uz"),
    ("composition_uz", "состав uz"),
)


def uz_placeholder_columns(product: dict) -> list[str]:
    """UZ-колонки, в которые вместо узбекского текста попадёт русский.

    Реестр отклонений №3 (Коммит 10.1): перенос из RU-каталогов почти всегда
    идёт без узбекского перевода — шаблон Uzum требует UZ-поля, поэтому
    генератор подставляет русский текст. Счётчик таких товаров уходит в
    отчёт выгрузки (uz_placeholder_count) с fix_hint «переведите».
    """
    attrs = {
        str(a.get("name", "")).strip().lower(): str(a.get("value") or "").strip()
        for a in (product.get("attributes") or [])
    }
    return [key for key, uz_attr in UZ_PLACEHOLDER_FIELDS if not attrs.get(uz_attr)]


def uzum_macros_intact(data: bytes) -> bool:
    """Integrity-гейт (Коммит 10.1): vbaProject.bin выгрузки == эталону.

    Официальные макросы Uzum (подгрузка фильтров категории) — часть
    принимающего контура кабинета: их нельзя ни модифицировать, ни
    подменять. Сверяем sha256 xl/vbaProject.bin выгрузки с эталоном
    uzum_official.xlsm. Любое расхождение = файл собран не из эталона.
    Генератор макросы не исполняет и не трогает (openpyxl хранит
    vbaProject.bin как непрозрачный блоб при keep_vba=True) — этот чек
    закрепляет контракт тестом (CI падает на подменённом vba).
    """
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            ours = hashlib.sha256(z.read("xl/vbaProject.bin")).hexdigest()
        with zipfile.ZipFile(UZUM_TEMPLATE_PATH) as z:
            ref = hashlib.sha256(z.read("xl/vbaProject.bin")).hexdigest()
        return ours == ref
    except (KeyError, zipfile.BadZipFile, OSError, FileNotFoundError):
        return False


# ------------------------- Категории эталона -------------------------

_category_index_cache: dict | None = None


def load_uzum_categories() -> dict:
    """Индексы категорий Uzum из эталона (Лист2, колонка AZ «путь | id»).

    Возвращает {'path': {путь: (путь, id)}, 'root': {имя корня: (путь, id)},
    'leaf': {лист: (путь, id)}}. Кэшируется на процесс: 5,3 тыс. категорий
    читаются один раз. Приоритет разрешения: точный путь → корень → лист
    (имена листьев повторяются в разных ветках — «Обувь» есть и в корне,
    и в зоотоварах; корень выигрывает, т.к. маппер категорий возвращает
    имена корней/верхних уровней).
    """
    global _category_index_cache
    if _category_index_cache is not None:
        return _category_index_cache
    by_path: dict[str, tuple[str, str]] = {}
    by_root: dict[str, tuple[str, str]] = {}
    by_leaf: dict[str, tuple[str, str]] = {}
    try:
        wb = load_workbook(UZUM_TEMPLATE_PATH, read_only=True, data_only=True)
        ws = wb["Лист2"]
        for row in ws.iter_rows(min_col=52, max_col=52, values_only=True):
            v = row[0] if row else None
            if isinstance(v, str) and "|" in v:
                path, _, cat_id = v.rpartition("|")
                path, cat_id = path.strip(), cat_id.strip()
                if path and cat_id.isdigit():
                    leaf = path.split(" > ")[-1]
                    by_path.setdefault(path, (path, cat_id))
                    if leaf == path:  # корень дерева
                        by_root.setdefault(leaf, (path, cat_id))
                    by_leaf.setdefault(leaf, (path, cat_id))
        wb.close()
    except Exception as e:  # pragma: no cover — эталон повреждён/отсутствует
        logger.error("Uzum: не удалось прочитать категории эталона: %s", e)
    _category_index_cache = {"path": by_path, "root": by_root, "leaf": by_leaf}
    return _category_index_cache


def resolve_uzum_category(category: str) -> tuple[str, str]:
    """Категория товара → (полный путь Uzum, id категории) из эталона.

    Приоритет: точный полный путь → корень дерева → имя листа (первое
    совпадение). Не нашли — ValueError с внятным текстом (валидатор
    заранее блокирует такие товары).
    """
    cat = (category or "").strip()
    if not cat:
        raise ValueError("Категория Uzum не выбрана (нет mapped_category у товара)")
    index = load_uzum_categories()
    if cat in index["path"]:
        return index["path"][cat]
    if cat in index["root"]:
        return index["root"][cat]
    if cat in index["leaf"]:
        return index["leaf"][cat]
    key = re.sub(r"\s+", " ", cat.lower())
    for source in ("path", "root", "leaf"):
        for name, pair in index[source].items():
            if re.sub(r"\s+", " ", name.lower()) == key:
                return pair
    raise ValueError(
        f"Категория «{cat}» не найдена в дереве категорий Uzum — "
        "выберите категорию из списка Uzum на странице категорий"
    )


# ------------------------- Значения строки товара -------------------------


def _ru_fallback(ru: str, uz: str) -> str:
    """UZ-поле: узбекский текст, при отсутствии — русский (warning валидатора)."""
    return (uz or "").strip() or (ru or "").strip()


def _group_key(product: dict) -> str:
    """Группировка SKU: связывает вариации в один товар (колонка D шаблона)."""
    for a in product.get("attributes") or []:
        if "группировка" in str(a.get("name", "")).lower():
            return str(a.get("value") or "").strip()[:100]
    base = product.get("sku") or product.get("external_id") or f"ID{product.get('id')}"
    return str(base)[:100]


def uzum_row_values(product: dict, category_path: str, category_id: str) -> dict:
    """Значения колонок A:AD для одного товара (ключи UZUM_COLUMNS)."""
    price = int(round(float(product.get("price") or 0)))
    old_price = price
    for a in product.get("attributes") or []:
        if "ценадоскидки" in re.sub(r"[^a-zа-я0-9]", "", str(a.get("name", "")).lower()):
            try:
                old_price = int(round(float(a.get("value"))))
            except (TypeError, ValueError):
                old_price = price
    if old_price < price:  # зачёркнутая не меньше цены продажи — иначе нет смысла
        old_price = price

    weight = product.get("package_weight_grams") or product.get("weight_grams")
    height = product.get("package_height_mm")
    width = product.get("package_width_mm")
    length = product.get("package_length_mm")
    photos = "; ".join(str(u) for u in (product.get("photos") or [])[:15])

    name_ru = (product.get("name") or "").strip()
    desc_ru = (product.get("description") or "").strip()

    attrs = {
        str(a.get("name", "")).strip().lower(): str(a.get("value") or "").strip()
        for a in product.get("attributes") or []
    }
    name_uz = attrs.get("название uz", "")
    desc_uz = attrs.get("описание uz", "")
    short_ru = attrs.get("краткое описание ru", "")
    short_uz = attrs.get("краткое описание uz", "")
    comp_ru = attrs.get("состав ru", "")
    comp_uz = attrs.get("состав uz", "")

    return {
        "name_ru": name_ru,
        "seller_id": (product.get("sku") or product.get("external_id") or "")[:100],
        "name_uz": _ru_fallback(name_ru, name_uz),
        "grouping": _group_key(product),
        "category_name": category_path.split(" > ")[-1],
        "category_id": category_id,
        "brand": (product.get("brand") or "").strip() or UZUM_NO_BRAND,
        "model": attrs.get("модель", ""),
        "country": country_of(product),
        "desc_ru": desc_ru,
        "desc_uz": _ru_fallback(desc_ru, desc_uz),
        "short_ru": short_ru,
        "short_uz": _ru_fallback(short_ru, short_uz),
        "composition_ru": comp_ru,
        "composition_uz": _ru_fallback(comp_ru, comp_uz),
        "care_ru": "",
        "care_uz": "",
        "size_grid_ru": "",
        "size_grid_uz": "",
        "photos": photos,
        "barcode": str(product.get("barcode") or "").strip(),
        "ikpu": ikpu_of(product),
        "color": color_of(product),
        "size": attrs.get("размер", ""),
        "price": price,
        "price_old": old_price,
        "weight": weight,
        "height": height,
        "width": width,
        "length": length,
    }


# ------------------------- Сборка книг -------------------------


def build_uzum_workbook(products: list) -> bytes:
    """Выгрузка одной категории: эталон .xlsm + товары (VBA сохраняется).

    Возвращает байты .xlsm. Категорию берём из первого товара и проверяем
    единообразие (один файл = одна категория, требование Uzum).
    """
    if not products:
        raise ValueError("Нет товаров для выгрузки на Uzum")

    category = (products[0].get("mapped_category") or products[0].get("category") or "").strip()
    for p in products[1:]:
        other = (p.get("mapped_category") or p.get("category") or "").strip()
        if other and other != category:
            raise ValueError(
                "Uzum принимает файлы только одной категории — "
                "разделите товары по категориям (сплошная выгрузка делает это сама)"
            )

    category_path, category_id = resolve_uzum_category(category)

    if not UZUM_TEMPLATE_PATH.is_file():
        logger.warning("Uzum: эталон %s не найден — резервная книга без VBA", UZUM_TEMPLATE_PATH)
        return build_uzum_fallback_workbook(products, category_path, category_id)

    wb = load_workbook(UZUM_TEMPLATE_PATH, keep_vba=True)
    ws = wb["Лист1"]

    # селектор категории (C1) — «Полный > путь | id»
    safe_cell(ws, row=1, column=3, value=f"{category_path} | {category_id}")

    for offset, product in enumerate(products):
        row = UZUM_FIRST_DATA_ROW + offset
        values = uzum_row_values(product, category_path, category_id)
        for key, value in values.items():
            col = _COL_INDEX[key]
            # числа пишутся как есть (int/None), строки — через formula-guard
            if value is None or value == "":
                continue  # необязательные поля не трогаем (стили эталона живут)
            safe_cell(ws, row=row, column=col, value=value)

    buf = io.BytesIO()
    wb.save(buf)
    logger.info(
        "📤 Uzum: выгрузка %d SKU в категории «%s» (эталон .xlsm)", len(products), category_path
    )
    data = buf.getvalue()
    # Инвариант эталонного пути (Коммит 10.1): макросы не тронуты
    if not uzum_macros_intact(data):
        logger.error("Uzum: vbaProject.bin выгрузки отличается от эталона — файл не выдаём")
        raise ValueError(
            "Целостность макросов шаблона Uzum нарушена (vbaProject.bin != эталон) — "
            "обратитесь в поддержку"
        )
    return data


def build_uzum_fallback_workbook(products: list, category_path: str, category_id: str) -> bytes:
    """Резервная книга по структуре снапшота (без эталона/VBA): .xlsx.

    Лист «Лист1» со шапкой UZUM_COLUMNS, строки-товары, лист «Инструкция».
    Кабинет Uzum принимает и обычный .xlsx со структурой шаблона — но
    выпадающие списки/макросы фильтров в нём не работают, поэтому основная
    дорога — эталон.
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "Лист1"
    for col_idx, (header, _key, _required) in enumerate(UZUM_COLUMNS, start=1):
        safe_cell(ws, row=1, column=col_idx, value=header)
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = max(
            14, min(40, len(header) + 4)
        )

    for offset, product in enumerate(products):
        row = 2 + offset
        values = uzum_row_values(product, category_path, category_id)
        for key, value in values.items():
            if value is None or value == "":
                continue
            safe_cell(ws, row=row, column=_COL_INDEX[key], value=value)

    instr = wb.create_sheet("Инструкция")
    instructions = [
        "Файл выгрузки Uzum Market (резервная структура без макросов шаблона).",
        "1. Основной формат — официальный .xlsm-шаблон Uzum (backend/static/templates).",
        "2. Одна выгрузка = одна категория; селектор категории в файле не нужен.",
        f"3. Категория этой выгрузки: {category_path} (id {category_id}).",
        "4. Обязательные поля отмечены «*» в заголовках колонок.",
        "5. ИКПУ берите в классификаторе https://tasnif.soliq.uz (16–18 цифр).",
        "6. Фильтры категории заполните в кабинете Uzum после загрузки.",
    ]
    for i, text in enumerate(instructions, start=1):
        safe_cell(instr, row=i, column=1, value=text)
    instr.column_dimensions["A"].width = 90

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def uzum_flat_rows(products: list) -> list[dict]:
    """Плоские строки для предпросмотра (build_rows) и шаблона-примера."""
    rows = []
    for p in products:
        category = (p.get("mapped_category") or p.get("category") or "").strip()
        try:
            path, _cat_id = resolve_uzum_category(category) if category else ("", "")
        except ValueError:
            path = category
        rows.append(
            {
                "Название товара RU*": (p.get("name") or "").strip(),
                "Артикул": p.get("sku") or p.get("external_id") or "",
                "Категория Uzum": path or category,
                "ИКПУ*": ikpu_of(p),
                "Цена продажи (som)*": int(round(float(p.get("price") or 0))),
                "Вес (г)*": p.get("package_weight_grams") or p.get("weight_grams") or "",
                "Ссылки на фото*": "; ".join(str(u) for u in (p.get("photos") or [])[:3]),
            }
        )
    return rows


def uzum_example_products() -> list[dict]:
    """Товары-примеры для эндпоинта шаблона (реальная категория эталона)."""
    return [
        {
            "id": 1,
            "name": "Лоферы женские, кожаные",
            "sku": "LOFERY-BLK-36",
            "price": 289000,
            "description": "Классические лоферы без шнурков — легко надеваются и снимаются.",
            "brand": "Отсутствует бренд",
            "category": "Обувь > Женская обувь > Лоферы",
            "mapped_category": "Обувь > Женская обувь > Лоферы",
            "barcode": "",
            "okpd_code": "09603011009000000",
            "photos": ["https://example.com/photo1.jpg", "https://example.com/photo2.jpg"],
            "package_weight_grams": 800,
            "package_height_mm": 120,
            "package_width_mm": 300,
            "package_length_mm": 320,
            "attributes": [
                {"name": "Страна производства", "value": "Китай"},
                {"name": "Цвет", "value": "Чёрный"},
                {"name": "Размер", "value": "36"},
            ],
            "variants": [],
        }
    ]
