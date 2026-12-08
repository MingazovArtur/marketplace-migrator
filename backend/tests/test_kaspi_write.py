"""Юнит-тесты write-контура Kaspi (Коммит 13).

Чистые функции services/kaspi_write.py: guard'ы (blocking /
non-confirmable / confirmable — ТЗ-матрица), тела импорта §3.2,
идемпотентный ключ, retry-политика, rollback-инструкции, дифф прайс-листа
(kaspi_file_lane.pricelist_diff). Сеть и Redis — моки.
"""

from decimal import Decimal

from services import kaspi_file_lane as lane
from services import kaspi_write as kw


def make_product(**over):
    """Минимальный товар для guard'ов (SimpleNamespace вместо ORM)."""
    base = {
        "id": 1,
        "name": "Тестовый товар",
        "sku": "SKU123",
        "price": Decimal("1500"),
        "stock": 5,
        "barcode": "4601234567893",
        "photos": ["https://cdn.example.com/1.jpg"],
        "description": "Описание",
        "brand": "Brand",
        "constructor": None,
    }
    base.update(over)
    from types import SimpleNamespace

    return SimpleNamespace(**base)


def no_guards(product, item, **kwargs):
    """Оценить guard'ы с пустыми справочниками (только базовые проверки)."""
    return kw.evaluate_row_guards(
        product,
        item,
        category=kwargs.pop("category", "Master - Test"),
        categories_ref=kwargs.pop("categories_ref", [{"code": "Master - Test"}]),
        attributes_ref=kwargs.pop("attributes_ref", []),
        enum_values=kwargs.pop("enum_values", {}),
        matched_snapshot_sku=kwargs.pop("matched_sku", None),
        matched_snapshot_price=kwargs.pop("matched_price", None),
        barcode_counts=kwargs.pop("barcode_counts", {}),
        **kwargs,
    )


def codes(guards):
    return [g["code"] for g in guards]


# ---------------------------------------------------------------------------
# Тела импорта (§3.2)
# ---------------------------------------------------------------------------


class TestImportItem:
    def test_minimal_body(self):
        p = make_product()
        item = kw.build_import_item(p, "Master - Test", {})
        assert item["sku"] == "SKU123"
        assert item["category"] == "Master - Test"
        assert item["images"] == [{"url": "https://cdn.example.com/1.jpg"}]
        assert "attributes" not in item  # пустые не отправляем
        assert "weight" not in item  # единицы в гайде не указаны — не выдумываем

    def test_brand_defaults_to_no_brand(self):
        p = make_product(brand="")
        item = kw.build_import_item(p, "Master - Test", {})
        assert item["brand"] == lane.NO_BRAND

    def test_attributes_types(self):
        p = make_product()
        attrs = {"A*B*C": "x", "D*E": ["a", "b"], "F*G": True}
        item = kw.build_import_item(p, "Master - Test", attrs)
        by_code = {a["code"]: a["value"] for a in item["attributes"]}
        assert by_code["A*B*C"] == "x"
        assert by_code["D*E"] == ["a", "b"]  # multiValued — массив
        assert by_code["F*G"] is True


# ---------------------------------------------------------------------------
# Guard'ы: матрица ТЗ
# ---------------------------------------------------------------------------


class TestBlockingGuards:
    def test_zero_price(self):
        p = make_product(price=Decimal("0"))
        assert "BAD_PRICE" in codes(no_guards(p, kw.build_import_item(p, "Master - Test", {})))

    def test_fractional_tenge(self):
        p = make_product(price=Decimal("1500.99"))
        assert "BAD_PRICE" in codes(no_guards(p, kw.build_import_item(p, "Master - Test", {})))

    def test_negative_stock(self):
        p = make_product(stock=-3)
        assert "NEGATIVE_STOCK" in codes(no_guards(p, kw.build_import_item(p, "Master - Test", {})))

    def test_no_category(self):
        p = make_product()
        guards = kw.evaluate_row_guards(
            p, kw.build_import_item(p, "", {}), category=None,
            categories_ref=[], attributes_ref=[], enum_values={},
            matched_snapshot_sku=None, matched_snapshot_price=None, barcode_counts={},
        )
        assert "NO_CATEGORY" in codes(guards)

    def test_valid_product_has_no_guards(self):
        p = make_product()
        assert no_guards(p, kw.build_import_item(p, "Master - Test", {})) == []


class TestNonConfirmableGuards:
    def test_duplicate_barcode_in_batch(self):
        p = make_product()
        guards = no_guards(
            p, kw.build_import_item(p, "Master - Test", {}),
            barcode_counts={"4601234567893": 2},
        )
        assert "DUPLICATE_BARCODE" in codes(guards)

    def test_duplicate_card_match(self):
        p = make_product()
        guards = no_guards(
            p, kw.build_import_item(p, "Master - Test", {}),
            matched_sku="EXIST1", matched_price=1500,
        )
        assert "DUPLICATE_CARD" in codes(guards)
        assert guards[0]["matched_sku"] == "EXIST1"

    def test_category_not_in_reference(self):
        p = make_product()
        guards = no_guards(
            p, kw.build_import_item(p, "Master - Unknown", {}),
            category="Master - Unknown",
        )
        assert "BAD_CATEGORY" in codes(guards)

    def test_bad_sku(self):
        p = make_product(sku="кириллица-артикул")
        assert "BAD_SKU" in codes(no_guards(p, kw.build_import_item(p, "Master - Test", {})))

    def test_no_photos(self):
        p = make_product(photos=[])
        assert "BAD_PHOTOS" in codes(no_guards(p, kw.build_import_item(p, "Master - Test", {})))

    def test_http_photo_url(self):
        p = make_product(photos=["http://cdn.example.com/1.jpg"])
        assert "BAD_PHOTOS" in codes(no_guards(p, kw.build_import_item(p, "Master - Test", {})))

    def test_mandatory_attribute_missing(self):
        p = make_product()
        attrs_ref = [
            {"code": "T*A*B", "type": "string", "mandatory": True, "multiValued": False},
            {"code": "T*A*C", "type": "string", "mandatory": False, "multiValued": False},
        ]
        guards = no_guards(
            p, kw.build_import_item(p, "Master - Test", {"T*A*C": "ok"}),
            attributes_ref=attrs_ref,
        )
        assert "MANDATORY_MISSING" in codes(guards)

    def test_enum_value_invalid(self):
        p = make_product()
        attrs_ref = [{"code": "T*A*B", "type": "enum", "mandatory": True, "multiValued": False}]
        guards = no_guards(
            p, kw.build_import_item(p, "Master - Test", {"T*A*B": "нет такого"}),
            attributes_ref=attrs_ref,
            enum_values={"T*A*B": ["мягкая", "твердая"]},
        )
        assert "ENUM_INVALID" in codes(guards)
        assert "MANDATORY_MISSING" not in codes(guards)  # заполнено — только enum


class TestConfirmableGuards:
    def test_price_deviation_over_30(self):
        p = make_product(price=Decimal("2500"))
        guards = no_guards(
            p, kw.build_import_item(p, "Master - Test", {}),
            matched_sku="CARD1", matched_price=1500,  # +67%
        )
        deviation = next((g for g in guards if g["code"] == "PRICE_DEVIATION"), None)
        assert deviation is not None
        assert deviation["level"] == kw.GUARD_CONFIRMABLE
        assert deviation["old_price"] == 1500 and deviation["new_price"] == 2500

    def test_price_deviation_under_30_ok(self):
        p = make_product(price=Decimal("1800"))
        guards = no_guards(
            p, kw.build_import_item(p, "Master - Test", {}),
            matched_sku="CARD1", matched_price=1500,  # +20%
        )
        assert "PRICE_DEVIATION" not in codes(guards)

    def test_non_confirmable_guards_are_never_confirmable(self):
        for code in ("DUPLICATE_BARCODE", "DUPLICATE_CARD", "BAD_CATEGORY",
                     "MANDATORY_MISSING", "ENUM_INVALID", "BAD_SKU", "BAD_PHOTOS"):
            assert kw.GUARD_LEVELS[code] == kw.GUARD_NON_CONFIRMABLE, code
        for code in ("BAD_PRICE", "NEGATIVE_STOCK", "NO_CATEGORY"):
            assert kw.GUARD_LEVELS[code] == kw.GUARD_BLOCKING, code
        assert kw.GUARD_LEVELS["PRICE_DEVIATION"] == kw.GUARD_CONFIRMABLE


# ---------------------------------------------------------------------------
# Идемпотентность и retry-политика
# ---------------------------------------------------------------------------


class TestIdempotency:
    def test_key_changes_with_body(self):
        p = make_product()
        item1 = kw.build_import_item(p, "Master - A", {})
        item2 = kw.build_import_item(p, "Master - B", {})
        assert kw.idempotency_key(1, item1, "123") != kw.idempotency_key(1, item2, "123")

    def test_key_changes_with_user_and_barcode(self):
        p = make_product()
        item = kw.build_import_item(p, "Master - A", {})
        assert kw.idempotency_key(1, item, "x") != kw.idempotency_key(2, item, "x")
        assert kw.idempotency_key(1, item, "x") != kw.idempotency_key(1, item, "y")

    def test_same_inputs_same_key(self):
        p = make_product()
        item = kw.build_import_item(p, "Master - A", {})
        assert kw.idempotency_key(7, item, "bc") == kw.idempotency_key(7, item, "bc")


class TestRollbackInstructions:
    def test_instruction_mentions_sku_and_manual_step(self):
        text = kw.ROLLBACK_INSTRUCTION.format(sku="ABC123", job_id="j1")
        assert "ABC123" in text and "j1" in text
        assert "Kaspi API не удаляет" in text  # честность: почему вручную

    def test_barcode_rollback_is_impossible(self):
        assert "не откатывается" in kw.ROLLBACK_BARCODE_NOTE


# ---------------------------------------------------------------------------
# Дифф прайс-листа (файловая полоса, Коммит 13)
# ---------------------------------------------------------------------------


class TestPricelistDiff:
    def test_first_file_has_no_diff_baseline(self):
        diff = lane.pricelist_diff([{"sku": "A", "price": 100}], [])
        assert diff["has_previous_file"] is False
        assert diff["added_count"] == 1

    def test_added_changed_unchanged(self):
        state = [{"sku": "A", "price": 100}, {"sku": "B", "price": 200}]
        new = [{"sku": "A", "price": 150}, {"sku": "B", "price": 200}, {"sku": "C", "price": 300}]
        diff = lane.pricelist_diff(new, state)
        assert diff["added"] == ["C"]
        assert diff["changed"] == [{"sku": "A", "old": 100, "new": 150}]
        assert diff["unchanged_count"] == 1
        assert diff["removed_from_our_files"] == []

    def test_removed_detected(self):
        state = [{"sku": "A", "price": 100}, {"sku": "GONE", "price": 50}]
        diff = lane.pricelist_diff([{"sku": "A", "price": 100}], state)
        assert diff["removed_from_our_files"] == ["GONE"]
