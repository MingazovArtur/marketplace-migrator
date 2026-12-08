"""Юнит-тесты проверок перед выгрузкой (Коммит 17).

Контракты ТЗ:
  - GS1-векторы: валидные/невалидные EAN-13/EAN-8/UPC-A, ведущие нули,
    не-EAN длины (9–11, 14) → checksum_warning; дубли в батче;
  - severity по PLATFORM_BARCODE_STRICT (пусто → все warning);
  - регулируемые префиксы → требуемые документы из снапшота;
    непокрытый код → CERT_UNKNOWN (warning, не blocking);
  - CERT_MISSING / CERT_EXPIRED по статусам пользователя;
  - снапшот cert_rules.json: схема, источники, префиксы 2–4 знака;
  - кэш справочника 24 ч + reset.
"""

import json

import pytest

from services import preexport_checks
from services.barcode import ean13_checksum_digit
from services.preexport_checks import match_rules, run


@pytest.fixture(autouse=True)
def _fresh_rules_cache():
    """Каждый тест — чистый кэш справочника."""
    preexport_checks.reset_rules_cache()
    yield
    preexport_checks.reset_rules_cache()


@pytest.fixture(autouse=True)
def _no_strict_platforms(monkeypatch):
    """По умолчанию strict-множество пусто (честный дефолт ТЗ)."""
    from core.config import settings

    monkeypatch.setattr(settings, "PLATFORM_BARCODE_STRICT", set(), raising=False)


def _ean13(first12: str) -> str:
    return first12 + ean13_checksum_digit(first12)


# Известные валидные векторы GS1 (контрольная цифра сходится)
VALID_EAN13 = _ean13("400638133393")  # классический пример EAN
VALID_EAN13_ZEROS = _ean13("012345678901")  # ведущие нули
VALID_EAN8 = "96385074"  # классический пример EAN-8
VALID_UPCA = "036000291452"  # классический пример UPC-A (ведущий ноль)


def _codes(issues: list[dict]) -> list[str]:
    return [i["code"] for i in issues]


# ---------------------------------------------------------------------------
# GS1: контрольная цифра, длины, ведущие нули
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("barcode", [VALID_EAN13, VALID_EAN13_ZEROS, VALID_EAN8, VALID_UPCA])
def test_valid_gs1_barcodes_produce_no_issues(barcode):
    result = run([{"id": 1, "name": "Т", "barcode": barcode}], "ozon")
    assert result["issues_by_product"] == {}


def test_invalid_ean13_checksum_is_warning():
    bad = VALID_EAN13[:-1] + str((int(VALID_EAN13[-1]) + 1) % 10)
    result = run([{"id": 1, "name": "Т", "barcode": bad}], "ozon")
    codes = _codes(result["issues_by_product"]["1"])
    assert codes == ["BARCODE_CHECKSUM"]
    assert result["issues_by_product"]["1"][0]["level"] == "warning"


@pytest.mark.parametrize("barcode", ["123456789", "12345678901234"])  # 9 и 14 знаков
def test_non_ean_lengths_give_checksum_warning(barcode):
    """Длины 9–11/14 — контрольную цифру проверить нельзя: checksum_warning."""
    result = run([{"id": 1, "name": "Т", "barcode": barcode}], "wildberries")
    codes = _codes(result["issues_by_product"]["1"])
    assert codes == ["BARCODE_CHECKSUM"]


def test_non_digit_barcode_warned():
    result = run([{"id": 1, "name": "Т", "barcode": "12AB6789"}], "ozon")
    assert "BARCODE_CHECKSUM" in _codes(result["issues_by_product"]["1"])


def test_missing_barcode():
    result = run([{"id": 1, "name": "Т", "barcode": ""}], "ozon")
    assert _codes(result["issues_by_product"]["1"]) == ["BARCODE_MISSING"]


def test_duplicate_barcodes_within_batch():
    """Дубль внутри батча — проблема у второго товара с тем же кодом."""
    result = run(
        [
            {"id": 1, "name": "А", "barcode": VALID_EAN13},
            {"id": 2, "name": "Б", "barcode": VALID_EAN13},
        ],
        "ozon",
    )
    assert result["issues_by_product"].get("1") is None  # первый — ок
    assert "BARCODE_DUPLICATE" in _codes(result["issues_by_product"]["2"])


def test_strict_platform_escalates_severity(monkeypatch):
    """PLATFORM_BARCODE_STRICT — коды становятся error; дефолт — warning."""
    from core.config import settings

    bad = VALID_EAN13[:-1] + str((int(VALID_EAN13[-1]) + 1) % 10)

    monkeypatch.setattr(settings, "PLATFORM_BARCODE_STRICT", {"kaspi"}, raising=False)
    result = run([{"id": 1, "name": "Т", "barcode": bad}], "kaspi")
    assert result["issues_by_product"]["1"][0]["level"] == "error"
    assert result["barcode_strict"] is True

    monkeypatch.setattr(settings, "PLATFORM_BARCODE_STRICT", set(), raising=False)
    result = run([{"id": 1, "name": "Т", "barcode": bad}], "kaspi")
    assert result["issues_by_product"]["1"][0]["level"] == "warning"
    assert result["barcode_strict"] is False


# ---------------------------------------------------------------------------
# ТН ВЭД: регулируемые коды → требуемые документы; непокрытые → CERT_UNKNOWN
# ---------------------------------------------------------------------------


def test_regulated_tnved_gives_required_docs():
    """Кукла (9503) — сертификат ТР ТС 008/2011 из снапшота."""
    result = run(
        [{"id": 5, "name": "Кукла", "barcode": VALID_EAN13, "okpd_code": "9503002100"}],
        "ozon",
    )
    entry = next(c for c in result["checklist"] if c["product_id"] == 5)
    assert entry["covered"] is True
    assert entry["required"][0]["doc_type"] == "certificate"
    assert entry["required"][0]["regulation"] == "ТР ТС 008/2011"
    # документов нет в cert_docs → но без статусов CERT_MISSING не эмитится
    assert result["issues_by_product"].get("5") is None


def test_longest_prefix_wins():
    """6109 (футболки 1-го слоя) — сертификат; глава 61 (декларация)
    не подмешивается: чеклист не врёт «нужны оба»."""
    matched = match_rules("6109100000")
    assert [r["doc_type"] for r in matched] == ["certificate"]
    assert matched[0]["tnved_prefix"] == "6109"

    # Пальто трикотажное 6102 — позиции в снапшоте нет → глава 61, декларация
    matched = match_rules("6102100000")
    assert [r["doc_type"] for r in matched] == ["declaration"]
    assert matched[0]["tnved_prefix"] == "61"


def test_uncovered_tnved_gives_cert_unknown_warning():
    """Непокрытый код — честное предупреждение, НЕ blocking."""
    result = run(
        [{"id": 7, "name": "Сено", "barcode": VALID_EAN13, "okpd_code": "0101210000"}],
        "ozon",
    )
    issues = result["issues_by_product"]["7"]
    assert _codes(issues) == ["CERT_UNKNOWN"]
    assert issues[0]["level"] == "warning"
    entry = next(c for c in result["checklist"] if c["product_id"] == 7)
    assert entry["covered"] is False


def test_missing_tnved_in_regulated_category():
    """Кода нет, категория регулируемая (suggest находит 9503) →
    TNVED_MISSING_REGULATED + предложенные коды."""
    result = run(
        [
            {
                "id": 9,
                "name": "Кукла мягконабивная",
                "category": "Игрушки",
                "barcode": VALID_EAN13,
            }
        ],
        "ozon",
    )
    issues = result["issues_by_product"]["9"]
    assert _codes(issues) == ["TNVED_MISSING_REGULATED"]
    assert "9503" in issues[0]["message"]  # предложенные коды в сообщении


def test_missing_tnved_unregulated_category_is_silent():
    """Нерегулируемая категория без кода — не дёргаем пользователя."""
    result = run(
        [{"id": 9, "name": "Услуга", "category": "Прочее", "barcode": VALID_EAN13}],
        "ozon",
    )
    assert result["issues_by_product"].get("9") is None


# ---------------------------------------------------------------------------
# Сертификаты: статусы пользователя
# ---------------------------------------------------------------------------


def _toy_with_docs(docs: dict) -> dict:
    return run(
        [
            {
                "id": 3,
                "name": "Кукла",
                "barcode": VALID_EAN13,
                "okpd_code": "9503002100",
            }
        ],
        "ozon",
        cert_docs={3: docs},
    )


def test_cert_missing_when_status_missing():
    result = _toy_with_docs({"certificate": {"status": "missing"}})
    assert _codes(result["issues_by_product"]["3"]) == ["CERT_MISSING"]


def test_cert_missing_when_status_unknown():
    result = _toy_with_docs({"certificate": {"status": "unknown"}})
    assert _codes(result["issues_by_product"]["3"]) == ["CERT_MISSING"]


def test_cert_expired():
    result = _toy_with_docs(
        {"certificate": {"status": "have", "expires_at": "2020-01-01T00:00:00"}}
    )
    assert _codes(result["issues_by_product"]["3"]) == ["CERT_EXPIRED"]


def test_cert_have_and_valid_no_issue():
    result = _toy_with_docs(
        {"certificate": {"status": "have", "expires_at": "2099-01-01T00:00:00"}}
    )
    assert result["issues_by_product"].get("3") is None
    entry = result["checklist"][0]
    assert entry["required"][0]["status"] == "have"


def test_cert_not_required_no_issue():
    result = _toy_with_docs({"certificate": {"status": "not_required"}})
    assert result["issues_by_product"].get("3") is None


# ---------------------------------------------------------------------------
# Снапшот cert_rules.json: схема и кэш
# ---------------------------------------------------------------------------


def test_cert_rules_snapshot_schema():
    """Гейт Коммита 17: снапшот валиден, датирован, с источниками."""
    raw = json.loads(preexport_checks._rules_path().read_text(encoding="utf-8"))
    meta = raw["_meta"]
    assert meta["snapshot_date"], "снапшот обязан иметь дату"
    assert len(meta["sources"]) >= 5, "источники обязательны (ПП 2425, ЕЭК, ТР ТС)"
    assert "disclaimer" in meta

    prefixes = set()
    for rule in raw["rules"]:
        prefix = str(rule["tnved_prefix"])
        assert prefix.isdigit() and 2 <= len(prefix) <= 4, f"префикс 2–4 цифры: {prefix}"
        assert rule["doc_type"] in preexport_checks.DOC_TYPES
        assert rule["regulation"], "regulation обязателен"
        assert rule.get("note"), "note обязателен (нюансы формы/исключения)"
        prefixes.add(prefix)
    # Покрытие топ-категорий из ТЗ
    assert len(prefixes) >= 25


def test_rules_cache_ttl_and_reset(tmp_path, monkeypatch):
    """Кэш 24 ч: повторное чтение не перечитывает файл; reset — перечитывает."""
    rules_file = tmp_path / "cert_rules.json"
    payload = json.loads(preexport_checks._rules_path().read_text(encoding="utf-8"))
    rules_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(preexport_checks, "_rules_path", lambda: rules_file)

    first = preexport_checks._load_rules_cached()
    assert first["rules"], "первое чтение — из файла"

    # Меняем файл, кэш не замечает (TTL не истёк)
    payload["rules"] = payload["rules"][:1]
    rules_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    cached = preexport_checks._load_rules_cached()
    assert len(cached["rules"]) > 1, "внутри TTL отдаётся кэш"

    # Reset → свежие данные
    preexport_checks.reset_rules_cache()
    fresh = preexport_checks._load_rules_cached()
    assert len(fresh["rules"]) == 1


def test_platform_barcode_strict_config_parsing():
    """Конфиг парсит list/CSV/JSON/пустую строку (как CORS_ORIGINS)."""
    from core.config import Settings

    assert {
        "ozon",
        "kaspi",
    } == Settings(PLATFORM_BARCODE_STRICT=["Ozon", " Kaspi "]).PLATFORM_BARCODE_STRICT
    assert {
        "ozon",
        "kaspi",
    } == Settings(PLATFORM_BARCODE_STRICT="ozon,kaspi").PLATFORM_BARCODE_STRICT
    assert {"ozon"} == Settings(PLATFORM_BARCODE_STRICT='["ozon"]').PLATFORM_BARCODE_STRICT
    assert set() == Settings(PLATFORM_BARCODE_STRICT="").PLATFORM_BARCODE_STRICT


# ---------------------------------------------------------------------------
# R56 (аудит 08.12): товары без id (анонимное публичное превью)
# ---------------------------------------------------------------------------


def test_validate_products_anon_ids_not_merged():
    """Регрессия R56: у товаров анонимного превью нет id — их issues
    не должны склеиваться в ключ "None" и размножаться на весь батч.

    Сценарий публичного превью: 3 товара из файла, битый EAN только у
    одного → BARCODE_CHECKSUM ровно у одного, with_warnings == 1.
    """
    from services.export_validator import validate_products

    anon_products = [
        {"sku": "PUB-0", "name": "Нормальный товар", "barcode": "4640012345674", "category": "Одежда"},
        {"sku": "PUB-1", "name": "Товар с битым EAN", "barcode": "4640012345675", "category": "Обувь"},
        {"sku": "PUB-2", "name": "Ещё нормальный", "barcode": "4640012345674", "category": "Электроника"},
    ]
    res = validate_products(anon_products, "ozon")

    checksum_rows = [
        b for b in res["issues"] if any(i.get("code") == "BARCODE_CHECKSUM" for i in b["issues"])
    ]
    assert len(checksum_rows) == 1, (
        "битый EAN — проблема ровно одного товара, не всего батча "
        f"(получили {len(checksum_rows)})"
    )
    assert checksum_rows[0]["name"] == "Товар с битым EAN"
    # Дубль 4640012345674 у PUB-0/PUB-2: BARCODE_DUPLICATE у второго
    dup_rows = [
        b for b in res["issues"] if any(i.get("code") == "BARCODE_DUPLICATE" for i in b["issues"])
    ]
    assert len(dup_rows) == 1 and dup_rows[0]["name"] == "Ещё нормальный"


def test_validate_products_mixed_ids_stable():
    """Смешанный батч: товары с id и без — атрибуция не путается."""
    from services.export_validator import validate_products

    products = [
        {"id": 41, "name": "С id, нормальный", "barcode": "4640012345674", "category": "Одежда"},
        {"name": "Без id, битый EAN", "barcode": "4640012345675", "category": "Обувь"},
        {"id": 43, "name": "С id, тоже нормальный", "barcode": "4640012345674", "category": "Обувь"},
    ]
    res = validate_products(products, "ozon")
    checksum_rows = [
        b for b in res["issues"] if any(i.get("code") == "BARCODE_CHECKSUM" for i in b["issues"])
    ]
    assert len(checksum_rows) == 1
    assert checksum_rows[0]["product_id"] is None  # битый EAN — у без-id товара
