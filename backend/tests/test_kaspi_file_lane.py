"""Юнит-тесты файловой полосы Kaspi (Коммит 11).

Чистые функции services/kaspi_file_lane.py + services/barcode.py:
штрихкоды (НКТ 8–14, GS1-контрольная цифра), SKU, скоринг/пороги
матчинга, НКТ-маппинг статусов, Excel PP1–PP5 (неизменяемые заголовки),
XML kaspiShopping (cityprices/preOrder/stockCount, namespace), выбор
формата (>5 складов → XML-only), delist-анализ и merge полного каталога,
квота (платформа 'kaspi' в export_quota). Сетевые вызовы и Redis здесь
не нужны; джобовые функции с Redis покрываются e2e (test_kaspi_flow.py).
"""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from openpyxl import load_workbook

from core.config import settings
from services import barcode as barcode_service
from services import export_quota
from services import kaspi_file_lane as lane

FIXTURES = Path(__file__).parent / "fixtures" / "kaspi"


# ---------------------------------------------------------------------------
# Штрихкоды (services/barcode.py, гайд §4)
# ---------------------------------------------------------------------------


class TestBarcode:
    def test_valid_ean13(self):
        first12 = "460123456789"
        code = first12 + barcode_service.ean13_checksum_digit(first12)
        res = barcode_service.validate_barcode(code)
        assert res["valid"] is True
        assert res["standard"] == "EAN-13"
        assert res["checksum_ok"] is True
        assert res["level"] == "ok"

    def test_bad_checksum_warns(self):
        first12 = "460123456789"
        good = barcode_service.ean13_checksum_digit(first12)
        bad = str((int(good) + 1) % 10)
        res = barcode_service.validate_barcode(first12 + bad)
        assert res["valid"] is True  # длина в допуске НКТ
        assert res["level"] == "warn"
        assert res["checksum_ok"] is False

    @pytest.mark.parametrize("code", ["1234567", "123456789012345", "ABC12345", ""])
    def test_incorrect_barcode(self, code):
        res = barcode_service.validate_barcode(code)
        assert res["valid"] is False
        assert res["level"] == "error"

    def test_non_ean_length_warning(self):
        # 10 цифр: внутри диапазона НКТ 8–14, но не EAN/UPC — предупреждение
        res = barcode_service.validate_barcode("1234567890")
        assert res["valid"] is True
        assert res["standard"] is None
        assert res["checksum_ok"] is None
        assert res["level"] == "warn"

    def test_guide_examples_valid_length(self):
        # Примеры из гида §4 (masterSku/barcode) — длина в допуске НКТ
        for code in ("0745125484556", "4820072970485"):
            res = barcode_service.validate_barcode(code)
            assert res["valid"] is True

    def test_upc_a(self):
        first11 = "01234567890"
        # контрольная цифра UPC-A = EAN-13 без ведущего нуля → тот же mod-10
        code = first11 + barcode_service.ean13_checksum_digit("0" + first11)
        res = barcode_service.validate_barcode(code)
        assert res["standard"] == "UPC-A"
        assert res["level"] in ("ok", "warn")  # уровень зависит от контрольной


# ---------------------------------------------------------------------------
# SKU (гайд §5.2: цифры и латиница, макс 20)
# ---------------------------------------------------------------------------


class TestSku:
    def test_valid(self):
        assert lane.validate_sku("ABC123")["valid"] is True

    @pytest.mark.parametrize("sku", ["", None, "АБЦ-12", "a" * 21, "SKU 12"])
    def test_invalid(self, sku):
        assert lane.validate_sku(sku)["valid"] is False

    def test_reason_is_human_readable(self):
        assert "20" in lane.validate_sku("a" * 21)["reason"]


# ---------------------------------------------------------------------------
# Матчинг: скоринг и пороги из конфига
# ---------------------------------------------------------------------------


def _product(**kw):
    defaults = {"id": 1, "name": "", "sku": None, "brand": None, "price": Decimal("1000"), "stock": 5}
    defaults.update(kw)
    return SimpleNamespace(**defaults)


class TestMatching:
    def test_exact_sku_is_auto(self):
        p = _product(name="Тетрадь в клетку", sku="TETRAD48")
        item = {"sku": "TETRAD48", "model": "что угодно", "brand": ""}
        assert lane.match_score(p, item) == 1.0
        assert lane.decision_for_score(1.0) == "auto"

    def test_identical_names_high_score(self):
        p = _product(name="Смартфон Apple iPhone 15 128GB Black", brand="Apple")
        item = {"sku": "IPH15", "model": "Смартфон Apple iPhone 15 128GB Black", "brand": "Apple"}
        score = lane.match_score(p, item)
        assert score >= settings.KASPI_MATCH_AUTO_THRESHOLD

    def test_unrelated_names_low_score(self):
        p = _product(name="Лопата снеговая", brand="")
        item = {"sku": "X1", "model": "Наушники беспроводные", "brand": "Sony"}
        assert lane.decision_for_score(lane.match_score(p, item)) is None

    def test_review_zone(self):
        # Частичное совпадение — между review и auto порогом
        p = _product(name="Тетрадь в клетку 48 листов", brand="Канц")
        item = {"sku": "T1", "model": "Тетрадь в клетку 96 листов", "brand": "Канц"}
        score = lane.match_score(p, item)
        assert settings.KASPI_MATCH_REVIEW_THRESHOLD <= score < settings.KASPI_MATCH_AUTO_THRESHOLD
        assert lane.decision_for_score(score) == "review"

    def test_brand_bonus_helps(self):
        p = _product(name="Термокружка", brand="Xiaomi")
        item_same = {"sku": "1", "model": "Термокружка", "brand": "Xiaomi"}
        item_other = {"sku": "2", "model": "Термокружка", "brand": "Beko"}
        assert lane.match_score(p, item_same) > lane.match_score(p, item_other)

    def test_thresholds_from_config(self, monkeypatch):
        monkeypatch.setattr(settings, "KASPI_MATCH_AUTO_THRESHOLD", 0.5)
        monkeypatch.setattr(settings, "KASPI_MATCH_REVIEW_THRESHOLD", 0.2)
        assert lane.decision_for_score(0.6) == "auto"
        assert lane.decision_for_score(0.3) == "review"
        assert lane.decision_for_score(0.1) is None


# ---------------------------------------------------------------------------
# НКТ-маппинг статусов (гайд §4) — против фикстуры из гида
# ---------------------------------------------------------------------------


class TestNktMap:
    def test_all_guide_statuses_mapped(self):
        fixture = json.loads((FIXTURES / "nct_statuses.json").read_text(encoding="utf-8"))
        for level, statuses in fixture.items():
            for status in statuses:
                assert status in lane.NKT_STATUS_MAP, f"статус {status} из гида не замаплен"
                assert lane.NKT_STATUS_MAP[status]["level"] == level
                assert lane.NKT_STATUS_MAP[status]["hint"]  # подсказка не пустая

    def test_map_is_closed(self):
        assert frozenset(lane.NKT_STATUS_MAP) == lane.NKT_STATUSES
        assert len(lane.NKT_STATUS_MAP) == 8  # ровно 8 статусов гида §4


# ---------------------------------------------------------------------------
# Excel-прайс-лист (§5.1): заголовки неизменны, все 5 PP на месте
# ---------------------------------------------------------------------------

WH3 = [{"store_id": "PP1", "stock": 10}, {"store_id": "PP2", "stock": 3}, {"store_id": "PP3", "stock": 0}]


def _row(**kw):
    base = {"product_id": 1, "sku": "SKU1", "unmatched": False, "model": "Тест", "brand": "Бренд", "price": 1000, "stock": 7, "preorder": None}
    base.update(kw)
    return base


class TestExcel:
    def test_headers_immutable_and_all_pp_columns(self):
        content = lane.build_pricelist_xlsx([_row()], WH3)
        ws = load_workbook(__import__("io").BytesIO(content)).active
        header = [c.value for c in ws[1]]
        assert tuple(header) == lane.EXCEL_COLUMNS  # заголовки «менять нельзя»
        assert header.count("PP1") == 1 and "PP5" in header  # все 5 PP-столбцов

    def test_stock_cells_and_default(self):
        # product stock=7 → все склады 7; строка без stock → дефолты складов
        rows = [_row(), _row(sku="SKU2", stock=None)]
        ws = load_workbook(__import__("io").BytesIO(lane.build_pricelist_xlsx(rows, WH3))).active
        r1 = [c.value for c in ws[2]]
        r2 = [c.value for c in ws[3]]
        assert r1[4:7] == [7, 7, 7]  # PP1..PP3 = остаток товара
        assert r2[4:7] == [10, 3, 0]  # без остатка товара — дефолт склада
        assert r1[9] is None  # preorder пуст = без предзаказа

    def test_preorder_written(self):
        rows = [_row(preorder=5)]
        ws = load_workbook(__import__("io").BytesIO(lane.build_pricelist_xlsx(rows, WH3))).active
        assert ws.cell(row=2, column=10).value == 5

    def test_more_than_5_warehouses_refuses_excel(self):
        wh6 = [{"store_id": f"W{i}", "stock": 1} for i in range(6)]
        with pytest.raises(lane.KaspiLaneError, match="XML"):
            lane.build_pricelist_xlsx([_row()], wh6)

    def test_brand_default_no_brand(self):
        rows = [_row(brand=None)]
        ws = load_workbook(__import__("io").BytesIO(lane.build_pricelist_xlsx(rows, WH3))).active
        assert ws.cell(row=2, column=3).value == lane.NO_BRAND


# ---------------------------------------------------------------------------
# XML kaspiShopping (§5.2)
# ---------------------------------------------------------------------------

NS = {"k": "kaspiShopping"}


class TestXml:
    def test_structure_namespace_and_price(self):
        rows = [_row(sku="ABC123")]
        content = lane.build_pricelist_xml(rows, WH3, company="ООО Тест", merchantid="M1")
        root = ET.fromstring(content)
        assert root.tag == "{kaspiShopping}kaspi_catalog"
        assert root.find("k:company", NS).text == "ООО Тест"
        assert root.find("k:merchantid", NS).text == "M1"
        offer = root.find("k:offers/k:offer", NS)
        assert offer.get("sku") == "ABC123"
        assert offer.find("k:price", NS).text == "1000"

        avail = offer.findall("k:availabilities/k:availability", NS)
        assert len(avail) == 3
        assert avail[0].get("storeId") == "PP1"
        assert avail[0].get("stockCount") == "7"
        assert avail[0].get("available") == "yes"
        assert "preOrder" not in avail[0].attrib  # нет предзаказа — атрибута нет

    def test_preorder_attribute(self):
        content = lane.build_pricelist_xml([_row(preorder=3)], WH3)
        avail = ET.fromstring(content).find("k:offers/k:offer/k:availabilities/k:availability", NS)
        assert avail.get("preOrder") == "3"

    def test_cityprices_instead_of_price(self):
        content = lane.build_pricelist_xml(
            [_row(price=100000)],
            WH3,
            city_prices={"750000000": {"markup_pct": 5}, "710000000": {"markup_pct": 0}},
        )
        offer = ET.fromstring(content).find("k:offers/k:offer", NS)
        assert offer.find("k:price", NS) is None  # цена по городам → cityprices
        cps = {c.get("cityId"): c.text for c in offer.findall("k:cityprices/k:cityprice", NS)}
        assert cps == {"750000000": "105000", "710000000": "100000"}

    def test_xml_ok_with_many_warehouses(self):
        wh6 = [{"store_id": f"W{i}", "stock": 2} for i in range(6)]
        content = lane.build_pricelist_xml([_row()], wh6)
        assert len(ET.fromstring(content).findall("k:offers/k:offer/k:availabilities/k:availability", NS)) == 6


# ---------------------------------------------------------------------------
# Выбор формата и delist/merge
# ---------------------------------------------------------------------------


class TestFormatAndDelist:
    def test_excel_available_upto5_warehouses(self):
        assert lane.excel_available(WH3) is True
        assert lane.excel_available(WH3, city_prices={"750000000": {}}) is False  # цены по городам — только XML

    def test_delist_analysis(self):
        catalog = [{"sku": "A"}, {"sku": "B"}, {"sku": "C"}]
        res = lane.delist_analysis({"A"}, catalog)
        assert res == {"snapshot_total": 3, "would_delist": 2, "sample_skus": ["B", "C"]}

    def test_merge_full_catalog_keeps_everyone(self):
        rows = [_row(sku="A")]
        catalog = [
            {"sku": "A", "model": "a", "brand": "b", "price": 100, "pp": {"PP1": 4}, "preorder": None},
            {"sku": "B", "model": "b", "brand": "c", "price": 200, "pp": {"PP2": 9}, "preorder": 2},
        ]
        merged = lane.merge_full_catalog(rows, catalog, {"warehouses": WH3})
        assert {r["sku"] for r in merged} == {"A", "B"}
        b_row = next(r for r in merged if r["sku"] == "B")
        assert b_row["price"] == 200  # цена снапшота сохранена
        assert b_row["stock"] == 9  # остаток из снапшота (PP2)
        assert b_row["preorder"] == 2

    def test_guard_error_carries_details(self):
        err = lane.KaspiDelistGuardError(would_delist=2, snapshot_total=5, sample=["X", "Y"])
        assert err.status_code == 409
        assert err.error_code == "KASPI_DELIST_GUARD"
        assert err.details == {"would_delist": 2, "snapshot_total": 5, "sample_skus": ["X", "Y"]}


# ---------------------------------------------------------------------------
# build_rows: строки, need_card, привязки
# ---------------------------------------------------------------------------


class TestBuildRows:
    def test_binding_wins_over_own_sku(self):
        # Матч auto/review → строка обновляет карточку снапшота по её SKU
        job = {"preorder_days": None}
        rows = lane.build_rows([_product(id=7, name="N", sku="MYSKU")], job, bindings={7: "KASPI1"})
        assert rows["rows"][0]["sku"] == "KASPI1"
        assert rows["rows"][0]["unmatched"] is False

    def test_own_sku_unmatched_flag(self):
        job = {"preorder_days": None}
        rows = lane.build_rows([_product(id=7, name="N", sku="MYSKU")], job, bindings={7: None})
        assert rows["rows"][0]["sku"] == "MYSKU"
        assert rows["rows"][0]["unmatched"] is True

    def test_no_sku_goes_to_need_card(self):
        job = {"preorder_days": None}
        res = lane.build_rows([_product(id=7, name="N", sku=None)], job, bindings={7: None})
        assert res["rows"] == []
        assert "кабинете" in res["need_card"][0]["reason"]

    def test_zero_price_blocked(self):
        job = {"preorder_days": None}
        res = lane.build_rows([_product(id=7, price=Decimal("0"))], job, bindings={7: "K1"})
        assert res["rows"] == [] and res["need_card"]

    def test_price_rounds_half_up(self):
        job = {"preorder_days": None}
        rows = lane.build_rows([_product(id=7, price=Decimal("999.60"))], job, bindings={7: "K1"})
        assert rows["rows"][0]["price"] == 1000


# ---------------------------------------------------------------------------
# Квота: платформа 'kaspi' (механика export_quota общая с Uzum)
# ---------------------------------------------------------------------------


class TestQuotaPlatform:
    def test_platform_limit_kaspi(self):
        assert export_quota.platform_limit("kaspi") == settings.KASPI_FREE_SKU_PER_MONTH == 50

    def test_unknown_platform_no_limit(self):
        assert export_quota.platform_limit("ozon") is None


# ---------------------------------------------------------------------------
# Парсер снапшота каталога (§5.1)
# ---------------------------------------------------------------------------


def _catalog_xlsx(rows, header=("SKU", "model", "brand", "price", "PP1", "PP2", "PP3", "PP4", "PP5", "preorder")):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    buf = __import__("io").BytesIO()
    wb.save(buf)
    return buf.getvalue()


class TestCatalogParser:
    def test_parse_rows_and_pp(self):
        content = _catalog_xlsx(
            [
                ("SKU-1", "Модель 1", "Бренд", 1500, 10, "yes", None, None, "", 3),
                ("SKU-2", "Модель 2", None, None, None, None, None, None, None, None),
            ]
        )
        rows = lane.parse_catalog_xlsx(content)
        assert len(rows) == 2
        assert rows[0]["pp"] == {"PP1": 10, "PP2": "yes"}
        assert rows[0]["preorder"] == 3
        assert rows[1]["price"] is None and rows[1]["pp"] == {}

    def test_no_sku_header_rejected(self):
        content = _catalog_xlsx([("A", "B")], header=("Артикул", "Название"))
        with pytest.raises(lane.KaspiLaneError, match="прайс-листа Kaspi"):
            lane.parse_catalog_xlsx(content)

    def test_bad_preorder_rejected(self):
        content = _catalog_xlsx([("SKU-1", "m", "b", 100, None, None, None, None, None, 99)])
        with pytest.raises(lane.KaspiLaneError, match="preorder"):
            lane.parse_catalog_xlsx(content)

    def test_negative_stock_rejected(self):
        content = _catalog_xlsx([("SKU-1", "m", "b", 100, -5, None, None, None, None, None)])
        with pytest.raises(lane.KaspiLaneError, match="отрицательным"):
            lane.parse_catalog_xlsx(content)


# ---------------------------------------------------------------------------
# Search keys
# ---------------------------------------------------------------------------


class TestSearchkeys:
    def test_columns_and_valid_skus_only(self):
        products = [
            _product(id=1, name="Тест", brand="B", sku="OK1", category="Кат"),
            _product(id=2, name="Без SKU", sku=None),
            _product(id=3, name="Кириллический SKU", sku="ЙЦУ1"),
        ]
        content = lane.build_searchkeys_xlsx(products)
        ws = load_workbook(__import__("io").BytesIO(content)).active
        assert [c.value for c in ws[1]] == ["SKU", "Поисковый запрос"]
        assert ws.max_row == 2  # только валидный SKU
        assert ws.cell(row=2, column=1).value == "OK1"
        assert "Тест" in ws.cell(row=2, column=2).value
