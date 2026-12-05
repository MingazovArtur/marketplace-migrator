"""Коммит 10 (Uzum): парсер официального .xlsm-шаблона Uzum Market.

Проверяется на ЗАКОММИЧЕННОМ эталоне static/templates/uzum_official.xlsm
(реальная структура кабинета Uzum — файл, снятый из кабинета): smart-detect
по «Группировка SKU» + «ИКПУ», шапка в строке 2, подсказки в строке 3,
данные с 4-й, селектор категории C1.
"""

from pathlib import Path

from openpyxl import Workbook

from parsers.factory import parse_file
from parsers.factory._registry import PARSERS
from parsers.uzum import detect_uzum, match_columns

TEMPLATE = Path(__file__).resolve().parent.parent / "static" / "templates" / "uzum_official.xlsm"


def _template_bytes() -> bytes:
    assert TEMPLATE.is_file(), f"эталон Uzum не закоммичен: {TEMPLATE}"
    return TEMPLATE.read_bytes()


def test_etalon_registered_and_detectable():
    """Эталонный файл детектится как uzum по сигнатуре шапки."""
    assert "uzum" in PARSERS
    assert detect_uzum(
        ["Название товара RU*", "Группировка SKU (до 100 символов)*", "ИКПУ*", "Цвет"]
    )
    # чужие шапки не детектятся
    assert not detect_uzum(["Баркод", "Наименование", "Цена"])
    assert not detect_uzum(["Offer ID", "Название", "Предельная цена без акций, руб"])


def test_parse_official_template():
    """Эталон (пустой каркас) парсится без ошибок: 0 товаров, не unknown."""
    result = parse_file(_template_bytes(), "uzum", "xlsx")
    assert result.errors == []
    assert result.products == []


def _filled_template() -> bytes:
    """Эталон + строка-пример (как файл, выгруженный из кабинета Uzum)."""
    import io

    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(_template_bytes()), keep_vba=False)
    ws = wb["Лист1"]
    row = {
        1: "Лоферы женские",  # Название RU
        2: "LOFERY-36",  # Идентификатор от продавца
        3: "Ayol loferlari",  # Название UZ
        4: "LOFERY",  # Группировка SKU
        5: "Лоферы",  # Название категории
        6: "12345",  # id категории
        7: "Отсутствует бренд",
        9: "Китай",
        10: "Классические лоферы без шнурков.",
        11: "Klassik loferlar.",
        20: "https://img.example.com/1.jpg; https://img.example.com/2.jpg",
        21: "4600123456789",
        22: "09603011009000000",  # ИКПУ
        23: "Чёрный",
        24: "36",
        25: 289000,
        26: 349000,
        27: 800,
        28: 120,
        29: 300,
        30: 320,
    }
    for col, val in row.items():
        ws.cell(row=4, column=col, value=val)
    import io

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_filled_uzum_file():
    """Заполненный шаблон разбирается в общую модель товара."""
    result = parse_file(_filled_template(), "uzum", "xlsx")
    assert result.errors == []
    assert result.imported == 1

    p = result.products[0]
    assert p["name"] == "Лоферы женские"
    assert p["sku"] == "LOFERY-36"
    assert p["price"] == 289000.0
    assert p["brand"] == "Отсутствует бренд"
    assert p["barcode"] == "4600123456789"
    # ИКПУ кладётся в окпд-слот (аналог ТН ВЭД)
    assert p["okpd_code"] == "09603011009000000"
    # категория — из селектора C1 эталона («Обувь > Женская обувь > Лоферы»)
    assert p["category"] == "Обувь > Женская обувь > Лоферы"
    # фото — список из ссылки через «;»
    assert p["photos"] == [
        "https://img.example.com/1.jpg",
        "https://img.example.com/2.jpg",
    ]
    # вес/габариты — в граммах/миллиметрах
    assert p["package_weight_grams"] == 800
    assert p["package_height_mm"] == 120
    assert p["package_width_mm"] == 300
    assert p["package_length_mm"] == 320
    # UZ-поля и цвет/размер — в атрибутах
    attr_names = {a["name"] for a in p["attributes"]}
    assert {"Название UZ", "Цвет", "Размер", "Страна производства"} <= attr_names


def test_foreign_template_not_detected_as_uzum():
    """Чужой шаблон (Ozon-like) не парсится uzum-парсером."""
    from parsers.base import ParseResult  # noqa: F401

    wb = Workbook()
    ws = wb.active
    headers = ["Offer ID", "Название", "Цена", "Ссылка на фото"]
    for col, h in enumerate(headers, start=1):
        ws.cell(row=1, column=col, value=h)
    ws.cell(row=2, column=1, value="123")
    ws.cell(row=2, column=2, value="Товар")
    ws.cell(row=2, column=3, value=990)
    import io

    buf = io.BytesIO()
    wb.save(buf)

    result = parse_file(buf.getvalue(), "uzum", "xlsx")
    # парсер не находит шапку Uzum — честная ошибка, пустой результат
    assert result.products == []
    assert result.errors


def test_match_columns_ru_uz_disambiguation():
    """RU/UZ-пары колонок разводятся по латинскому суффиксу после нормализации."""
    headers = [
        "Название товара RU*",
        "Название товара UZ*",
        "Описание товара RU*",
        "Описание товара UZ*",
        "Краткое описание RU*",
        "Краткое описание UZ*",
        "Состав RU",
        "Состав UZ",
        "Размер",
        "Размерная сетка RU",
        "Группировка SKU (до 100 символов)*",
    ]
    col_map = match_columns(headers)
    assert col_map["name_ru"] != col_map["name_uz"]
    assert col_map["desc_ru"] != col_map["desc_uz"]
    assert col_map["short_ru"] != col_map["short_uz"]
    assert col_map["composition_ru"] != col_map["composition_uz"]
    # «Размер» — точное совпадение, не «Размерная сетка RU»
    assert headers[col_map["size"]] == "Размер"
    # «Группировка SKU (до 100 символов)» — префиксное совпадение
    assert headers[col_map["grouping"]].startswith("Группировка SKU")


def test_hint_rows_skipped():
    """Строка-подсказка шаблона («✅ Обязательно…») не становится товаром."""
    import io

    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(_template_bytes()))
    ws = wb["Лист1"]
    ws.cell(row=4, column=1, value="✅ Обязательно\n\nУкажите название товара на русском")
    ws.cell(row=4, column=2, value="подсказка")

    buf = io.BytesIO()
    wb.save(buf)

    result = parse_file(buf.getvalue(), "uzum", "xlsx")
    assert result.products == []
