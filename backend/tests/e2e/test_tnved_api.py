"""E2E-тесты API ТН ВЭД (routers/tnved.py) — ранее без покрытия.

Публичные suggest/search (справочник открыт анонимам — глобальный лимит),
авторизованные batch-suggest/batch-apply с изоляцией по user_id и
undo-снапшотом, валидация пакетных запросов (пусто / больше 500).
"""

from conftest import login_headers, register_user


def _seed_products(client, headers):
    """3 товара через мок-импорт (test:test) — как в соседних e2e-файлах."""
    r = client.post("/api/import", json={"key": "test:test"}, headers=headers)
    assert r.status_code == 200, r.text
    products = client.get("/api/products", headers=headers).json()
    return products if isinstance(products, list) else products.get("products", [])


# ---------------------------------------------------------------------------
# Публичные справочные эндпоинты
# ---------------------------------------------------------------------------


def test_suggest_public_and_finds_codes(client):
    r = client.get("/api/tnved/suggest", params={"name": "Футболка мужская хлопковая"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True
    assert body["suggestions"], "справочник должен находить футболки"
    first = body["suggestions"][0]
    assert first["code"].isdigit()
    assert first["description"]


def test_suggest_unknown_name_returns_empty_with_message(client):
    r = client.get("/api/tnved/suggest", params={"name": "zzzyyyxxx-qwerty-000"})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["suggestions"] == []
    assert "не найдено" in body["message"].lower()


def test_search_requires_min_two_chars(client):
    r = client.get("/api/tnved/search", params={"query": "ф"})
    assert r.status_code == 422  # min_length=2


def test_search_finds_and_limits_to_10(client):
    r = client.get("/api/tnved/search", params={"query": "футболк"})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert 1 <= body["total"] <= 10
    assert len(body["results"]) == body["total"]


# ---------------------------------------------------------------------------
# batch-suggest: авторизация и изоляция
# ---------------------------------------------------------------------------


def test_batch_suggest_requires_auth(client):
    r = client.post("/api/tnved/batch-suggest", json={"product_ids": [1]})
    assert r.status_code == 401


def test_batch_suggest_only_own_products(client, user_headers):
    import uuid

    products = _seed_products(client, user_headers)
    ids = [p["id"] for p in products]

    other = f"tnv-other-{uuid.uuid4().hex[:8]}"
    register_user(client, other)
    other_headers = login_headers(client, other)

    # чужой не видит товары пользователя — ноль строк в ответе
    r = client.post("/api/tnved/batch-suggest", json={"product_ids": ids}, headers=other_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 0
    assert body["results"] == []

    # владелец видит все три
    r = client.post("/api/tnved/batch-suggest", json={"product_ids": ids}, headers=user_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == len(ids)
    assert body["with_suggestions"] == body["total"], "мок-товары должны поддаваться подбору"
    assert body["aggregated"], "агрегат топ-кодов не пуст"


def test_batch_suggest_validation(client, user_headers):
    r = client.post("/api/tnved/batch-suggest", json={"product_ids": []}, headers=user_headers)
    assert r.status_code == 422

    r = client.post(
        "/api/tnved/batch-suggest", json={"product_ids": list(range(501))}, headers=user_headers
    )
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# batch-apply: проставление кода + изоляция
# ---------------------------------------------------------------------------


def test_batch_apply_sets_code_for_own_products(client, user_headers):
    products = _seed_products(client, user_headers)
    ids = [p["id"] for p in products]

    r = client.post(
        "/api/tnved/batch-apply",
        json={"product_ids": ids, "code": "6109100000"},
        headers=user_headers,
    )
    assert r.status_code == 200, r.text

    products = client.get("/api/products", headers=user_headers).json()
    items = products if isinstance(products, list) else products.get("products", [])
    found = {p["id"]: p for p in items}
    for pid in ids:
        assert found[pid]["okpd_code"] == "6109100000", f"товар {pid}: код не проставлен"


def test_batch_apply_rejects_empty_code(client, user_headers):
    products = _seed_products(client, user_headers)
    r = client.post(
        "/api/tnved/batch-apply",
        json={"product_ids": [products[0]["id"]], "code": "   "},
        headers=user_headers,
    )
    assert r.status_code == 400


def test_batch_apply_requires_auth(client):
    r = client.post("/api/tnved/batch-apply", json={"product_ids": [1], "code": "1"})
    assert r.status_code == 401
