"""R44 (F1 ревью): formula-injection при выгрузке XLSX.

Название/бренд/артикул приходят из ЧУЖИХ файлов и фидов. Строка,
начинающаяся с «=», записывалась openpyxl живой формулой (data_type='f',
в XML <f>…</f>): продавец открывает выгрузку в Excel — формула исполняется
(=HYPERLINK, =WEBSERVICE, DDE «+cmd|…»).

Guard: services/xlsx_safe.safe_cell — после присваивания data_type='s'.
Тесты проходят через ВСЕ writer'ы выгрузок: simple, ozon, megamarket
(резервные книги) и template_filler (заполнение эталонного шаблона).
"""

import io
import zipfile

import pytest
from openpyxl import Workbook, load_workbook

from services.template_filler import _storage
from services.xlsx_generator.megamarket import build_megamarket_workbook
from services.xlsx_generator.ozon import build_ozon_workbook
from services.xlsx_generator.simple import build_simple_workbook
from services.xlsx_safe import is_formula_like, safe_cell

# Пейлоады OWASP CSV/Excel-injection: = + - @ (tab/CR — теми же префиксами)
INJECTION_NAME = '=HYPERLINK("http://evil.example","кликни")'
INJECTIONS = [
    INJECTION_NAME,
    "+cmd|' /C calc'!A0",
    "-2+3|cmd",
    "@SUM(1:1)",
    "\t=cmd",
]

PRODUCT = {
    "id": 1,
    "sku": "SKU-INJ",
    "name": INJECTION_NAME,
    "price": 990,
    "category": "Тесты",
    "attributes": [
        {"name": "Бренд", "value": "+cmd|' /C calc'!A0"},
        {"name": "Комментарий", "value": "@SUM(1:1)"},
    ],
}


def _assert_no_formulas(xlsx_bytes: bytes, note: str):
    """В сохранённой книге ни одной живой формулы на наших данных."""
    # 1) структурно: в XML листов нет тега <f> (формула)
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as z:
        for name in z.namelist():
            if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                xml = z.read(name).decode("utf-8", errors="ignore")
                assert "<f>" not in xml and "<f " not in xml, (
                    f"{note}: живая формула в {name}"
                )
    # 2) семантически: инъекционные строки читаются строками (data_type='s')
    wb = load_workbook(io.BytesIO(xlsx_bytes))
    found_injections = 0
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value in INJECTIONS:
                    assert cell.data_type == "s", (
                        f"{note}: ячейка {cell.coordinate} — формула ({cell.data_type})"
                    )
                    found_injections += 1
    assert found_injections >= 1, f"{note}: инъекционные значения не дошли до книги"


class TestSafeCellUnit:
    def test_formula_like_detection(self):
        assert is_formula_like("=1+1")
        assert is_formula_like("+cmd")
        assert is_formula_like("-2+3")
        assert is_formula_like("@SUM(1:1)")
        assert is_formula_like("\t=cmd")
        assert not is_formula_like("Обычное название")
        assert not is_formula_like("цена -100 со скидкой")
        assert not is_formula_like(990)
        assert not is_formula_like(-990)
        assert not is_formula_like(None)

    def test_safe_cell_forces_string_type(self):
        wb = Workbook()
        ws = wb.active
        cell = safe_cell(ws, 1, 1, INJECTION_NAME)
        assert cell.data_type == "s"

    def test_safe_cell_keeps_numbers(self):
        wb = Workbook()
        ws = wb.active
        assert safe_cell(ws, 1, 1, 990).data_type == "n"
        assert safe_cell(ws, 2, 1, -990).data_type == "n"
        assert safe_cell(ws, 3, 1, "Тест").data_type == "s"


class TestGeneratorsGuard:
    def test_simple_workbook(self):
        wb = build_simple_workbook("wildberries", [PRODUCT], spec=None)
        buf = io.BytesIO()
        wb.save(buf)
        _assert_no_formulas(buf.getvalue(), "simple")

    def test_ozon_workbook(self):
        wb = build_ozon_workbook([PRODUCT], spec=None)
        buf = io.BytesIO()
        wb.save(buf)
        _assert_no_formulas(buf.getvalue(), "ozon")

    def test_megamarket_workbook(self):
        wb = build_megamarket_workbook([PRODUCT], spec=None)
        buf = io.BytesIO()
        wb.save(buf)
        _assert_no_formulas(buf.getvalue(), "megamarket")

    def test_yandex_workbook(self):
        """R56: резервный билдер Яндекса писал cell.value без гварда."""
        from services.xlsx_generator.yandex import build_yandex_workbook

        wb = build_yandex_workbook([PRODUCT], spec=None)
        buf = io.BytesIO()
        wb.save(buf)
        _assert_no_formulas(buf.getvalue(), "yandex")

    def test_aliexpress_workbook(self):
        """R56: билдер AliExpress писал значения и произвольные
        характеристики пользователя (_write_cell) без гварда."""
        from services.xlsx_generator.aliexpress import build_aliexpress_workbook

        wb = build_aliexpress_workbook([PRODUCT], spec=None)
        buf = io.BytesIO()
        wb.save(buf)
        _assert_no_formulas(buf.getvalue(), "aliexpress")

    def test_rows_workbook(self):
        """R56: xlsx_io._fill (все синхронные выгрузки + отчёт миграции)
        писал значения через ws.append без гварда."""
        from services.xlsx_io import rows_workbook

        wb = rows_workbook(
            [
                {"Название товара": INJECTION_NAME, "Бренд": "+cmd|' /C calc'!A0", "Цена": 990},
                {"Название товара": "@SUM(1:1)", "Бренд": "Нормальный", "Цена": 100},
            ],
            "Отчет миграции",
        )
        buf = io.BytesIO()
        wb.save(buf)
        _assert_no_formulas(buf.getvalue(), "xlsx_io.rows_workbook")

    def test_kaspi_pricelist_xlsx(self):
        """R56: Kaspi-прайслист (model/brand из чужого каталога) — без формул."""
        from services.kaspi_file_lane import build_pricelist_xlsx

        data = build_pricelist_xlsx(
            [
                {
                    "sku": "SKU-INJ",
                    "model": INJECTION_NAME,
                    "brand": "+cmd|' /C calc'!A0",
                    "price": 990,
                }
            ],
            warehouses=[],
        )
        _assert_no_formulas(data, "kaspi pricelist")

    def test_kaspi_searchkeys_xlsx(self):
        """R56: Kaspi searchkeys (запрос из имени/бренда/категории) — без формул."""
        from database.models import Product
        from services.kaspi_file_lane import build_searchkeys_xlsx

        # только name: без бренда/категории запрос == name (точное
        # совпадение с пейлоадом для семантической проверки);
        # sku — без дефиса (Kaspi: только цифры и латиница)
        p = Product(sku="SKUINJ1", name=INJECTION_NAME)
        data = build_searchkeys_xlsx([p])
        _assert_no_formulas(data, "kaspi searchkeys")


class TestTemplateFillerGuard:
    @pytest.fixture
    def tmp_templates_dir(self, tmp_path, monkeypatch):
        d = tmp_path / "templates"
        d.mkdir()
        monkeypatch.setattr(_storage, "TEMPLATES_DIR", d)
        monkeypatch.setattr(_storage, "INDEX_PATH", d / "index.json")
        return d

    def test_fill_official_template(self, tmp_templates_dir):
        """Эталонный шаблон + товар с инъекционным названием → строки, не формулы."""
        import services.template_filler as tf

        wb = Workbook()
        ws = wb.active
        ws.title = "Список товаров"
        ws.cell(row=2, column=1, value="Артикул")
        ws.cell(row=2, column=2, value="Наименование товара")
        ws.cell(row=2, column=3, value="Предельная цена без акций, руб.")
        ws.cell(row=5, column=1, value="EXAMPLE-1")
        ws.cell(row=5, column=2, value="Пример товара")
        ws.cell(row=5, column=3, value=100)
        buf = io.BytesIO()
        wb.save(buf)

        tf.save_official_template("Тесты-инъекции", buf.getvalue(), uploaded_by="qa", platform="ozon")
        data = tf.fill_official_template("Тесты-инъекции", [PRODUCT], spec=None, platform="ozon")
        _assert_no_formulas(data, "template_filler")
