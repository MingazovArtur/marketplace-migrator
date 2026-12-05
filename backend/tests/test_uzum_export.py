"""Коммит 10 (Uzum): генератор выгрузки + валидатор + регресс формулы (F1).

Генератор проверяется на ЗАКОММИЧЕННОМ эталоне: книга открывается, VBA
на месте, селектор C1 указывает на категорию, шапка совпадает с эталоном,
товары в строках 4+, строковые ячейки прошли formula-guard (Коммит 8).
"""

import io
import zipfile

from openpyxl import load_workbook

from services.export_validator import has_errors, validate_product
from services.xlsx_generator.uzum import (
    IKPU_RE,
    UZUM_COLUMNS,
    UZUM_TEMPLATE_PATH,
    build_uzum_workbook,
    ikpu_of,
    resolve_uzum_category,
    uzum_example_products,
    uzum_flat_rows,
)


def _product(**overrides) -> dict:
    base = {
        "id": 1,
        "name": "Лоферы женские, кожаные",
        "sku": "LOFERY-36",
        "price": 289000,
        "description": "Классические лоферы без шнурков.",
        "brand": "Отсутствует бренд",
        "category": "Обувь",
        "mapped_category": "Обувь",
        "barcode": "4600123456789",
        "okpd_code": "09603011009000000",
        "photos": ["https://img.example.com/1.jpg", "https://img.example.com/2.jpg"],
        "package_weight_grams": 800,
        "package_height_mm": 120,
        "package_width_mm": 300,
        "package_length_mm": 320,
        "attributes": [{"name": "Страна производства", "value": "Китай"}],
        "variants": [],
    }
    base.update(overrides)
    return base


# ------------------------- Валидатор -------------------------


def test_validator_blocking_fields():
    """Отсутствие ИКПУ/страны/веса/габаритов — блокирующие ошибки uzum."""
    issues = validate_product(
        _product(
            okpd_code="",
            attributes=[],
            package_weight_grams=0,
            package_height_mm=None,
            package_width_mm=None,
            package_length_mm=None,
        ),
        "uzum",
    )
    assert has_errors(issues)
    fields = {i["field"] for i in issues if i["level"] == "error"}
    assert "okpd_code" in fields  # ИКПУ
    assert "country" in fields  # страна производства
    assert "weight" in fields  # вес
    assert "package" in fields  # габариты


def test_validator_ikpu_format():
    """Невалидный ИКПУ (не 16–18 цифр) — блокирующая ошибка с текстом tasnif."""
    issues = validate_product(_product(okpd_code="12345"), "uzum")
    assert any("tasnif" in i["message"] for i in issues if i["level"] == "error")

    # валидный 17-значный код ошибок ИКПУ не даёт
    issues = validate_product(_product(), "uzum")
    assert not any("ИКПУ" in i["message"] for i in issues)


def test_validator_weight_dims_blocking():
    issues = validate_product(_product(package_weight_grams=0), "uzum")
    assert any(i["field"] == "weight" and i["level"] == "error" for i in issues)

    issues = validate_product(_product(package_height_mm=None, package_length_mm=None), "uzum")
    dims = [i for i in issues if i["field"] == "package" and i["level"] == "error"]
    assert dims and "высоту" in dims[0]["message"] and "длину" in dims[0]["message"]


def test_validator_uz_fallback_warning_not_blocking():
    """Нет узбекского текста — warning (генератор подставит RU), не блок."""
    issues = validate_product(_product(), "uzum")
    assert not has_errors(issues), [i for i in issues if i["level"] == "error"]
    assert any("узбекского" in i["message"] for i in issues)


def test_validator_photos_required_for_uzum():
    """Без фото — блокирующая ошибка (как у Мегамаркета/AliExpress)."""
    issues = validate_product(_product(photos=[]), "uzum")
    assert any(i["field"] == "photos" and i["level"] == "error" for i in issues)


def test_validator_regression_other_platforms_untouched():
    """Регресс: для остальных площадок поведение прежнее (фото — warning)."""
    issues = validate_product(_product(photos=[], okpd_code=""), "ozon")
    assert not any(
        i["field"] == "okpd_code" for i in issues
    ), "ИКПУ-проверка не должна работать на других площадках"
    photo = next(i for i in issues if i["field"] == "photos")
    assert photo["level"] == "warning"


def test_ikpu_re():
    assert IKPU_RE.match("09603011009000000")  # 17 цифр — реальный код эталона
    assert IKPU_RE.match("02208001001570002")
    assert IKPU_RE.match("1234567890123456")  # 16
    assert not IKPU_RE.match("12345")  # короткий
    assert not IKPU_RE.match("0960301100900000a")  # не цифры


# ------------------------- Категории -------------------------


def test_resolve_category_from_etalon():
    """Имя листа дерева Uzum разрешается в (путь, id) из эталона."""
    path, cat_id = resolve_uzum_category("Обувь")
    assert cat_id == "10013" and path == "Обувь"

    # полный путь тоже работает
    path, cat_id = resolve_uzum_category("Обувь > Женская обувь")
    assert cat_id == "10151"

    # незнакомая категория — ValueError с внятным текстом
    try:
        resolve_uzum_category("Такой категории нет")
        raise AssertionError("ожидали ValueError")
    except ValueError as e:
        assert "Uzum" in str(e)


def test_ikpu_lookup_prefers_okpd_slot():
    assert ikpu_of(_product()) == "09603011009000000"
    # атрибут «ИКПУ» — резервный источник
    p = _product(okpd_code="")
    p["attributes"] = [
        {"name": "Страна производства", "value": "Китай"},
        {"name": "ИКПУ", "value": "02208001001570002"},
    ]
    assert ikpu_of(p) == "02208001001570002"


# ------------------------- Генератор -------------------------


def test_build_workbook_fills_etalon():
    """Выгрузка: .xlsm открывается, VBA на месте, C1 = категория, данные в 4+."""
    data = build_uzum_workbook([_product(), _product(id=2, sku="LOFERY-37")])

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert "xl/vbaProject.bin" in z.namelist(), "VBA-макросы должны сохраниться"

    wb = load_workbook(io.BytesIO(data), keep_vba=True)
    ws = wb["Лист1"]

    # селектор категории C1 = «полный путь | id»
    assert ws["C1"].value == "Обувь | 10013"

    # шапка (строка 2) совпадает с эталоном
    for col, (header, _key, _required) in enumerate(UZUM_COLUMNS, start=1):
        assert ws.cell(row=2, column=col).value == header

    # строки-подсказки (3) не тронуты; данные — с 4-й
    assert ws.cell(row=4, column=1).value == "Лоферы женские, кожаные"
    assert ws.cell(row=4, column=22).value == "09603011009000000"  # ИКПУ
    assert ws.cell(row=4, column=25).value == 289000  # цена, целые сумы
    assert ws.cell(row=5, column=1).value == "Лоферы женские, кожаные"
    assert ws.cell(row=6, column=1).value is None  # дальше пусто


def test_build_workbook_uz_fallback_to_ru():
    """UZ-поля обязательны у Uzum: без узбекского текста подставляем русский."""
    data = build_uzum_workbook([_product()])
    wb = load_workbook(io.BytesIO(data))
    ws = wb["Лист1"]
    # Название UZ (кол. 3) = русское название; Описание UZ (кол. 11) = RU
    assert ws.cell(row=4, column=3).value == "Лоферы женские, кожаные"
    assert ws.cell(row=4, column=11).value == "Классические лоферы без шнурков."


def test_build_workbook_formula_injection_guard():
    """Коммит 8 (F1), регресс uzum: «злое» название пишется строкой, не формулой."""
    evil = '=HYPERLINK("http://evil","x")'
    data = build_uzum_workbook([_product(name=evil)])
    wb = load_workbook(io.BytesIO(data))
    ws = wb["Лист1"]

    cell = ws.cell(row=4, column=1)
    assert cell.value == evil
    assert cell.data_type == "s", "формула-инъекция должна нейтрализоваться (data_type='s')"

    # «+cmd|…» — тоже строка (OWASP-префикс)
    data2 = build_uzum_workbook([_product(name="+cmd|' /C calc'!A0")])
    ws2 = load_workbook(io.BytesIO(data2))["Лист1"]
    cell2 = ws2.cell(row=4, column=1)
    assert cell2.data_type == "s" and cell2.value == "+cmd|' /C calc'!A0"


def test_build_workbook_one_category_only():
    """Смешанные категории в одной выгрузке — ValueError (требование Uzum)."""
    products = [_product(), _product(id=2, mapped_category="Электроника", category="Электроника")]
    try:
        build_uzum_workbook(products)
        raise AssertionError("ожидали ValueError про одну категорию")
    except ValueError as e:
        assert "категор" in str(e)


def test_build_workbook_old_price_never_below_price():
    """Цена до скидки не меньше цены продажи (иначе сгенерировали бы минус-скидку)."""
    p = _product()
    p["attributes"] = [
        {"name": "Страна производства", "value": "Китай"},
        {"name": "Цена до скидки", "value": "100000"},
    ]
    data = build_uzum_workbook([p])
    ws = load_workbook(io.BytesIO(data))["Лист1"]
    assert ws.cell(row=4, column=25).value == 289000
    assert ws.cell(row=4, column=26).value == 289000  # подтянута до цены продажи


def test_generate_export_zip_multiple_categories():
    """generate_export: uzum раскладывает категории по файлам, отдаёт ZIP."""
    from services.xlsx_generator import generate_export

    products = [
        _product(),
        _product(id=2, mapped_category="Электроника", category="Электроника"),
    ]
    data, filename = generate_export(products, {}, "uzum")
    assert filename == "uzum_export_2_categories.zip"

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        assert len(names) == 2
        assert all(n.endswith(".xlsm") for n in names)

    # одна категория — один файл .xlsm
    data, filename = generate_export([_product()], {}, "uzum")
    assert filename.endswith(".xlsm")
    assert data[:2] == b"PK"


def test_flat_rows_for_preview():
    rows = uzum_flat_rows(uzum_example_products())
    assert len(rows) == 1
    row = rows[0]
    assert row["Название товара RU*"] == "Лоферы женские, кожаные"
    assert row["ИКПУ*"] == "09603011009000000"
    assert row["Категория Uzum"].startswith("Обувь")


def test_etalon_file_committed():
    """Эталон uzum_official.xlsm закоммичен (без него выгрузка — резервная книга)."""
    assert UZUM_TEMPLATE_PATH.is_file(), (
        f"эталон Uzum отсутствует: {UZUM_TEMPLATE_PATH} — структура выгрузки "
        "берётся ТОЛЬКО из эталона (ТЗ коммита 10)"
    )
    assert UZUM_TEMPLATE_PATH.stat().st_size > 100_000, "эталон подозрительно мал"
