"""Коммит 11 (Kaspi файловая полоса): полный цикл end-to-end.

Обязательные сценарии ТЗ:
  - upload снапшота каталога (Excel-прайс-лист кабинета) → GET каталог;
  - матчинг: точный SKU → auto, близкие model+brand → review, штрихкод
    с НКТ-валидацией; пороги приходят в ответе;
  - queue → предпросмотр: строки, need_card, delist-анализ, формат;
  - delist-guard: частичный файл без подтверждения → 409
    KASPI_DELIST_GUARD; require_full_catalog_confirm → файл собран
    (риск подтверждён продавцом); full_catalog → merge снапшота,
    никто не снимается (delist_after=0);
  - >5 складов → XML-only (гайд §5.1): формат в предпросмотре, файл
    парсится, preOrder-атрибут только при предзаказе;
  - квота 50 SKU/мес: списание после успешной генерации, повтор — дедуп,
    превышение → 403 QUOTA_EXCEEDED (envelope);
  - IDOR: чужая джоба/файл = 404, download неподтверждённой = 409;
  - searchkeys.xlsx; кривой upload → 400/413.

Redis подменяется фейком (джобы kaspi:job:*, как сессии конструктора),
файлы пишутся во временный каталог (monkeypatch kaspi_files_dir).
"""

import io
import threading
import time
import uuid
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from database.models import Product, User
from database.session import SessionLocal
from services import kaspi_file_lane as lane
from tests.e2e.conftest import login_headers, register_user

NS = {"k": "kaspiShopping"}


# ---------------------------------------------------------------------------
# Инфраструктура: фейковый Redis (TTL-семантика) + сиды
# ---------------------------------------------------------------------------


class FakeRedis:
    """Минимальный redis-клиент: set(ex=)/get — всё, что нужно джобам."""

    def __init__(self):
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float | None, str]] = {}

    def _entry(self, key):
        entry = self._store.get(key)
        if entry is None:
            return None
        exp, val = entry
        if exp is not None and exp <= time.time():
            self._store.pop(key, None)
            return None
        return entry

    def set(self, key, value, ex=None):
        with self._lock:
            self._store[key] = (time.time() + ex if ex else None, value)

    def get(self, key):
        with self._lock:
            entry = self._entry(key)
            return entry[1] if entry else None


@pytest.fixture()
def fake_redis(monkeypatch, tmp_path):
    """Джобы — в фейке, файлы — во временный каталог (не в media репо)."""
    fake = FakeRedis()
    monkeypatch.setattr(lane, "redis_client", fake)
    monkeypatch.setattr(lane, "kaspi_files_dir", lambda: tmp_path)
    return fake


def _own_user(client: TestClient, tag: str) -> tuple[int, dict]:
    username = f"kaspi-{tag}-{uuid.uuid4().hex[:6]}"
    r = register_user(client, username)
    assert r.status_code == 201, r.text
    headers = login_headers(client, username)
    with SessionLocal() as db:
        uid = db.query(User).filter(User.username == username).one().id
    return uid, headers


def _add_products(user_id: int):
    """Три товара: точный SKU, близкое имя (зона review), без SKU."""
    with SessionLocal() as db:
        db.add_all(
            [
                Product(
                    user_id=user_id,
                    name="Смартфон Apple iPhone 15 128GB Black",
                    source="ozon",
                    price=399990,
                    status="success",
                    sku="KASPI1",
                    brand="Apple",
                    barcode="4601234567893",
                    stock=7,
                ),
                Product(
                    user_id=user_id,
                    name="Ноутбук игровой MSI Katana 15",
                    source="wildberries",
                    price=450000,
                    status="success",
                    sku=None,
                    brand="MSI",
                    stock=None,
                ),
                Product(
                    user_id=user_id,
                    name="Кофемолка ручная без артикула",
                    source="ozon",
                    price=15000,
                    status="success",
                    sku=None,
                    brand=None,
                ),
            ]
        )
        db.commit()
    with SessionLocal() as db:
        return [p.id for p in db.query(Product).filter(Product.user_id == user_id).order_by(Product.id)]


def _snapshot_xlsx() -> bytes:
    """Прайс-лист из кабинета Kaspi: 3 карточки (одна — вне нашей выгрузки)."""
    wb = Workbook()
    ws = wb.active
    ws.append(["SKU", "model", "brand", "price", "PP1", "PP2", "PP3", "PP4", "PP5", "preorder"])
    ws.append(["KASPI1", "Смартфон Apple iPhone 15 128GB Black", "Apple", 405000, 10, 5, None, None, None, None])
    ws.append(["KASPI2", "Ноутбук MSI Katana 15 B13VFK", "MSI", 455000, 4, 0, None, None, None, 2])
    ws.append(["KASPI9", "Пылесос робот Xiaomi", "Xiaomi", 210000, 1, 1, None, None, None, None])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _upload_snapshot(client, headers) -> dict:
    r = client.post(
        "/api/kaspi/catalog/upload",
        files={"file": ("price_list.xlsx", _snapshot_xlsx(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return r.json()


def _queue(client, headers, product_ids, warehouses, preorder=None):
    r = client.post(
        "/api/kaspi/queue",
        json={
            "product_ids": product_ids,
            "warehouses": warehouses,
            "preorder_days": preorder,
            "company": "ООО Тест",
            "merchantid": "M-123",
        },
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return r.json()


WH2 = [{"store_id": "MSK-1", "stock": 10}, {"store_id": "MSK-2", "stock": 3}]
WH6 = [{"store_id": f"W{i}", "stock": 2} for i in range(6)]


# ---------------------------------------------------------------------------
# Полный цикл: upload → match → queue → delist-guard → confirm → download
# ---------------------------------------------------------------------------


def test_full_flow_with_delist_confirm(client, fake_redis):
    uid, headers = _own_user(client, "flow")
    pids = _add_products(uid)
    up = _upload_snapshot(client, headers)
    assert up["items"] == 3
    assert "PP1" in up["warehouses"]

    r = client.get("/api/kaspi/catalog", headers=headers)
    assert r.status_code == 200 and r.json()["count"] == 3

    r = client.post("/api/kaspi/match", json={"product_ids": pids}, headers=headers)
    assert r.status_code == 200, r.text
    items = {i["product_id"]: i for i in r.json()["items"]}
    assert items[pids[0]]["match"]["decision"] == "auto"       # точный SKU
    assert items[pids[0]]["match"]["sku"] == "KASPI1"
    assert items[pids[0]]["barcode"]["level"] == "ok"          # валидный EAN-13
    assert items[pids[1]]["match"]["decision"] == "review"     # близкое имя+бренд
    assert items[pids[2]]["match"] is None                     # совпадения нет
    assert "thresholds" in r.json()

    # Очередь: первые два товара; третий остаётся «нужна карточка»
    preview = _queue(client, headers, pids[:2], WH2)
    assert preview["rows_count"] == 2
    assert preview["excel_available"] is True and preview["format"] == "xlsx"
    assert preview["delist"] == {
        "snapshot_total": 3,
        "would_delist": 1,  # KASPI-9 вне файла
        "sample_skus": ["KASPI9"],
    }

    # Delist-guard: без подтверждения — 409 с деталями
    job_id = preview["job_id"]
    r = client.post("/api/kaspi/confirm", json={"job_id": job_id}, headers=headers)
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "KASPI_DELIST_GUARD"
    assert r.json()["error"]["details"]["would_delist"] == 1

    # С осознанным подтверждением — файл собран (риск на продавце)
    r = client.post(
        "/api/kaspi/confirm",
        json={"job_id": job_id, "require_full_catalog_confirm": True},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    confirmed = r.json()
    assert confirmed["format"] == "xlsx" and confirmed["rows"] == 2
    assert confirmed["delist_after"] == 1  # честно: KASPI-9 всё же снимется
    assert confirmed["quota"]["used"] == 2 and confirmed["quota"]["platform"] == "kaspi"

    # Download: заголовки неизменны, 2 строки, PP-остатки товара
    r = client.get(confirmed["download_url"], headers=headers)
    assert r.status_code == 200, r.text
    assert "spreadsheetml" in r.headers["content-type"]
    ws = load_workbook(io.BytesIO(r.content)).active
    assert [c.value for c in ws[1]] == list(lane.EXCEL_COLUMNS)
    assert ws.max_row == 3  # заголовок + 2 товара
    assert ws.cell(row=2, column=1).value == "KASPI1"
    assert ws.cell(row=2, column=5).value == 7  # product stock

    # Статус джобы обновился
    r = client.get(f"/api/kaspi/jobs/{job_id}", headers=headers)
    assert r.json()["status"] == "confirmed"


def test_full_catalog_merge_nobody_delists(client, fake_redis):
    uid, headers = _own_user(client, "merge")
    pids = _add_products(uid)
    _upload_snapshot(client, headers)

    preview = _queue(client, headers, pids[:2], WH2)
    r = client.post(
        "/api/kaspi/confirm",
        json={"job_id": preview["job_id"], "full_catalog": True},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rows"] == 3  # 2 товара + merge KASPI-9 из снапшота
    assert body["delist_after"] == 0  # полный каталог — никто не снимается

    r = client.get(body["download_url"], headers=headers)
    ws = load_workbook(io.BytesIO(r.content)).active
    skus = {ws.cell(row=i, column=1).value for i in (2, 3, 4)}
    assert skus == {"KASPI1", "KASPI2", "KASPI9"}
    # merged-строка хранит цену снапшота
    row9 = next(i for i in (2, 3, 4) if ws.cell(row=i, column=1).value == "KASPI9")
    assert ws.cell(row=row9, column=4).value == 210000


def test_six_warehouses_xml_only(client, fake_redis):
    uid, headers = _own_user(client, "xml")
    pids = _add_products(uid)
    _upload_snapshot(client, headers)

    preview = _queue(client, headers, pids[:2], WH6, preorder=3)
    assert preview["excel_available"] is False
    assert preview["format"] == "xml"  # >5 складов → XML-only (§5.1)

    r = client.post(
        "/api/kaspi/confirm",
        json={"job_id": preview["job_id"], "full_catalog": True},
        headers=headers,
    )
    assert r.status_code == 200 and r.json()["format"] == "xml"

    r = client.get(r.json()["download_url"], headers=headers)
    assert "xml" in r.headers["content-type"]
    root = ET.fromstring(r.content)
    assert root.tag == "{kaspiShopping}kaspi_catalog"
    offers = root.findall("k:offers/k:offer", NS)
    assert len(offers) == 3
    by_sku = {o.get("sku"): o for o in offers}
    # наши две строки: предзаказ джобы (3) на всех 6 складах
    for sku in ("KASPI1", "KASPI2"):
        avail = by_sku[sku].findall("k:availabilities/k:availability", NS)
        assert len(avail) == 6
        assert all(a.get("preOrder") == "3" for a in avail)
    # merged-строка из снапшота: предзаказа не было — атрибута нет (§5.2)
    avail9 = by_sku["KASPI9"].findall("k:availabilities/k:availability", NS)
    assert len(avail9) == 6 and all("preOrder" not in a.attrib for a in avail9)


def test_need_card_products_not_in_file(client, fake_redis):
    """Товар без SKU/матча не попадает в файл — ему нужна карточка в кабинете."""
    uid, headers = _own_user(client, "needcard")
    pids = _add_products(uid)
    _upload_snapshot(client, headers)

    preview = _queue(client, headers, pids, WH2)  # все три, включая кофемолку
    assert preview["rows_count"] == 2
    need = {n["product_id"] for n in preview["need_card"]}
    assert need == {pids[2]}
    assert "кабинете" in preview["need_card"][0]["reason"]


# ---------------------------------------------------------------------------
# IDOR и статусы джобы
# ---------------------------------------------------------------------------


def test_idor_and_job_states(client, fake_redis):
    uid_a, headers_a = _own_user(client, "idora")
    pids = _add_products(uid_a)
    _upload_snapshot(client, headers_a)
    preview = _queue(client, headers_a, pids[:2], WH2)
    job_id = preview["job_id"]

    # Чужой пользователь: джоба неотличима от несуществующей — 404
    _, headers_b = _own_user(client, "idorb")
    assert client.get(f"/api/kaspi/jobs/{job_id}", headers=headers_b).status_code == 404
    assert client.get(f"/api/kaspi/pricelist/{job_id}/download", headers=headers_b).status_code == 404
    r = client.post("/api/kaspi/confirm", json={"job_id": job_id}, headers=headers_b)
    assert r.status_code == 404

    # Владелец до подтверждения: download → 409
    assert client.get(f"/api/kaspi/pricelist/{job_id}/download", headers=headers_a).status_code == 409

    # Несуществующая джоба / истёкшая — 404
    assert client.get("/api/kaspi/jobs/nope", headers=headers_a).status_code == 404

    # Чужой каталог не виден
    assert client.get("/api/kaspi/catalog", headers=headers_b).json()["count"] == 0


# ---------------------------------------------------------------------------
# Квота
# ---------------------------------------------------------------------------


def test_quota_exceeded_after_first_file(client, fake_redis, monkeypatch):
    monkeypatch.setattr(lane.settings, "KASPI_FREE_SKU_PER_MONTH", 1)

    uid, headers = _own_user(client, "quota")
    pids = _add_products(uid)
    _upload_snapshot(client, headers)

    # Первый файл (1 товар) — ок, повтор того же товара — дедуп, лимит не тратит
    first = _queue(client, headers, pids[:1], WH2)
    r = client.post(
        "/api/kaspi/confirm",
        json={"job_id": first["job_id"], "full_catalog": True},
        headers=headers,
    )
    assert r.status_code == 200 and r.json()["quota"]["used"] == 1

    again = _queue(client, headers, pids[:1], WH2)
    r = client.post(
        "/api/kaspi/confirm",
        json={"job_id": again["job_id"], "full_catalog": True},
        headers=headers,
    )
    assert r.status_code == 200 and r.json()["consumed"] == 0  # дедуп пары (товар, kaspi)

    # Второй НОВЫЙ товар — превышение лимита 1
    third = _queue(client, headers, pids[1:2], WH2)
    r = client.post(
        "/api/kaspi/confirm",
        json={"job_id": third["job_id"], "full_catalog": True},
        headers=headers,
    )
    assert r.status_code == 403
    body = r.json()
    assert body["error"]["code"] == "QUOTA_EXCEEDED"
    assert body["error"]["details"]["limit"] == 1
    assert body["error"]["details"]["platform"] == "kaspi"
    # Квота проверена ДО генерации: файла у неподтверждённой джобы нет
    assert client.get(f"/api/kaspi/pricelist/{third['job_id']}/download", headers=headers).status_code == 409


# ---------------------------------------------------------------------------
# Search keys и защита upload
# ---------------------------------------------------------------------------


def test_searchkeys_xlsx(client, fake_redis):
    uid, headers = _own_user(client, "keys")
    _add_products(uid)
    r = client.get("/api/kaspi/searchkeys.xlsx", headers=headers)
    assert r.status_code == 200, r.text
    ws = load_workbook(io.BytesIO(r.content)).active
    assert [c.value for c in ws[1]] == ["SKU", "Поисковый запрос"]
    assert ws.cell(row=2, column=1).value == "KASPI1"  # только валидный SKU
    assert "iPhone" in ws.cell(row=2, column=2).value


def test_upload_rejects_garbage(client, fake_redis):
    _, headers = _own_user(client, "bad")

    r = client.post(
        "/api/kaspi/catalog/upload",
        files={"file": ("junk.xlsx", b"not an xlsx at all", "application/octet-stream")},
        headers=headers,
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "KASPI_LANE_ERROR"

    big = b"x" * (lane.MAX_CATALOG_FILE_BYTES + 1)
    r = client.post(
        "/api/kaspi/catalog/upload",
        files={"file": ("big.xlsx", big, "application/octet-stream")},
        headers=headers,
    )
    assert r.status_code == 413

    # Без авторизации — 401 (куки от логинов предыдущих тестов чистим)
    client.cookies.clear()
    r = client.get("/api/kaspi/catalog")
    assert r.status_code == 401
