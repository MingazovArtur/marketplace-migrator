"""E2E-тесты фиксов второго прохода аудита безопасности (R51, ревью).

Покрывают:
- гвард платформы в POST /api/categories/{platform}/refresh (R51-1):
  platform="*" больше не уезжает в delete_pattern (инвалидация всего кэша);
- IDOR-защиту прогресса загрузки спеков (R51-10): прогресс чужой задачи
  выглядит как несуществующий (404), владелец и админ видят;
- сброс per-account счётчика неудачных входов при успехе (R51-5): юзер
  с 19 неудачами после успешного входа не сидит на границе блокировки.

Стиль: TestClient + monkeypatch стабов Redis (в песочнице/CI без Redis
счётчики и owner-реестр работают через fakes — продовая логика та же).
"""

import pytest
from conftest import err_message, login_headers, register_user

# ---------------------------------------------------------------------------
# Стабы Redis: словарь с интерфейсом, который использует routers/export/_support
# ---------------------------------------------------------------------------


class _FakeRedis:
    def __init__(self):
        self.data = {}

    def set(self, key, value, ex=None):  # noqa: ARG002 — сигнатура redis-py
        self.data[key] = str(value)

    def get(self, key):
        return self.data.get(key)

    def delete(self, *keys):
        for k in keys:
            self.data.pop(k, None)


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


# ---------------------------------------------------------------------------
# R51-1: гвард платформы в refresh
# ---------------------------------------------------------------------------


def test_categories_refresh_unknown_platform_rejected(client, user_headers):
    """platform="*" / произвольная строка → 400, а не инвалидация кэша."""
    for bad in ("*", "hacker", "ozon;rm -rf", "categories"):
        r = client.post(f"/api/categories/{bad}/refresh", headers=user_headers)
        assert r.status_code == 400, f"platform={bad!r}: {r.status_code}"
        assert "Неизвестная площадка" in err_message(r)


def test_categories_refresh_normalizes_case_and_spaces(client, user_headers, monkeypatch):
    """«  OZON  » нормализуется гвардом до легальной площадки — регистр и
    пробелы не создают мусорных ключей кэша (безопасная толерантность)."""
    from routers.categories import catalog

    called = {}

    def fake_api(platform, key):
        called["platform"] = platform
        return []

    monkeypatch.setattr(catalog.category_service, "get_categories_with_api_key", fake_api)
    monkeypatch.setattr(catalog.cache_service, "delete_pattern", lambda pattern: None)

    r = client.post("/api/categories/%20%20OZON%20%20/refresh", headers=user_headers)
    assert r.status_code == 200, r.text
    assert called["platform"] == "ozon"  # в кэш уходит нормализованное значение


def test_categories_refresh_known_platform_passes_guard(client, user_headers, monkeypatch):
    """Легитимная площадка проходит гвард (дальше — обычная логика refresh)."""
    from routers.categories import catalog

    called = {}

    def fake_api(platform, key):
        called["platform"] = platform
        return []

    monkeypatch.setattr(catalog.category_service, "get_categories_with_api_key", fake_api)
    monkeypatch.setattr(catalog.cache_service, "delete_pattern", lambda pattern: None)

    r = client.post("/api/categories/ozon/refresh", headers=user_headers)
    assert r.status_code == 200, r.text
    assert called["platform"] == "ozon"


# ---------------------------------------------------------------------------
# R51-10: IDOR прогресса загрузки спеков
# ---------------------------------------------------------------------------


def _specs_progress_get(client, headers, task_id):
    return client.get(
        f"/api/specs/ozon/refresh/{task_id}/progress",
        headers=headers,
    )


def test_specs_progress_hidden_from_stranger(client, monkeypatch):
    """Прогресс чужой задачи — 404 (не раскрываем факт существования)."""
    import routers.export._support as support
    from routers.categories import specs_refresh

    fake = _FakeRedis()
    monkeypatch.setattr(support, "_redis", fake)
    monkeypatch.setattr(
        specs_refresh, "get_progress", lambda tid: {"status": "PROGRESS", "percent": 10}
    )

    owner = f"spec-owner-{id(fake):x}"
    reg_owner = register_user(client, owner)
    owner_headers = login_headers(client, owner)
    owner_id = reg_owner.json()["id"]

    stranger = f"spec-stranger-{id(fake):x}"
    register_user(client, stranger)
    stranger_headers = login_headers(client, stranger)

    # задачу запустил owner (роутер регистрирует владельца сразу после delay)
    support.register_export_task_owner("task-specs-1", owner_id)

    r = _specs_progress_get(client, stranger_headers, "task-specs-1")
    assert r.status_code == 404, "чужой пользователь не должен видеть прогресс"

    r = _specs_progress_get(client, owner_headers, "task-specs-1")
    assert r.status_code == 200
    assert r.json()["status"] == "PROGRESS"


def test_specs_progress_admin_exception(client, monkeypatch):
    """Админ видит любой прогресс (единый механизм с экспортом/миграциями)."""
    import routers.export._support as support
    from routers.categories import specs_refresh

    fake = _FakeRedis()
    monkeypatch.setattr(support, "_redis", fake)
    monkeypatch.setattr(
        specs_refresh, "get_progress", lambda tid: {"status": "PROGRESS", "percent": 10}
    )

    owner = f"spec-owner2-{id(fake):x}"
    reg_owner = register_user(client, owner)
    owner_id = reg_owner.json()["id"]
    support.register_export_task_owner("task-specs-2", owner_id)

    admin = f"spec-admin-{id(fake):x}"
    register_user(client, admin, password="admin-pass-123456")
    admin_headers = login_headers(client, admin, password="admin-pass-123456")
    # выдаём роль админа напрямую в БД (как делают соседние админ-тесты)
    from database.models import User
    from database.session import SessionLocal

    db = SessionLocal()
    try:
        db.query(User).filter(User.username == admin).update({"role": "admin"})
        db.commit()
    finally:
        db.close()

    r = _specs_progress_get(client, admin_headers, "task-specs-2")
    assert r.status_code == 200


def test_specs_progress_unknown_task_404(client, user_headers):
    """Случайный task_id → 404 (deny-by-default, без раскрытия)."""
    r = _specs_progress_get(client, user_headers, "no-such-task-id")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# R51-5: сброс счётчика неудачных входов при успешном входе
# ---------------------------------------------------------------------------


def test_login_lockout_reset_on_success(client, fake_counters):
    """19 неудач → успешный вход сбрасывает счётчик → следующая опечатка
    не запирает аккаунт (раньше оставался на границе 429/15мин)."""
    import routers.auth as auth_router

    username = f"lockout-{id(fake_counters):x}"
    password = "correct-pass-123456"
    reg = register_user(client, username, password)
    assert reg.status_code in (200, 201), reg.text

    key = auth_router._login_fail_key(username)
    fake_counters.store[key] = 19  # на границе: одна неудача — и локдаун

    # успешный вход — счётчик обнулён
    ok = client.post("/api/auth/login", json={"username": username, "password": password})
    assert ok.status_code == 200, ok.text
    assert fake_counters.get(key) is None, "успех должен сбрасывать счётчик"

    # одна опечатка после успеха — обычный 401, НЕ блокировка
    typo = client.post(
        "/api/auth/login", json={"username": username, "password": "wrong-pass-1"}
    )
    assert typo.status_code == 401, typo.text
    assert fake_counters.get(key) == 1

    # и вход по-прежнему работает
    again = client.post("/api/auth/login", json={"username": username, "password": password})
    assert again.status_code == 200


def test_login_lockout_blocks_after_limit(client, fake_counters):
    """20 неудач в окне → 429 даже с верным паролем (нет oracle на пароль)."""
    import routers.auth as auth_router

    username = f"locked-{id(fake_counters):x}"
    password = "correct-pass-123456"
    register_user(client, username, password)

    key = auth_router._login_fail_key(username)
    fake_counters.store[key] = 20

    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 429, r.text
    assert "15 минут" in err_message(r)
