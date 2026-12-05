"""Коммит 10 (Uzum): авторизованный контур — выгрузка на uzum end-to-end.

Сценарий ТЗ п.10.4 (auth): товар с полными uzum-полями →
GET /api/export/xlsx/uzum → 200, файл .xlsm официального шаблона
(VBA на месте, категория в C1), повторная выгрузка не тратит квоту,
превышение бесплатного лимита → 403 QUOTA_EXCEEDED (envelope).
"""

import io
import uuid
import zipfile

from fastapi.testclient import TestClient

from database.models import Product, ProductAttribute, User
from database.session import SessionLocal
from tests.e2e.conftest import login_headers, register_user


def _own_user(client: TestClient) -> tuple[int, dict]:
    """Свежий пользователь: (user_id, auth-заголовки)."""
    username = f"uzum-{uuid.uuid4().hex[:8]}"
    r = register_user(client, username)
    assert r.status_code == 201, r.text
    headers = login_headers(client, username)
    with SessionLocal() as db:
        uid = db.query(User).filter(User.username == username).one().id
    return uid, headers


def _add_products(user_id: int, count: int, first_pid: int = 1) -> None:
    """Товары, проходящие uzum-валидацию: ИКПУ, страна, вес, габариты, фото."""
    with SessionLocal() as db:
        for i in range(count):
            pid = first_pid + i
            db.add(
                Product(
                    user_id=user_id,
                    name=f"Лоферы женские {pid}",
                    source="ozon",
                    price=289000,
                    status="success",
                    description="Классические лоферы без шнурков.",
                    category="Обувь",
                    mapped_category="Обувь",
                    sku=f"LOFERY-{pid}",
                    brand="Отсутствует бренд",
                    okpd_code="09603011009000000",  # ИКПУ
                    photos=["https://img.example.com/1.jpg"],
                    weight_grams=800,
                    package_weight_grams=800,
                    package_height_mm=120,
                    package_width_mm=300,
                    package_length_mm=320,
                    stock=10,
                    attributes=[
                        ProductAttribute(name="Страна производства", value="Китай"),
                        ProductAttribute(name="Цвет", value="Чёрный"),
                    ],
                )
            )
        db.commit()


def test_export_uzum_official_xlsm(client):
    """Выгрузка: .xlsm эталонного шаблона, C1 = категория, ИКПУ в файле."""
    uid, headers = _own_user(client)
    _add_products(uid, 2)

    r = client.get("/api/export/xlsx/uzum", headers=headers)
    assert r.status_code == 200, r.text
    # Коммит 10.1: .xlsm отдаётся с macroEnabled-типом (раньше spreadsheetml)
    assert "macroenabled" in r.headers["content-type"].lower()
    assert (
        "uzum" in r.headers["content-disposition"] and ".xlsm" in r.headers["content-disposition"]
    )

    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(r.content), keep_vba=True)
    ws = wb["Лист1"]
    assert ws["C1"].value == "Обувь | 10013"  # селектор категории из эталона
    assert ws.cell(row=4, column=1).value == "Лоферы женские 1"
    assert ws.cell(row=4, column=22).value == "09603011009000000"  # ИКПУ
    assert ws.cell(row=4, column=25).value == 289000  # цена, целые сумы
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert "xl/vbaProject.bin" in z.namelist()  # макросы фильтров живы

    # повторная выгрузка тех же товаров — бесплатна (дедуп пары товар+uzum)
    r2 = client.get("/api/export/xlsx/uzum", headers=headers)
    assert r2.status_code == 200

    from services.export_quota import get_quota_usage

    assert get_quota_usage(uid, "uzum")["used"] == 2  # не 4 — дедуп сработал


def test_export_uzum_quota_403_on_excess(client, monkeypatch):
    """Превышение бесплатного лимита → 403 QUOTA_EXCEEDED, envelope с деталями."""
    import services.export_quota as quota

    monkeypatch.setattr(quota.settings, "UZUM_FREE_SKU_PER_MONTH", 3)

    uid, headers = _own_user(client)
    _add_products(uid, 3, first_pid=100)
    r = client.get("/api/export/xlsx/uzum", headers=headers)
    assert r.status_code == 200, r.text

    # 4-й НОВЫЙ товар — превышение (лимит 3, потрачено 3)
    _add_products(uid, 1, first_pid=200)
    r2 = client.get("/api/export/xlsx/uzum", headers=headers)
    assert r2.status_code == 403
    body = r2.json()
    assert body["error"]["code"] == "QUOTA_EXCEEDED"
    assert "бесплатный лимит" in body["error"]["message"].lower()
    assert body["error"]["details"]["limit"] == 3
    assert body["error"]["details"]["used"] == 3


def test_export_uzum_disabled_flag(client, monkeypatch):
    """UZUM_ENABLED=False: выгрузка на uzum → 404 (фича-флаг)."""
    import services.public_preview as pp

    uid, headers = _own_user(client)
    _add_products(uid, 1, first_pid=300)

    orig = pp.settings.UZUM_ENABLED
    pp.settings.UZUM_ENABLED = False
    try:
        r = client.get("/api/export/xlsx/uzum", headers=headers)
        assert r.status_code == 404
    finally:
        pp.settings.UZUM_ENABLED = orig


def test_export_uzum_template_endpoint(client):
    """GET /export/template/uzum отдаёт официальный .xlsm эталон."""
    _uid, headers = _own_user(client)
    r = client.get("/api/export/template/uzum", headers=headers)
    assert r.status_code == 200
    assert "uzum_official_template.xlsm" in r.headers["content-disposition"]
    # Коммит 10.1: и эталон, и выгрузка — macroEnabled-тип
    assert "macroenabled" in r.headers["content-type"].lower()
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert "xl/vbaProject.bin" in z.namelist()


def test_preview_reports_uz_placeholder_count(client):
    """Коммит 10.1: предпросмотр uzum несёт uz_placeholder_count (RU в UZ)."""
    uid, headers = _own_user(client)
    _add_products(uid, 2, first_pid=400)

    r = client.get("/api/export/preview/uzum", headers=headers)
    assert r.status_code == 200, r.text
    validation = r.json()["validation"]
    assert validation["uz_placeholder_count"] == 2  # товары без UZ-перевода

    # НДС — warning в issue-списке (пост-загрузочный чеклист)
    flat_issues = [i for block in validation["issues"] for i in block["issues"]]
    assert any(i["field"] == "vat" and i["level"] == "warning" for i in flat_issues)
