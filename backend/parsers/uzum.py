"""Парсер файлов Uzum Market (официальный .xlsm/.xlsx-шаблон «Массовое создание товаров»).

Коммит 10 «Uzum Market». Источник структуры — закоммиченный эталон
backend/static/templates/uzum_official.xlsm (файл официального шаблона
Uzum, снятый из кабинета; заполнен сторонним генератором ACM, собирающим
карточки строго в официальном формате). Структура НЕ выдумана:
лист «Лист1», шапка в строке 2, подсказки в строке 3, данные с строки 4,
селектор категории в C1 («Полный > путь | id»), один файл = одна
категория (инструкция шаблона, п. 4.1).

Smart-detect: связка «Группировка SKU» + «ИКПУ» уникальна для Uzum —
по ней площадка отличается от Ozon/WB/Яндекса в детекторе публичного
контура (_HEADER_MARKERS).

Импорт — «источник»: файл Uzum разбирается в общую модель товаров
(русские поля приоритетны, узбекские — в атрибуты), ИКПУ кладётся в
okpd_code (слот классификационного кода товара).
"""

import logging
import re

from parsers.base import BaseFileParser, ParseResult
from parsers.tables import open_safe_workbook

logger = logging.getLogger(__name__)

# Нормализованные ключи колонок эталона (строка 2). Латинские суффиксы
# ru/uz выживают при нормализации и РАЗЛИЧАЮТ RU/UZ-пары — но визуально
# кириллическое «ру/уз» неотличимо от латинского «ru/uz», поэтому суффиксы
# склеиваем из ЯВНО ascii-констант (защита от lookalike-опечаток).
# Матчинг: сначала точное равенство, затем префикс (для «Группировка SKU
# (до 100 символов)» → «группировкаskuдо100символов»).
_RU = "ru"  # noqa: RUF001 — латинские суффиксы шаблона Uzum
_UZ = "uz"  # noqa: RUF001
UZUM_COLUMN_KEYS = {
    "name_ru": "названиетовара" + _RU,
    "name_uz": "названиетовара" + _UZ,
    "seller_id": "идентификаторотпродавца",
    "grouping": "группировкаsku",
    "category_name": "названиекатегории",
    "category_id": "idкатегории",
    "brand": "бренд",
    "model": "модель",
    "country": "странапроизводства",
    "desc_ru": "описаниетовара" + _RU,
    "desc_uz": "описаниетовара" + _UZ,
    "short_ru": "краткоеописание" + _RU,
    "short_uz": "краткоеописание" + _UZ,
    "composition_ru": "состав" + _RU,
    "composition_uz": "состав" + _UZ,
    "photos": "ссылкинафото",
    "barcode": "штрихкод",
    "ikpu": "икпу",
    "color": "цвет",
    "size": "размер",
    "price": "ценапродажи" + "som",
    "price_old": "ценадоскидки" + "som",
    "weight": "весг",
    "height": "высотамм",
    "width": "ширинамм",
    "length": "длинамм",
}

# Сигнатура шапки Uzum: уникальные колонки шаблона
UZUM_DETECT_KEYS = ("группировкаsku", "икпу", "названиетовара" + _RU)


def norm_header(value) -> str:
    """Нормализация заголовка: нижний регистр, только буквы/цифры, без «*»."""
    return re.sub(r"[^a-zа-я0-9]", "", str(value or "").lower().rstrip("*"))


def detect_uzum(headers: list) -> bool:
    """Шапка похожа на шаблон Uzum: «Группировка SKU», «ИКПУ», «Название товара RU»."""
    norms = {norm_header(h) for h in headers if h is not None}
    return all(any(n == k or n.startswith(k) for n in norms) for k in UZUM_DETECT_KEYS)


def match_columns(headers: list) -> dict[str, int]:
    """Карта «ключ → индекс колонки» по строке шапки (точное, затем префикс)."""
    norms = [norm_header(h) for h in headers]
    col_map: dict[str, int] = {}
    for key, target in UZUM_COLUMN_KEYS.items():
        for idx, n in enumerate(norms):
            if n and n == target and idx not in col_map.values():
                col_map[key] = idx
                break
        else:
            for idx, n in enumerate(norms):
                if (
                    n
                    and len(n) > len(target)
                    and n.startswith(target)
                    and idx not in col_map.values()
                ):
                    col_map[key] = idx
                    break
    return col_map


def _to_int(value) -> int | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return int(float(str(value).replace(",", ".").strip()))
    except (TypeError, ValueError):
        return None


def _to_float(value) -> float:
    if value is None:
        return 0.0
    try:
        return float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return 0.0


class UzumFileParser(BaseFileParser):
    """Парсер официального шаблона Uzum Market (.xlsm/.xlsx, лист «Лист1»)."""

    supported_formats = ["xlsx", "csv"]

    @property
    def platform(self) -> str:
        return "uzum"

    def parse(self, file_content: bytes, file_type: str) -> ParseResult:
        result = ParseResult()
        try:
            wb = open_safe_workbook(file_content)
        except ValueError as e:
            result.errors.append({"row": 0, "error": str(e)})
            return result

        found = self._find_data_sheet(wb)
        if found is None:
            result.errors.append(
                {"row": 0, "error": "Файл не похож на шаблон Uzum (шапка «Лист1» не найдена)"}
            )
            wb.close()
            return result
        ws, header_idx, col_map, category = found

        result.total_rows = 0
        # Данные — со строки после шапки и строки-подсказок (шапка 2, подсказки 3)
        for r_idx, row in enumerate(
            ws.iter_rows(min_row=header_idx + 2, values_only=True),
            start=header_idx + 2,
        ):
            values = list(row)
            if not any(v is not None and str(v).strip() for v in values):
                continue

            def cell(key: str, _values=values):
                idx = col_map.get(key)
                return _values[idx] if idx is not None and idx < len(_values) else None

            name = str(cell("name_ru") or cell("name_uz") or "").strip()
            sku = str(cell("seller_id") or cell("grouping") or "").strip()

            # строки-подсказки шаблона («✅ Обязательно …») — пропускаем
            hint_blob = f"{name} {sku}".lower()
            if "обязательно" in hint_blob or "необязательно" in hint_blob:
                continue
            if not name and not sku:
                continue

            price = _to_float(cell("price"))
            photos = [
                p.strip()
                for p in re.split(r"[;,\s]+", str(cell("photos") or ""))
                if p.strip().startswith(("http://", "https://"))
            ]

            attributes = []
            for key, label in (
                ("name_uz", "Название UZ"),
                ("desc_uz", "Описание UZ"),
                ("short_ru", "Краткое описание RU"),
                ("short_uz", "Краткое описание UZ"),
                ("composition_ru", "Состав RU"),
                ("composition_uz", "Состав UZ"),
                ("color", "Цвет"),
                ("size", "Размер"),
                ("country", "Страна производства"),
                ("model", "Модель"),
                ("grouping", "Группировка SKU"),
            ):
                v = cell(key)
                if v is not None and str(v).strip():
                    attributes.append({"name": label, "value": str(v).strip()})

            product = {
                "external_id": sku or f"IMP-{r_idx}",
                "sku": sku or f"IMP-{r_idx}",
                "name": name or f"Товар {r_idx}",
                "price": price,
                "description": str(cell("desc_ru") or cell("desc_uz") or "").strip(),
                "brand": str(cell("brand") or "").strip(),
                "barcode": str(cell("barcode") or "").strip(),
                # ИКПУ — классификационный код (аналог ТН ВЭД): окпд-слот товара
                "okpd_code": str(cell("ikpu") or "").strip(),
                # категория файла (селектор C1) приоритетнее колонки E
                "category": category or str(cell("category_name") or "").strip(),
                "stock": 10,
                "photos": photos,
                "weight_grams": _to_int(cell("weight")),
                "package_weight_grams": _to_int(cell("weight")),
                "package_height_mm": _to_int(cell("height")),
                "package_width_mm": _to_int(cell("width")),
                "package_length_mm": _to_int(cell("length")),
                "attributes": attributes,
                "variants": [],
            }
            result.products.append(product)
            result.imported += 1
            result.total_rows += 1

        wb.close()
        return result

    def _find_data_sheet(self, wb):
        """Лист с шапкой Uzum: (ws, строка шапки, карта колонок, категория C1)."""
        for ws in wb.worksheets:
            if ws.sheet_state != "visible":
                continue
            # read-only лист: доступ по индексу дорог, шапку снимаем одним
            # iter_rows (строки 1–6 — селектор C1, шапка, подсказки)
            top_rows = list(ws.iter_rows(min_row=1, max_row=6, values_only=True))
            for header_idx, row in enumerate(top_rows, start=1):
                headers = [h for h in row if h is not None]
                if not headers or not detect_uzum(row):
                    continue
                col_map = match_columns(row)
                # категория файла — селектор C1 («Полный > путь | id»), строка 1
                category = ""
                if top_rows:
                    first = top_rows[0]
                    c1 = first[2] if len(first) > 2 else None
                    if isinstance(c1, str) and "|" in c1:
                        category = c1.rsplit("|", 1)[0].strip()
                return ws, header_idx, col_map, category
        return None
