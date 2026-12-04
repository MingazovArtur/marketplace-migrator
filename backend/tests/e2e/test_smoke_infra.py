"""Смоук E2E-инфраструктуры: приложение поднимается на SQLite, health/регистрация/логин работают."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from conftest import login_headers, register_user  # noqa: E402


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["db"] is True, f"SQLite-БД должна быть доступна: {body}"


def test_register_login_me(client):
    r = register_user(client, "smoke-user")
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["username"] == "smoke-user"
    assert data["role"] == "user"

    headers = login_headers(client, "smoke-user")
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["username"] == "smoke-user"


def test_mock_import_and_products(client):
    headers = login_headers(client, "smoke-user")
    r = client.post("/api/import", json={"key": "test:test"}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 3

    r = client.get("/api/products", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3
    names = [p["name"] for p in body["products"]]
    assert any("Швабра" in n for n in names), names
