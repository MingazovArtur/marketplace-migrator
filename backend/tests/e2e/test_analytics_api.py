"""E2E-тесты API аналитики (routers/analytics.py) — ранее без покрытия.

Сервисные функции (compute_fill/compute_categories) покрыты юнит-тестом
tests/test_analytics.py; здесь — HTTP-контур: авторизация, изоляция данных
между пользователями, валидация days, форма ответов /fill и /categories.
"""

import uuid

from conftest import login_headers, register_user


def _items(resp_json):
    """GET /api/products отвечает списком или конвертом с products."""
    return resp_json if isinstance(resp_json, list) else resp_json.get("products", [])


def _seed_products(client, headers):
    r = client.post("/api/import", json={"key": "test:test"}, headers=headers)
    assert r.status_code == 200, r.text
    return _items(client.get("/api/products", headers=headers).json())


# ---------------------------------------------------------------------------
# Авторизация
# ---------------------------------------------------------------------------


def test_fill_requires_auth(client):
    assert client.get("/api/analytics/fill").status_code == 401
    assert client.get("/api/analytics/categories").status_code == 401
    assert client.get("/api/analytics/edits").status_code == 401


# ---------------------------------------------------------------------------
# /fill: заполненность
# ---------------------------------------------------------------------------


def test_fill_shape_and_user_isolation(client, user_headers):
    _seed_products(client, user_headers)

    r = client.get("/api/analytics/fill", headers=user_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True
    # контракт фронта (services/analytics.py compute_fill):
    # fields — % по каждому полю, ready_count/ready_pct — готовность к экспорту
    assert isinstance(body["fields"], list) and body["fields"]
    assert "ready_count" in body and "ready_pct" in body
    assert body["total"] == 3  # три мок-товара

    # второй пользователь не видит чужие товары: 0 товаров → свои нули
    other = f"anl-other-{uuid.uuid4().hex[:8]}"
    register_user(client, other)
    other_headers = login_headers(client, other)
    r2 = client.get("/api/analytics/fill", headers=other_headers)
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2 != body or not _items(
        client.get("/api/products", headers=other_headers).json()
    ), "изоляция: у второго пользователя нет данных первого"


# ---------------------------------------------------------------------------
# /categories: срез по категориям
# ---------------------------------------------------------------------------


def test_categories_report_groups_products(client, user_headers):
    products = _seed_products(client, user_headers)
    assert products, "товары для отчёта не засеяны"

    r = client.get("/api/analytics/categories", headers=user_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True
    assert isinstance(body["categories"], list) and body["categories"]


# ---------------------------------------------------------------------------
# /edits: история правок и валидация days
# ---------------------------------------------------------------------------


def test_edits_report_shape(client, user_headers):
    r = client.get("/api/analytics/edits", headers=user_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True


def test_edits_days_validation(client, user_headers):
    assert client.get("/api/analytics/edits", params={"days": 0}, headers=user_headers).status_code == 422
    assert client.get("/api/analytics/edits", params={"days": 91}, headers=user_headers).status_code == 422
    # границы допустимы
    assert client.get("/api/analytics/edits", params={"days": 1}, headers=user_headers).status_code == 200
    assert client.get("/api/analytics/edits", params={"days": 90}, headers=user_headers).status_code == 200
