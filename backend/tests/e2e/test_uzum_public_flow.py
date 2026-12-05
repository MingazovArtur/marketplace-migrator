"""Коммит 10 (Uzum): публичный контур — uzum как цель и как источник.

Обязательный набор ТЗ п.10.3 (public):
  - uzum появляется в /api/public/config автоматически (реестр);
  - файл Ozon с target=uzum проходит: issues содержат uzum-коды
    (IKPU_MISSING и др. — blocking), envelope без 5xx;
  - .xlsm (официальный шаблон Uzum) принимается как источник и
    детектится площадкой uzum (smart-detect по «Группировка SKU»+«ИКПУ»);
  - лимиты коммита 8 действуют для target=uzum (TOO_MANY_ROWS);
  - фича-флаг UZUM_ENABLED=off: uzum нет в конфиге, target=uzum → 400;
  - beacon uzum_waitlist — в whitelist (200), левое событие — 400.
"""

import io
from pathlib import Path

import pytest

import services.public_preview as pp
from tests.e2e.test_public_preview_flow import (
    FakeRedis,
    _err_code,
    _make_xlsx,
    _upload,
)

UZUM_TEMPLATE = (
    Path(__file__).resolve().parent.parent.parent / "static" / "templates" / "uzum_official.xlsm"
)

OZON_HEADERS = ["Ozon Product ID", "Артикул", "Название товара", "Цена", "Категория", "Бренд"]


@pytest.fixture
def fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(pp, "redis_client", fake)
    return fake


def _ozon_xlsx(rows: int = 3) -> bytes:
    return _make_xlsx(
        OZON_HEADERS,
        [
            [1000 + i, f"SKU-{i}", f"Кроссовки детские {i}", 990 + i, "Обувь", "Adibas"]
            for i in range(rows)
        ],
    )


# ---------------------------------------------------------------------------
# /api/public/config: uzum появляется из реестра
# ---------------------------------------------------------------------------


def test_config_includes_uzum(client):
    r = client.get("/api/public/config")
    assert r.status_code == 200
    platforms = {p["id"]: p["name"] for p in r.json()["platforms"]}
    assert platforms.get("uzum") == "Uzum Market"


def test_config_excludes_uzum_when_disabled(client, monkeypatch):
    monkeypatch.setattr(pp.settings, "UZUM_ENABLED", False)
    r = client.get("/api/public/config")
    assert r.status_code == 200
    assert "uzum" not in {p["id"] for p in r.json()["platforms"]}


# ---------------------------------------------------------------------------
# target=uzum: файл Ozon → превью с uzum-валидацией
# ---------------------------------------------------------------------------


def test_ozon_file_target_uzum_issues_and_rules(client, fake_redis):
    r = _upload(client, "ozon.xlsx", _ozon_xlsx(), target="uzum")
    assert r.status_code == 201
    body = r.json()
    assert body["payload"]["target_platform"] == "uzum"

    # issues — uzum-коды: ИКПУ нет у всех строк (blocking, error)
    issues = body["payload"]["issues"]
    codes = {i["code"]: i for i in issues}
    assert "IKPU_MISSING" in codes
    assert codes["IKPU_MISSING"]["severity"] == "error"
    assert "tasnif.soliq.uz" in codes["IKPU_MISSING"]["fix_hint"]

    # сводка: без ИКПУ карточки блокируются (with_errors > 0)
    assert body["payload"]["summary"]["blocked_count"] > 0
    assert body["payload"]["summary"]["ready_count"] == 0


def test_target_uzum_change_endpoint(client, fake_redis):
    r = _upload(client, "ozon.xlsx", _ozon_xlsx(), target="ozon")
    assert r.status_code == 201
    token = r.json()["token"]

    r2 = client.post(f"/api/public/preview/{token}/target", json={"target": "uzum"})
    assert r2.status_code == 200
    assert r2.json()["payload"]["target_platform"] == "uzum"

    # фича-флаг: uzum выключен → цель отклоняется
    import services.public_preview as svc

    orig = svc.settings.UZUM_ENABLED
    svc.settings.UZUM_ENABLED = False
    try:
        r3 = client.post(f"/api/public/preview/{token}/target", json={"target": "uzum"})
        assert r3.status_code == 400
    finally:
        svc.settings.UZUM_ENABLED = orig


def test_target_uzum_row_limit_still_enforced(client, fake_redis):
    """Лимиты коммита 8 действуют и для цели uzum: 51 строка → TOO_MANY_ROWS."""
    r = _upload(client, "ozon.xlsx", _ozon_xlsx(rows=51), target="uzum")
    assert r.status_code == 400
    assert _err_code(r) == "TOO_MANY_ROWS"


# ---------------------------------------------------------------------------
# uzum как ИСТОЧНИК: .xlsm из кабинета
# ---------------------------------------------------------------------------


def test_xlsm_uzum_file_accepted_and_detected(client, fake_redis):
    """Эталон .xlsm с одной строкой товара детектится как источник uzum."""
    from openpyxl import load_workbook

    assert UZUM_TEMPLATE.is_file(), "эталон uzum_official.xlsm должен быть в репо"
    wb = load_workbook(io.BytesIO(UZUM_TEMPLATE.read_bytes()))
    ws = wb["Лист1"]
    ws.cell(row=4, column=1, value="Лоферы женские")
    ws.cell(row=4, column=4, value="LOFERY")
    ws.cell(row=4, column=25, value=289000)
    ws.cell(row=4, column=22, value="09603011009000000")
    buf = io.BytesIO()
    wb.save(buf)

    r = _upload(client, "card_import.xlsm", buf.getvalue(), target="ozon")
    assert r.status_code == 201
    body = r.json()
    assert body["payload"]["source_platform"] == "uzum"
    assert body["payload"]["summary"]["rows_parsed"] == 1


# ---------------------------------------------------------------------------
# Beacon: uzum_waitlist в whitelist
# ---------------------------------------------------------------------------


def test_beacon_uzum_waitlist_whitelisted(client, fake_redis):
    r = client.post(
        "/api/public/event",
        json={"event": "uzum_waitlist", "props": {"utm_campaign": "perenos-ozon-uzum"}},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True

    # левое событие — 400 (анти-спам журнала)
    r2 = client.post("/api/public/event", json={"event": "uzum_other", "props": {}})
    assert r2.status_code == 400
