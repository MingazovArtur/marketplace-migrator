"""Р24: гарантия, что разбиение parsers/yandex.py (342 строки) на пакет
сохранило публичный API и поведение.

Импортёр один — parsers/factory (реестр PARSERS): `from parsers.yandex
import YandexFileParser` (не менялся); через фасад `from parsers import
parse_file / preview_file / get_parser` (routers/import_router) — те же
объекты.
"""

import io

import openpyxl

import parsers.yandex as pkg
from parsers.yandex._parser import YandexFileParser as from_parser
from parsers.yandex._support import (
    YANDEX_SKIP_MARKERS as from_support_markers,
)
from parsers.yandex._support import (
    _cm_to_mm as from_support_cm,
)
from parsers.yandex._support import (
    _kg_to_grams as from_support_kg,
)
from parsers.yandex._support import (
    _parse_yandex_characteristics as from_support_chars,
)


def test_public_api_preserved():
    assert pkg.YandexFileParser is from_parser
    assert pkg.YANDEX_SKIP_MARKERS is from_support_markers
    assert pkg._cm_to_mm is from_support_cm
    assert pkg._kg_to_grams is from_support_kg
    assert pkg._parse_yandex_characteristics is from_support_chars
    public = {n for n in dir(pkg) if not n.startswith("_")}
    assert public == {"YandexFileParser", "YANDEX_SKIP_MARKERS"}


def test_skip_markers_cover_service_rows():
    # маркеры строки-подсказки (строка 3) шаблона — служебные тексты
    assert "значение поля выгружено" in from_support_markers
    assert "заполняется автоматически" in from_support_markers
    # R55: маркеры строки-примера из SKIP удалены — пример больше не
    # отбрасывается молча (детект — _is_yandex_example_row, логика в парсере)
    assert "дрель makita 6413 безударная" not in from_support_markers
    assert "http://example-shop.ru/" not in from_support_markers


def test_example_row_detector_r55():
    """R55: детект примера — узкая пара SKU+название.

    Строка, в которой пользователь поменял SKU ИЛИ название, — уже его
    товар (сам Яндекс создал бы её в каталоге), а не пример.
    """
    from parsers.yandex._support import _is_yandex_example_row

    # канонический пример шаблона
    assert _is_yandex_example_row("123456", "Дрель Makita 6413 безударная\n")
    # пользовательские вариации — НЕ пример
    assert not _is_yandex_example_row("MY-1", "Дрель Makita 6413 безударная")
    assert not _is_yandex_example_row("123456", "Перфоратор Bosch GBH 2-26")
    assert not _is_yandex_example_row("", "")


def test_unit_converters():
    assert from_support_cm("65.55") == 656
    assert from_support_cm("65,55") == 656
    assert from_support_cm("0") is None
    assert from_support_cm("-5") is None
    assert from_support_cm("abc") is None
    assert from_support_cm("") is None
    assert from_support_kg("1.001") == 1001
    assert from_support_kg("0.5") == 500
    assert from_support_kg(None) is None


def test_parse_characteristics_format():
    assert from_support_chars("Цвет|Красный") == [{"name": "Цвет", "value": "Красный"}]
    # третья часть — единица измерения, приклеивается к значению
    assert from_support_chars("Длина|100|см") == [{"name": "Длина", "value": "100 см"}]
    # мусор и пустота отбрасываются
    assert from_support_chars("мусор; ; Цвет|Красный") == [{"name": "Цвет", "value": "Красный"}]
    assert from_support_chars("") == []
    assert from_support_chars(None) == []


def _ym_xlsx(rows: list[list], sheet: str = "Список товаров") -> bytes:
    """Собирает XLSX как шаблон Яндекс Маркета: строка 1 — пустая, строка 2 — шапка."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append([])  # строка 1: под группой
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


HEADERS = [
    "Ваш SKU *",
    "Название товара *",
    "Ссылка на изображение *",
    "Описание товара *",
    "Категория на Маркете *",
    "Бренд *",
    "Штрихкод *",
    "Вес, кг *",
    "Длина, см *",
    "Ширина, см *",
    "Высота, см *",
    "Цена *",
    "ТН ВЭД *",
    "Характеристики товара",
    "Остаток",
]
GOOD_ROW = [
    "T-100",
    "Футболка с принтом",
    "http://x/1.jpg; http://x/2.jpg",
    "Хлопок 100%",
    "Одежда / Футболки",
    "Adidas",
    "4600000000000",
    "1.001",
    "65.55",
    "40",
    "5",
    "1 499,50",
    "6109",
    "Цвет|Красный; Состав|Хлопок",
    "12",
]


def test_parser_xlsx_full_product():
    content = _ym_xlsx(
        [
            HEADERS,
            [
                "значение поля выгружено автоматически",
                *[""] * (len(HEADERS) - 1),
            ],  # подсказка (строка 3)
            [
                "123456",
                "Дрель Makita 6413 безударная",
                *[""] * (len(HEADERS) - 2),
            ],  # пример (строка 4)
            GOOD_ROW,
        ]
    )
    parser = from_parser()
    result = parser.parse(content, "xlsx")

    # подсказка пропущена; пример пропущен с предупреждением (R55),
    # остался один реальный товар
    assert result.imported == 1 and result.errors == []
    assert [w["type"] for w in result.warnings] == ["example_row_skipped"]
    assert "стр. 4" in result.warnings[0]["message"]
    p = result.products[0]
    assert p["sku"] == "T-100"
    assert p["name"] == "Футболка с принтом"
    assert p["price"] == 1499.5
    assert p["barcode"] == "4600000000000"
    assert p["photos"] == ["http://x/1.jpg", "http://x/2.jpg"]
    assert p["category"] == "Одежда / Футболки"
    assert p["brand"] == "Adidas"
    # конвертеры единиц шаблона: кг→г, см→мм
    assert p["package_weight_grams"] == 1001
    assert p["package_length_mm"] == 656
    assert p["package_width_mm"] == 400
    assert p["package_height_mm"] == 50
    # ТН ВЭД и характеристики
    assert p["okpd_code"] == "6109"
    assert p["attributes"] == [
        {"name": "Цвет", "value": "Красный"},
        {"name": "Состав", "value": "Хлопок"},
    ]
    assert p["stock"] == 12
    assert result.total_rows == 1


def test_parser_xlsx_example_only_imported_r55():
    """R55 (инцидент 07.12): официальный шаблон с единственным примером
    («Дрель Makita», SKU 123456) больше не выглядит «пустым» — пример
    импортируется как валидный товар + честное предупреждение.
    """
    example_row = [
        "123456",
        "Дрель Makita 6413 безударная",
        *[""] * (len(HEADERS) - 2),
    ]
    content = _ym_xlsx(
        [
            HEADERS,
            ["значение поля выгружено автоматически", *[""] * (len(HEADERS) - 1)],
            example_row,
        ]
    )
    result = from_parser().parse(content, "xlsx")

    assert result.imported == 1 and result.errors == []
    assert result.products[0]["sku"] == "123456"
    assert "Makita" in result.products[0]["name"]
    assert [w["type"] for w in result.warnings] == ["example_row_imported"]


def test_parser_xlsx_example_skipped_when_real_products_r55():
    """R55: пример рядом с реальными товарами не тащится в каталог
    (забытая в шаблоне дрель не попадёт в выгрузки) — но с предупреждением,
    а не молча."""
    example_row = ["123456", "Дрель Makita 6413 безударная", *[""] * (len(HEADERS) - 2)]
    another = ["T-200", *GOOD_ROW[1:]]
    content = _ym_xlsx(
        [HEADERS, ["подсказка", *[""] * (len(HEADERS) - 1)], example_row, GOOD_ROW, another]
    )
    result = from_parser().parse(content, "xlsx")

    assert result.imported == 2
    assert {p["sku"] for p in result.products} == {"T-100", "T-200"}
    assert [w["type"] for w in result.warnings] == ["example_row_skipped"]


def test_parser_xlsx_edited_example_is_user_product_r55():
    """R55: пользователь заменил SKU у строки-примера — это уже его товар
    (не пример): импортируется без предупреждений о примере.
    Детект по ссылкам example-shop.ru НЕ работает — только пара SKU+название."""
    edited = ["MY-SKU-9", "Перфоратор Bosch GBH 2-26", *GOOD_ROW[2:]]
    # в строке даже остались ссылки примера — детект по ним был бы ложным
    content = _ym_xlsx([HEADERS, edited])
    result = from_parser().parse(content, "xlsx")

    assert result.imported == 1
    assert result.products[0]["sku"] == "MY-SKU-9"
    assert result.warnings == []


def test_parser_xlsx_official_template_structure_r55():
    """R55 (регрессия инцидента 07.12): точная структура СВЕЖЕГО официального
    шаблона Яндекса — 4 листа (Инструкция / Enums / Список товаров / Настройки),
    строка 1 — группы полей, строка 2 — шапка, строка 3 — расшифровка полей,
    строка 4 — заполненный пример. Пример импортируется, листы не путаются.
    """
    wb = openpyxl.Workbook()

    ws = wb.active
    ws.title = "Инструкция"
    ws.append(["Инструкция"])
    ws.append(["Перейдите на лист Список товаров, изучите пример заполненного товара…"])

    enums = wb.create_sheet("Enums")
    enums.append(["createMap", None, "market_category_id", "category"])
    enums.append(["+", "авто / компрессоры", 90463, "Автомобильные компрессоры"])

    goods = wb.create_sheet("Список товаров")
    # строка 1 — группы (merged-подобные одиночные заголовки)
    goods.append([None, None, None, "Основные параметры", None, None, None])
    # строка 2 — шапка
    goods.append(HEADERS)
    # строка 3 — расшифровка полей
    goods.append(
        ["Значение поля выгружено для информации. Не будет изменено при загрузке."]
        + [""] * (len(HEADERS) - 1)
    )
    # строка 4 — пример
    goods.append(["123456", "Дрель Makita 6413 безударная"] + [""] * (len(HEADERS) - 2))

    settings = wb.create_sheet("Настройки")
    settings.append(["sheetName", "Список товаров"])
    settings.append(["headerAddress", "A2"])
    settings.append(["skipRows", "1"])

    buf = io.BytesIO()
    wb.save(buf)
    result = from_parser().parse(buf.getvalue(), "xlsx")

    assert result.imported == 1, "пример из официального шаблона должен импортироваться"
    assert result.products[0]["sku"] == "123456"
    assert [w["type"] for w in result.warnings] == ["example_row_imported"]


def test_parser_xlsx_empty_name_is_error():
    # sku указан, названия нет → ошибка «Пустое название товара»
    row = ["T-100", ""] + list(GOOD_ROW[2:])
    content = _ym_xlsx([HEADERS, row])
    result = from_parser().parse(content, "xlsx")
    assert result.imported == 0
    assert result.errors and result.errors[0]["error"] == "Пустое название товара"
    assert result.errors[0]["row"] == 3  # шапка в строке 2, товар — в строке 3


def test_parser_xlsx_no_header_raises():
    content = _ym_xlsx([["что", "угодно"], ["без", "шапки"]])
    import pytest

    with pytest.raises(ValueError, match="строка заголовков"):
        from_parser().parse(content, "xlsx")


def test_parser_flat_csv():
    csv = "Ваш SKU,Название товара,Цена,Бренд,Категория\nT-1,Товар,1990,Adidas,Дом\n".encode()
    result = from_parser().parse(csv, "csv")
    assert result.imported == 1
    p = result.products[0]
    assert p["sku"] == "T-1"
    assert p["name"] == "Товар"
    assert p["price"] == 1990.0
    assert p["category"] == "Дом"


def test_parser_empty_csv_warning():
    result = from_parser().parse("Название товара\n".encode(), "csv")
    # только шапка → файл «пустой» по товарам, предупреждение
    assert result.imported == 0
    assert result.warnings == [{"type": "empty", "message": "Файл пуст"}]


def test_platform_and_formats():
    parser = from_parser()
    assert parser.platform == "yandex"
    assert parser.supported_formats == ["xlsx", "csv"]
