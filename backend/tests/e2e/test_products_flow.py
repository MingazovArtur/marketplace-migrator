"""E2E: добавление товара и работа с карточкой.

Товары в сервисе создаются импортом (мок-ключ для демо или файл) — других
точек входа нет, поэтому «добавление товара» = мок-импорт + полный цикл
карточки: правки, логистика, характеристики, варианты, удаление,
массовые операции, изоляция владельцев.
"""

import uuid

from conftest import login_headers, register_user


def _mock_import(client, headers) -> dict:
    """Мок-импорт: 3 товара через общий путь записи repo.bulk_import."""
    r = client.post("/api/import", json={"key": "test:test"}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _first_product(client, headers) -> dict:
    body = client.get("/api/products", headers=headers).json()
    assert body["total"] >= 1
    return body["products"][0]


# ---------------------------------------------------------------------------
# Добавление товара (мок-импорт) и чтение
# ---------------------------------------------------------------------------


def test_mock_import_creates_products(client, user_headers):
    body = _mock_import(client, user_headers)
    assert body["success"] is True
    assert body["imported"] == 3
    assert body["is_mock"] is True
    assert body["platform_name"] == "Ozon (тест)" or "Ozon" in body["platform_name"]

    products = client.get("/api/products", headers=user_headers).json()
    assert products["total"] == 3
    # статусы после импорта — pending (до миграции)
    assert all(p["status"] == "pending" for p in products["products"])
    # поля карточки сохранены
    mop = next(p for p in products["products"] if "Швабра" in p["name"])
    assert mop["price"] == 899.0
    assert mop["photos"], "фото из мок-импорта должны сохраниться"
    assert mop["source"], "у карточки должен быть ярлык источника"


def test_import_requires_auth(client):
    assert client.post("/api/import", json={"key": "test:test"}).status_code == 401


def test_stats_endpoint(client, user_headers):
    _mock_import(client, user_headers)
    r = client.get("/api/stats", headers=user_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3
    assert "by_status" in body or "pending" in str(body)


def test_get_product_by_id_fresh_data(client, user_headers):
    _mock_import(client, user_headers)
    p = _first_product(client, user_headers)
    r = client.get(f"/api/products/{p['id']}", headers=user_headers)
    assert r.status_code == 200
    assert r.json()["id"] == p["id"]
    assert r.json()["name"] == p["name"]


def test_products_isolated_between_users(client, user_headers):
    _mock_import(client, user_headers)

    other = f"other-{uuid.uuid4().hex[:8]}"
    register_user(client, other)
    other_headers = login_headers(client, other)

    # у второго пользователя пусто
    assert client.get("/api/products", headers=other_headers).json()["total"] == 0
    # и он не видит карточку первого
    p = _first_product(client, user_headers)
    assert client.get(f"/api/products/{p['id']}", headers=other_headers).status_code == 404


def test_admin_sees_any_product(client, admin_headers, user_headers):
    _mock_import(client, user_headers)
    p = _first_product(client, user_headers)
    r = client.get(f"/api/products/{p['id']}", headers=admin_headers)
    assert r.status_code == 200
    assert r.json()["id"] == p["id"]


# ---------------------------------------------------------------------------
# Правка карточки
# ---------------------------------------------------------------------------


def test_patch_product_updates_fields_and_history(client, user_headers):
    _mock_import(client, user_headers)
    p = _first_product(client, user_headers)

    r = client.patch(
        f"/api/products/{p['id']}",
        json={"price": 1500.5, "name": "Швабра PRO", "category": "Дом и сад / Швабры"},
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    assert set(r.json()["updated_fields"]) == {"name", "price", "category"}

    # свежие данные из БД (не из кэша фронта)
    fresh = client.get(f"/api/products/{p['id']}", headers=user_headers).json()
    assert fresh["name"] == "Швабра PRO"
    assert fresh["price"] == 1500.5
    assert fresh["mapped_category"] == "Дом и сад / Швабры"

    # undo-снапшот появился в истории правок
    history = client.get("/api/products/edit-history", headers=user_headers)
    assert history.status_code == 200
    labels = " ".join(str(item.get("label", "")) for item in history.json().get("history", []))
    assert "Правка товара" in labels


def test_patch_product_validation(client, user_headers):
    _mock_import(client, user_headers)
    p = _first_product(client, user_headers)

    # пустое тело
    r = client.patch(f"/api/products/{p['id']}", json={}, headers=user_headers)
    assert r.status_code == 400
    # цена должна быть > 0
    r = client.patch(f"/api/products/{p['id']}", json={"price": 0}, headers=user_headers)
    assert r.status_code == 400
    # пустое название
    r = client.patch(f"/api/products/{p['id']}", json={"name": "  "}, headers=user_headers)
    assert r.status_code == 400
    # чужой/несуществующий товар
    r = client.patch("/api/products/999999", json={"price": 10}, headers=user_headers)
    assert r.status_code == 404


def test_put_logistics(client, user_headers):
    _mock_import(client, user_headers)
    p = _first_product(client, user_headers)

    r = client.put(
        f"/api/products/{p['id']}/logistics",
        json={
            "barcode": "4600123456789",
            "package_weight_grams": 1200,
            "package_width_mm": 300,
            "package_height_mm": 150,
            "package_length_mm": 450,
            "vat_rate": "22",
            "okpd_code": "8203000100",
        },
        headers=user_headers,
    )
    assert r.status_code == 200, r.text

    fresh = client.get(f"/api/products/{p['id']}", headers=user_headers).json()
    assert fresh["barcode"] == "4600123456789"
    assert fresh["package_weight_grams"] == 1200
    assert fresh["package_width_mm"] == 300
    assert fresh["package_height_mm"] == 150
    assert fresh["package_length_mm"] == 450
    assert fresh["vat_rate"] == "22"
    assert fresh["okpd_code"] == "8203000100"


# ---------------------------------------------------------------------------
# Характеристики
# ---------------------------------------------------------------------------


def test_attributes_add_list_replace_delete(client, user_headers):
    _mock_import(client, user_headers)
    p = _first_product(client, user_headers)

    # добавление одной характеристики
    r = client.post(
        f"/api/products/{p['id']}/attributes",
        json={"name": "Материал", "value": "Пластик"},
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    attr = r.json()["attribute"]
    assert attr["name"] == "Материал"
    assert attr["value"] == "Пластик"

    # список
    r = client.get(f"/api/products/{p['id']}/attributes", headers=user_headers)
    assert r.status_code == 200
    assert any(a["name"] == "Материал" for a in r.json()["attributes"])

    # полная замена набора
    r = client.put(
        f"/api/products/{p['id']}/attributes",
        json=[
            {"name": "Материал", "value": "Металл"},
            {"name": "Цвет", "value": "Синий"},
        ],
        headers=user_headers,
    )
    assert r.status_code == 200
    assert r.json()["count"] == 2
    names = {a["name"]: a["value"] for a in r.json()["attributes"]}
    assert names == {"Материал": "Металл", "Цвет": "Синий"}

    # удаление одной
    attr_id = r.json()["attributes"][0]["id"]
    r = client.delete(f"/api/products/attributes/{attr_id}", headers=user_headers)
    assert r.status_code == 200
    remaining = client.get(f"/api/products/{p['id']}/attributes", headers=user_headers).json()
    assert len(remaining["attributes"]) == 1


def test_attributes_bulk_set(client, user_headers):
    _mock_import(client, user_headers)
    products = client.get("/api/products", headers=user_headers).json()["products"]
    ids = [p["id"] for p in products[:2]]

    r = client.put(
        "/api/products/attributes/bulk",
        json={
            "product_ids": ids,
            "attributes": [{"name": "Страна производства", "value": "Россия"}],
        },
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated"] == 2

    for pid in ids:
        attrs = client.get(f"/api/products/{pid}/attributes", headers=user_headers).json()
        assert any(a["name"] == "Страна производства" for a in attrs["attributes"])


# ---------------------------------------------------------------------------
# Варианты (SKU)
# ---------------------------------------------------------------------------


def test_variants_set_get_delete(client, user_headers):
    _mock_import(client, user_headers)
    p = _first_product(client, user_headers)

    r = client.put(
        f"/api/products/{p['id']}/variants",
        json=[
            {"sku": "MOP-S", "size": "S", "color": "Синий", "price": 890, "stock": 5},
            {"sku": "MOP-M", "size": "M", "color": "Синий", "price": 990, "stock": 3},
        ],
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 2

    r = client.get(f"/api/products/{p['id']}/variants", headers=user_headers)
    assert r.status_code == 200
    skus = {v["sku"] for v in r.json()["variants"]}
    assert skus == {"MOP-S", "MOP-M"}

    # варианты видны в карточке
    fresh = client.get(f"/api/products/{p['id']}", headers=user_headers).json()
    assert len(fresh.get("variants", [])) == 2

    variant_id = r.json()["variants"][0]["id"]
    assert (
        client.delete(f"/api/products/variants/{variant_id}", headers=user_headers).status_code
        == 200
    )
    assert (
        client.get(f"/api/products/{p['id']}/variants", headers=user_headers)
        .json()["variants"]
        .__len__()
        == 1
    )


# ---------------------------------------------------------------------------
# Удаление
# ---------------------------------------------------------------------------


def test_delete_product(client, user_headers):
    _mock_import(client, user_headers)
    p = _first_product(client, user_headers)
    assert client.delete(f"/api/products/{p['id']}", headers=user_headers).status_code == 200
    assert client.get(f"/api/products/{p['id']}", headers=user_headers).status_code == 404
    assert client.get("/api/products", headers=user_headers).json()["total"] == 2


def test_bulk_delete_and_delete_all(client, user_headers):
    _mock_import(client, user_headers)
    ids = [p["id"] for p in client.get("/api/products", headers=user_headers).json()["products"]]

    r = client.post(
        "/api/products/bulk-delete", json={"product_ids": ids[:2]}, headers=user_headers
    )
    assert r.status_code == 200
    assert r.json()["deleted"] == 2

    # delete-all требует confirm
    r = client.post("/api/products/delete-all", json={"confirm": False}, headers=user_headers)
    assert r.status_code == 400
    r = client.post("/api/products/delete-all", json={"confirm": True}, headers=user_headers)
    assert r.status_code == 200
    assert r.json()["deleted"] == 1
    assert client.get("/api/products", headers=user_headers).json()["total"] == 0


def test_dashboard_stats(client, user_headers):
    _mock_import(client, user_headers)
    r = client.get("/api/stats/dashboard", headers=user_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["totals"]["operations"] >= 1, "импорт обязан попасть в статистику операций"
    assert body["totals"]["success"] >= 1
    assert body["success_rate"] == 100.0
