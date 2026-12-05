"""Коммит 10.1 «Uzum: закрепление принятых отклонений» — гейты.

Реестр отклонений (docs/engineering.md, раздел 15) закрепляется тестами:
  1. xlsm-integrity: sha256 vbaProject.bin выгрузки == эталону; подмена
     vba ловится (генератор падает, чекер возвращает False);
  2. MIME: .xlsm отдаётся как macroEnabled.12, fallback — честный .xlsx
     (расширение следует фактическому формату, ZIP-архив сохранён);
  3. uz_placeholder_count: русский текст в UZ-колонках считается и виден
     в отчёте выгрузки (validate_products) с fix_hint;
  4. НДС: warning с подсказкой «заполните в кабинете», не блокирует;
  5. guards коммита 8 на .xlsm: zip-bomb пре-чек и formula-guard работают
     и для macroEnabled-книг (парсинг источника и fallback-генерация).
"""

import io
import zipfile

import pytest
from openpyxl import Workbook, load_workbook

from parsers.tables import _assert_xlsx_size_safe
from routers.export._support import XLSM_MIME, XLSX_MIME, export_mime
from services.export_validator import has_errors, validate_product, validate_products
from services.xlsx_generator import generate_export
from services.xlsx_generator.uzum import (
    UZUM_TEMPLATE_PATH,
    build_uzum_workbook,
    uz_placeholder_columns,
    uzum_example_products,
    uzum_macros_intact,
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
        "photos": ["https://img.example.com/1.jpg"],
        "package_weight_grams": 800,
        "package_height_mm": 120,
        "package_width_mm": 300,
        "package_length_mm": 320,
        "attributes": [{"name": "Страна производства", "value": "Китай"}],
        "variants": [],
    }
    base.update(overrides)
    return base


# ------------------------- 1. xlsm-integrity -------------------------


def test_generated_export_vba_matches_etalon():
    """Эталонный путь: vbaProject.bin выгрузки байт-в-байт равен эталону."""
    data = build_uzum_workbook(uzum_example_products())
    assert uzum_macros_intact(data) is True


def test_macros_intact_fails_on_tampered_vba():
    """Подменённый vbaProject.bin ловится integrity-чекером (CI-гейт)."""
    with zipfile.ZipFile(UZUM_TEMPLATE_PATH) as z:
        entries = {n: z.read(n) for n in z.namelist()}
    entries["xl/vbaProject.bin"] = b"tampered-vba-blob"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, blob in entries.items():
            z.writestr(name, blob)
    assert uzum_macros_intact(buf.getvalue()) is False


def test_macros_intact_fails_on_plain_xlsx():
    """Книга без vbaProject.bin (fallback .xlsx) не проходит integrity-чек."""
    wb = Workbook()
    wb.active.append(["x"])
    buf = io.BytesIO()
    wb.save(buf)
    assert uzum_macros_intact(buf.getvalue()) is False


def test_etalon_macros_intact_itself():
    """Санити: эталон проходит собственный integrity-чек."""
    assert uzum_macros_intact(UZUM_TEMPLATE_PATH.read_bytes()) is True


# ------------------------- 2. MIME и расширения -------------------------


def test_export_mime_by_extension():
    assert export_mime("upload_uzum_20261206_1200.xlsm") == XLSM_MIME
    assert XLSM_MIME == "application/vnd.ms-excel.sheet.macroEnabled.12"
    assert export_mime("uzum_export_3_categories.zip") == "application/zip"
    assert export_mime("upload_ozon_20261206_1200.xlsx") == XLSX_MIME
    assert export_mime("") == XLSX_MIME  # безымянный — дефолт xlsx


def test_generate_export_xlsm_filename_with_etalon():
    """Эталон в репо → uzum-выгрузка называется .xlsm (VBA на месте)."""
    data, filename = generate_export([_product()], {}, "uzum")
    assert filename.endswith(".xlsm")
    assert uzum_macros_intact(data) is True


def test_generate_export_fallback_is_honest_xlsx(monkeypatch, tmp_path):
    """Эталон недоступен → fallback-книга без VBA и называется .xlsx:
    расширение и MIME следуют ФАКТИЧЕСКОМУ формату (раньше xlsx-байты
    выдавались за .xlsm). ZIP-архив категорий сохранён."""
    import services.xlsx_generator.uzum as uzum_mod

    # прогрев кэша категорий реальным эталоном ДО патча пути: fallback-путь
    # всё ещё должен разрешать категории (индекс живёт в модуле)
    uzum_mod.load_uzum_categories()
    monkeypatch.setattr(uzum_mod, "UZUM_TEMPLATE_PATH", tmp_path / "missing.xlsm")

    products = [
        _product(),
        _product(id=2, mapped_category="Электроника", category="Электроника"),
    ]
    data, filename = generate_export(products, {}, "uzum")
    # несколько категорий — ZIP (сохранён), внутри честные .xlsx без VBA
    assert filename == "uzum_export_2_categories.zip"
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert all(n.endswith(".xlsx") for n in z.namelist())
        inner = z.read(z.namelist()[0])
        with zipfile.ZipFile(io.BytesIO(inner)) as iz:
            assert "xl/vbaProject.bin" not in iz.namelist(), "fallback-книга не содержит VBA"

    # одна категория fallback — один .xlsx, открывается openpyxl
    single, single_name = generate_export([_product()], {}, "uzum")
    assert single_name.endswith(".xlsx")
    wb = load_workbook(io.BytesIO(single))
    assert wb["Лист1"].cell(row=1, column=1).value == "Название товара RU*"


def test_fallback_formula_guard(monkeypatch, tmp_path):
    """Formula-guard (Коммит 8, F1) жив и в fallback-книге без эталона."""
    import services.xlsx_generator.uzum as uzum_mod

    uzum_mod.load_uzum_categories()  # прогрев кэша реальным эталоном
    monkeypatch.setattr(uzum_mod, "UZUM_TEMPLATE_PATH", tmp_path / "missing.xlsm")
    evil = '=HYPERLINK("http://evil","x")'
    data = uzum_mod.build_uzum_workbook([_product(name=evil)])
    ws = load_workbook(io.BytesIO(data))["Лист1"]
    cell = ws.cell(row=2, column=1)  # fallback-книга: данные со 2-й строки
    assert cell.value == evil
    assert cell.data_type == "s"


# ------------------------- 3. uz_placeholder_count -------------------------


def test_placeholder_columns_list():
    """Без UZ-атрибутов все 4 UZ-колонки получат русский текст."""
    cols = uz_placeholder_columns(_product())
    assert set(cols) == {"name_uz", "desc_uz", "short_uz", "composition_uz"}


def test_placeholder_columns_empty_when_translated():
    p = _product(
        attributes=[
            {"name": "Страна производства", "value": "Китай"},
            {"name": "Название UZ", "value": "Ayollar loferlari"},
            {"name": "Описание UZ", "value": "Klassik loferlar."},
            {"name": "Краткое описание UZ", "value": "Klassik loferlar"},
            {"name": "Состав UZ", "value": "Teri"},
        ]
    )
    assert uz_placeholder_columns(p) == []


def test_validate_products_reports_uz_placeholder_count():
    """Отчёт выгрузки: счётчик товаров с русским текстом в UZ-колонках."""
    translated = _product(
        id=2,
        attributes=[
            {"name": "Страна производства", "value": "Китай"},
            {"name": "Название UZ", "value": "Ayollar loferlari"},
            {"name": "Описание UZ", "value": "Klassik loferlar."},
            {"name": "Краткое описание UZ", "value": "Klassik loferlar"},
            {"name": "Состав UZ", "value": "Teri"},
        ],
    )
    summary = validate_products([_product(), translated, _product(id=3)], "uzum")
    assert summary["uz_placeholder_count"] == 2  # 1-й и 3-й без перевода

    # только переведённые — ноль
    summary = validate_products([translated], "uzum")
    assert summary["uz_placeholder_count"] == 0


def test_placeholder_count_absent_for_other_platforms():
    summary = validate_products([_product()], "ozon")
    assert "uz_placeholder_count" not in summary


# ------------------------- 4. НДС — warning, не блок -------------------------


def test_vat_warning_not_blocking():
    """НДС не входит в файл шаблона — warning с fix_hint «в кабинете»."""
    issues = validate_product(_product(), "uzum")
    vat = [i for i in issues if i["field"] == "vat"]
    assert vat, "ожидается НДС-warning для uzum"
    assert vat[0]["level"] == "warning"
    assert "кабинете" in vat[0]["message"]
    assert not has_errors(issues), "НДС-чек не должен блокировать выгрузку"


def test_vat_issue_code_in_public_preview():
    """Публичный контур: НДС-варнинг агрегируется кодом UZUM_VAT_MANUAL."""
    from services.public_preview import _code_for

    code, hint = _code_for(
        "vat", "Ставку НДС выберите в кабинете Uzum после загрузки — файл шаблона её не содержит"
    )
    assert code == "UZUM_VAT_MANUAL"
    assert "кабинете" in hint


# ------------------------- 5. Guards коммита 8 на .xlsm -------------------------


@pytest.fixture()
def xlsm_bomb() -> bytes:
    """.xlsm--shaped zip-бомба: ~600 КБ на диске, ~600 МБ заявленного XML."""
    bomb = io.BytesIO()
    with (
        zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf,
        zf.open("xl/worksheets/sheet1.xml", "w") as f,
    ):
        chunk = b"0" * (8 * 1024 * 1024)
        for _ in range(75):
            f.write(chunk)
    return bomb.getvalue()


def test_zip_bomb_guard_covers_xlsm(xlsm_bomb):
    """Парсер uzum-источников открывает .xlsm через open_safe_workbook —
    бомба отсекается пре-чеком и в macroEnabled-книгах (Коммит 8 → 10.1)."""
    assert len(xlsm_bomb) < 5 * 1024 * 1024  # прошла бы лимит аплоада
    with pytest.raises(ValueError, match="несжатого объёма"):
        _assert_xlsx_size_safe(xlsm_bomb)


def test_etalon_xlsm_passes_size_pre_check():
    """Настоящий .xlsm (эталон, ~1.2 МБ) проходит бомба-чек свободно."""
    _assert_xlsx_size_safe(UZUM_TEMPLATE_PATH.read_bytes())  # не падает


def test_uzum_parser_opens_etalon_via_safe_workbook():
    """Путь парсера: эталон открывается безопасным ридером (read_only) —
    zip-пре-чек и стримовое чтение работают и для macroEnabled-книг.
    Эталон в репо — чистый шаблон без строк товаров: шапка находится,
    ошибок нет (разбор данных — test_uzum_parser.py)."""
    from parsers.uzum import UzumFileParser

    parser = UzumFileParser()
    assert parser.platform == "uzum"
    result = parser.parse(UZUM_TEMPLATE_PATH.read_bytes(), "xlsm")
    assert not result.errors, result.errors
