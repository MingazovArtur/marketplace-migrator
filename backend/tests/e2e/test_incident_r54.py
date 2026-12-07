"""E2E-тесты фиксов инцидента 07.12 «не могу войти» (R54).

Сквозной сценарий, который не покрыть юнит-тестами:

1. Пер-аккаунтный локдаун (20 неудач / 15 минут, R51-5) + сброс пароля:
   заблокированный аккаунт после сброса пароля по токену из письма
   должен пускать сразу, а не «ещё 15 минут» (раньше счётчик старых
   неудач жил в Redis вопреки обещанию из текста 429).

2. ops-скрипт set_password.py снимает тот же локдаун (ручная поддержка).

Стиль: TestClient + стабы Redis-счётчиков как в test_security_r51.py.
"""

import importlib.util
from pathlib import Path

import pytest
from conftest import register_user


class _FakeCounters:
    """Словарь для core.rate_limit.incr_with_ttl/get_counter/delete_counter."""

    def __init__(self):
        self.store = {}

    def incr(self, key, ttl):
        self.store[key] = self.store.get(key, 0) + 1
        return self.store[key]

    def get(self, key):
        return self.store.get(key)

    def delete(self, key):
        self.store.pop(key, None)


@pytest.fixture
def fake_counters(monkeypatch):
    fc = _FakeCounters()
    import core.rate_limit as rl

    monkeypatch.setattr(rl, "incr_with_ttl", fc.incr)
    monkeypatch.setattr(rl, "get_counter", fc.get)
    monkeypatch.setattr(rl, "delete_counter", fc.delete)
    return fc


def _load_script(name: str):
    path = Path(__file__).resolve().parents[2] / "scripts" / name
    spec = importlib.util.spec_from_file_location(f"ops_script_{path.stem}_r54", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_reset_password_clears_login_lockdown_full_flow(client, fake_counters):
    """Заблокированный аккаунт (20 неудач) → сброс пароля по токену из
    письма → вход с новым паролем сразу 200, без ожидания TTL 15 минут."""
    import routers.auth as auth_router
    from database.models import User
    from database.session import SessionLocal
    from services.email_service import generate_reset_token

    username = "r54-reset-user"
    password = "old-pass-123456"
    assert register_user(client, username, password).status_code == 201

    key = auth_router._login_fail_key(username)
    fake_counters.store[key] = 20  # локдаун активен

    # Локдаун подтверждён: даже верный пароль → 429
    locked = client.post("/api/auth/login", json={"username": username, "password": password})
    assert locked.status_code == 429, locked.text

    # Пользователь «прошёл по ссылке из письма»
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == username).first()
        raw_token, _ = generate_reset_token(user)
    finally:
        db.close()

    # Сброс пароля снимает локдаун (R54)
    reset = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "new_password": "brand-new-654321"},
    )
    assert reset.status_code == 200, reset.text
    assert fake_counters.get(key) is None, "сброс пароля должен снимать локдаун"

    # Вход с новым паролем — сразу 200
    ok = client.post(
        "/api/auth/login", json={"username": username, "password": "brand-new-654321"}
    )
    assert ok.status_code == 200, ok.text


def test_set_password_script_clears_login_lockdown(client, fake_counters):
    """Поддержка через ops-скрипт: смена пароля снимает локдаун, вход
    новым паролем работает сразу."""
    import routers.auth as auth_router

    mod = _load_script("set_password.py")

    username = "r54-ops-user"
    assert register_user(client, username).status_code == 201

    key = auth_router._login_fail_key(username)
    fake_counters.store[key] = 20  # локдаун активен

    assert mod.set_password(username, "ops-fresh-789")
    assert fake_counters.get(key) is None, "set_password должен снимать локдаун"

    r = client.post("/api/auth/login", json={"username": username, "password": "ops-fresh-789"})
    assert r.status_code == 200, r.text
