"""E2E: создание пользователей и управление ими.

Полный цикл через HTTP (TestClient → приложение → SQLite):
  - регистрация (+ дубли email/логина, короткий пароль, кривой email);
  - вход (успех/неверный пароль/деактивированный), /me, logout с отзывом jti;
  - демо-вход;
  - админ-панель: список с поиском и счётчиками, смена роли, деактивация
    (токен умирает сразу), защита от само-изменений, журнал доступа.
"""

import uuid

from conftest import err_message, login_headers, register_user

import routers.auth as auth_router

# ---------------------------------------------------------------------------
# Регистрация
# ---------------------------------------------------------------------------


def test_register_creates_user_with_defaults(client):
    username = f"reg-{uuid.uuid4().hex[:8]}"
    r = register_user(client, username)
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["username"] == username
    assert data["email"] == f"{username}@e2e.io"
    assert data["role"] == "user", "новый пользователь — всегда role=user"
    assert data["is_active"] is True
    assert "password" not in data and "hashed_password" not in data


def test_register_duplicate_email_rejected(client):
    username = f"dup-email-{uuid.uuid4().hex[:8]}"
    assert register_user(client, username).status_code == 201
    # тот же email (username другой) → 400
    r = client.post(
        "/api/auth/register",
        json={
            "email": f"{username}@e2e.io",
            "username": f"{username}-other",
            "password": "pass-123456",
        },
    )
    assert r.status_code == 400
    assert "email" in err_message(r).lower()


def test_register_duplicate_username_rejected(client):
    username = f"dup-login-{uuid.uuid4().hex[:8]}"
    assert register_user(client, username).status_code == 201
    r = client.post(
        "/api/auth/register",
        json={
            "email": f"other-{username}@e2e.io",
            "username": username,
            "password": "pass-123456",
        },
    )
    assert r.status_code == 400
    assert "логином" in err_message(r)


def test_register_validation_errors(client):
    # короткий пароль — роутер требует минимум 8 символов (аудит R51-5)
    r = client.post(
        "/api/auth/register",
        json={"email": "short@e2e.io", "username": "short-pwd", "password": "123"},
    )
    assert r.status_code == 400
    assert "8 символов" in err_message(r)

    # 7 символов — тоже отказ (граница)
    r = client.post(
        "/api/auth/register",
        json={"email": "short7@e2e.io", "username": "short-pwd7", "password": "1234567"},
    )
    assert r.status_code == 400

    # username длиннее 64 — pydantic (аудит R51-6)
    r = client.post(
        "/api/auth/register",
        json={
            "email": "longname@e2e.io",
            "username": "u" * 70,
            "password": "pass-123456",
            "consent": True,
        },
    )
    assert r.status_code == 422

    # некорректный email — pydantic EmailStr
    r = client.post(
        "/api/auth/register",
        json={"email": "not-an-email", "username": "bad-email", "password": "pass-123456"},
    )
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Логин / профиль / logout
# ---------------------------------------------------------------------------


def test_login_success_sets_cookies(client):
    username = f"login-{uuid.uuid4().hex[:8]}"
    register_user(client, username)
    r = client.post("/api/auth/login", json={"username": username, "password": "pass-123456"})
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert body["csrf_token"]
    # httpOnly access-кука + читаемая фронтендом csrf-кука (double-submit)
    assert r.cookies.get("access_token"), "логин обязан выставить httpOnly-куку"
    assert r.cookies.get("csrf_token"), "логин обязан выставить csrf-куку"


def test_login_wrong_password(client):
    username = f"wrongpwd-{uuid.uuid4().hex[:8]}"
    register_user(client, username)
    r = client.post("/api/auth/login", json={"username": username, "password": "nope-nope"})
    assert r.status_code == 401
    assert err_message(r) == "Неверный логин или пароль"


def test_me_requires_valid_token(client):
    assert client.get("/api/auth/me").status_code == 401
    assert (
        client.get("/api/auth/me", headers={"Authorization": "Bearer garbage-token"}).status_code
        == 401
    )


def test_me_returns_current_user(client, user_headers):
    r = client.get("/api/auth/me", headers=user_headers)
    assert r.status_code == 200
    assert r.json()["role"] == "user"


def test_logout_revokes_bearer_token(client, monkeypatch):
    """Logout отзывает токен по jti: после выхода /me отвечает 401 «Токен отозван».

    Блэклист в проде живёт в Redis; в тестах — та же механика на множестве
    (revoke_token/is_token_revoked подменяются парой).
    """
    username = f"logout-{uuid.uuid4().hex[:8]}"
    register_user(client, username)
    headers = login_headers(client, username)

    revoked: set[str] = set()
    monkeypatch.setattr(auth_router, "revoke_token", lambda jti, ttl: revoked.add(jti))

    import core.rate_limit as rate_limit

    monkeypatch.setattr(rate_limit, "is_token_revoked", lambda jti: jti in revoked)

    assert client.post("/api/auth/logout", headers=headers).status_code == 200
    assert revoked, "logout обязан записать jti в блэклист"

    r = client.get("/api/auth/me", headers=headers)
    assert r.status_code == 401
    assert err_message(r) == "Токен отозван"


def test_notifications_toggle(client, user_headers):
    r = client.get("/api/auth/notifications", headers=user_headers)
    assert r.status_code == 200
    # дефолт модели: письма о пакете включены (database/models.py)
    assert r.json()["notify_batch_done"] is True

    r = client.put(
        "/api/auth/notifications", json={"notify_batch_done": False}, headers=user_headers
    )
    assert r.status_code == 200
    assert r.json()["notify_batch_done"] is False
    assert (
        client.get("/api/auth/notifications", headers=user_headers).json()["notify_batch_done"]
        is False
    )


# ---------------------------------------------------------------------------
# Демо-вход
# ---------------------------------------------------------------------------


def test_demo_login_seeded_products(client):
    r = client.post("/api/auth/demo")
    assert r.status_code == 200, r.text
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}

    products = client.get("/api/products", headers=headers)
    assert products.status_code == 200
    assert products.json()["total"] > 0, "демо-аккаунт приходит с подложенными товарами"

    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["username"] == "demo"


# ---------------------------------------------------------------------------
# Админ: пользователи, роли, деактивация
# ---------------------------------------------------------------------------


def test_admin_endpoints_forbidden_for_regular_user(client, user_headers):
    assert client.get("/api/admin/users", headers=user_headers).status_code == 403
    assert client.get("/api/admin/stats", headers=user_headers).status_code == 403
    assert client.get("/api/admin/access-logs", headers=user_headers).status_code == 403


def test_admin_lists_users_with_search_and_counters(client, admin_headers, user_headers):
    r = client.get("/api/admin/users", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["total"] >= 2  # bootstrap-админ + user из фикстуры
    sample = body["users"][0]
    assert {"id", "username", "email", "role", "is_active", "products_count"} <= set(sample)

    # поиск по имени
    me = client.get("/api/auth/me", headers=user_headers).json()
    r = client.get("/api/admin/users", params={"search": me["username"]}, headers=admin_headers)
    assert r.status_code == 200
    found = [u for u in r.json()["users"] if u["username"] == me["username"]]
    assert len(found) == 1
    assert found[0]["last_login_at"], "после логина в журнале есть время последнего входа"


def test_admin_can_promote_user_to_admin(client, admin_headers):
    username = f"promote-{uuid.uuid4().hex[:8]}"
    register_user(client, username)
    headers = login_headers(client, username)
    user_id = client.get("/api/auth/me", headers=headers).json()["id"]

    # до повышения — админ-эндпоинты закрыты
    assert client.get("/api/admin/stats", headers=headers).status_code == 403

    r = client.patch(f"/api/admin/users/{user_id}", json={"role": "admin"}, headers=admin_headers)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["role"] == "admin"

    # после повышения — открыты (роль читается из БД на каждом запросе)
    assert client.get("/api/admin/stats", headers=headers).status_code == 200


def test_admin_deactivation_kills_existing_token(client, admin_headers):
    """R-35 (К-3): is_active=False убивает уже выданный токен немедленно."""
    username = f"deact-{uuid.uuid4().hex[:8]}"
    register_user(client, username)
    headers = login_headers(client, username)
    user_id = client.get("/api/auth/me", headers=headers).json()["id"]

    r = client.patch(
        f"/api/admin/users/{user_id}", json={"is_active": False}, headers=admin_headers
    )
    assert r.status_code == 200
    assert r.json()["user"]["is_active"] is False

    # старый токен больше не работает
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    # повторный вход отклонён с 403 «Аккаунт деактивирован»
    login = client.post("/api/auth/login", json={"username": username, "password": "pass-123456"})
    assert login.status_code == 403


def test_admin_cannot_change_self(client, admin_headers):
    me = client.get("/api/auth/me", headers=admin_headers).json()
    r = client.patch(f"/api/admin/users/{me['id']}", json={"role": "user"}, headers=admin_headers)
    assert r.status_code == 400
    assert "Нельзя менять собственную" in err_message(r)


def test_admin_update_validation(client, admin_headers):
    # пустой payload и кривая роль → 400
    r = client.patch("/api/admin/users/1", json={}, headers=admin_headers)
    assert r.status_code == 400
    r = client.patch("/api/admin/users/1", json={"role": "superadmin"}, headers=admin_headers)
    assert r.status_code == 400
    # несуществующий пользователь → 404
    r = client.patch("/api/admin/users/999999", json={"role": "admin"}, headers=admin_headers)
    assert r.status_code == 404


def test_admin_stats_and_access_logs(client, admin_headers, user_headers):
    stats = client.get("/api/admin/stats", headers=admin_headers)
    assert stats.status_code == 200
    body = stats.json()
    assert body["users_total"] >= 2
    assert isinstance(body["platforms_7d"], list)

    logs = client.get("/api/admin/access-logs", params={"limit": 10}, headers=admin_headers)
    assert logs.status_code == 200
    actions = {row["action"] for row in logs.json()["logs"]}
    assert "login_success" in actions, "журнал доступа фиксирует успешные входы"
