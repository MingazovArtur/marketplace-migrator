"""E2E ops-скриптов backend/scripts (запускаются в контейнере через docker
compose exec): set_password.py — смена пароля админом/поддержкой.

Скрипт грузится по пути (importlib), а не как пакет: scripts/ — каталог
CLI-утилит без __init__.py, как их запускает docker compose exec.
"""

import importlib.util
from pathlib import Path

from tests.e2e.conftest import login_headers, register_user


def _load_script(name: str):
    path = Path(__file__).resolve().parents[2] / "scripts" / name
    spec = importlib.util.spec_from_file_location(f"ops_script_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_set_password_rotates_hash_and_revokes_old_tokens(client):
    mod = _load_script("set_password.py")

    assert register_user(client, "ops-pass-user").status_code == 201
    old_headers = login_headers(client, "ops-pass-user")  # пароль pass-123456

    assert mod.set_password("ops-pass-user", "brand-new-pass-456")

    # Старый пароль больше не логинит, новый — логинит
    r = client.post(
        "/api/auth/login", json={"username": "ops-pass-user", "password": "pass-123456"}
    )
    assert r.status_code == 401
    new_headers = login_headers(client, "ops-pass-user", "brand-new-pass-456")

    # Прежний Bearer отозван (token_version +1), новый — работает
    assert client.get("/api/products", headers=old_headers).status_code == 401
    assert client.get("/api/products", headers=new_headers).status_code == 200


def test_set_password_by_email_and_unknown_user(client):
    mod = _load_script("set_password.py")

    assert register_user(client, "ops-email-user").status_code == 201
    # Поиск и по email (create-стиль: логин может быть почтой)
    assert mod.set_password("ops-email-user@e2e.io", "via-email-789")
    login_headers(client, "ops-email-user", "via-email-789")

    # Несуществующий пользователь — отказ, без исключения
    assert not mod.set_password("no-such-user", "whatever")
