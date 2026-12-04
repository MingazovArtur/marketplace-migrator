"""Постмортем ревью 03.12: точечные регресс-тесты С-1, С-2, Н-2, K-1.

- С-1: недоступный Redis не роняет авторизованные запросы (fail-open
  вокруг jti-блэклиста, симметрично ban_check из review-30 K-4);
- С-2: 500 от generic-обработчика выходит С ЗАГОЛОВКАМИ CORS и
  X-Request-ID (ответ формируется вне стека middleware);
- Н-2: http_exception_handler не теряет заголовки HTTPException
  (WWW-Authenticate у 401);
- K-1: повторный запрос сброса пароля не падает (таблица — история
  токенов, UNIQUE с user_id снят) и помечает предыдущий токен used.

Стиль проекта: чистые юнит-тесты без сети и БД.
"""

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request

import core.error_handler as error_handler
import services.email_service as email_service
from core.auth import get_current_user
from database.models import PasswordResetToken, User

# ---------------------------------------------------------------------------
# Стабы
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, obj):
        self._obj = obj

    def scalars(self):
        return self

    def first(self):
        return self._obj


class _FakeDB:
    def __init__(self, obj=None):
        self._obj = obj

    async def execute(self, *_a, **_k):
        return _FakeResult(self._obj)


def make_user(uid=1, token_version=None):
    return User(
        id=uid,
        username=f"u{uid}",
        email=f"u{uid}@x.io",
        role="user",
        is_active=True,
        token_version=token_version,
    )


def make_request(method="GET", headers=None):
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": "http", "method": method, "path": "/", "headers": raw, "query_string": b""}
    return Request(scope)


def bearer(token: str):
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


# ---------------------------------------------------------------------------
# С-1: jti-блэклист недоступен → fail-open
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_jti_check_fails_open_when_redis_down(monkeypatch):
    """Redis упал → авторизованный запрос проходит (не 500 на весь сайт)."""
    monkeypatch.setattr(
        "core.auth.decode_token",
        lambda token: {"sub": "1", "role": "user", "jti": "t1"},
    )

    def redis_is_down(jti):
        raise ConnectionError("redis unavailable")

    # get_current_user импортирует функцию внутри тела — патчим модуль
    monkeypatch.setattr("core.rate_limit.is_token_revoked", redis_is_down)

    req = make_request()
    user = await get_current_user(req, bearer("jwt"), _FakeDB(make_user()))
    assert user.id == 1


@pytest.mark.asyncio
async def test_revoked_jti_still_rejected(monkeypatch):
    """Блэклист доступен и токен отозван → 401 как раньше (fail-open не шире)."""
    monkeypatch.setattr(
        "core.auth.decode_token",
        lambda token: {"sub": "1", "role": "user", "jti": "t1"},
    )
    monkeypatch.setattr("core.rate_limit.is_token_revoked", lambda jti: True)

    req = make_request()
    with pytest.raises(HTTPException) as e:
        await get_current_user(req, bearer("jwt"), _FakeDB(make_user()))
    assert e.value.status_code == 401
    assert e.value.headers["WWW-Authenticate"] == "Bearer"


# ---------------------------------------------------------------------------
# С-2: 500 вне стека middleware получает CORS + X-Request-ID
# ---------------------------------------------------------------------------

ALLOWED = "https://app.example.ru"


@pytest.mark.asyncio
async def test_generic_500_carries_cors_and_request_id(monkeypatch):
    monkeypatch.setattr(error_handler, "_ALLOWED_ORIGINS", {ALLOWED})
    req = make_request(headers={"origin": ALLOWED})
    req.state.request_id = "rid-42"

    resp = await error_handler.generic_exception_handler(req, RuntimeError("boom"))

    assert resp.status_code == 500
    assert resp.headers["access-control-allow-origin"] == ALLOWED
    assert resp.headers["access-control-allow-credentials"] == "true"
    assert resp.headers["x-request-id"] == "rid-42"


@pytest.mark.asyncio
async def test_generic_500_foreign_origin_gets_no_cors(monkeypatch):
    """Чужой origin не получает CORS-заголовков (точное совпадение, не «*»)."""
    monkeypatch.setattr(error_handler, "_ALLOWED_ORIGINS", {ALLOWED})
    req = make_request(headers={"origin": "https://evil.example"})

    resp = await error_handler.generic_exception_handler(req, RuntimeError("boom"))

    assert resp.status_code == 500
    assert "access-control-allow-origin" not in resp.headers


@pytest.mark.asyncio
async def test_generic_500_request_id_from_contextvar(monkeypatch):
    """request-id берётся и из contextvar, если state не заполнен."""
    import core.logging_config as logging_config

    monkeypatch.setattr(error_handler, "_ALLOWED_ORIGINS", set())
    req = make_request()
    token = logging_config.request_id_var.set("rid-ctx")
    try:
        resp = await error_handler.generic_exception_handler(req, RuntimeError("boom"))
    finally:
        logging_config.request_id_var.reset(token)
    assert resp.headers["x-request-id"] == "rid-ctx"


# ---------------------------------------------------------------------------
# Н-2: заголовки HTTPException не теряются
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_http_exception_handler_keeps_www_authenticate():
    exc = HTTPException(
        status_code=401,
        detail="Не авторизован",
        headers={"WWW-Authenticate": "Bearer"},
    )
    resp = await error_handler.http_exception_handler(make_request(), exc)
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"


@pytest.mark.asyncio
async def test_http_exception_handler_without_headers_still_ok():
    exc = HTTPException(status_code=404, detail="Нет такого")
    resp = await error_handler.http_exception_handler(make_request(), exc)
    assert resp.status_code == 404
    assert "www-authenticate" not in resp.headers


# ---------------------------------------------------------------------------
# K-1: повторный запрос сброса пароля (таблица — история токенов)
# ---------------------------------------------------------------------------


class _ResetDB:
    """Сессия generate_reset_token: фильтры-цепочки игнорируются,
    add/commit/запросы записи фиксируются (стиль _RaceDB из
    test_auth_session_lifecycle.py)."""

    def __init__(self):
        self.added = []
        self.updates = []

    def query(self, *_a, **_k):
        return self

    def filter(self, *_a, **_k):
        return self

    def delete(self, *_a, **_k):
        return self

    def update(self, values, *_a, **_k):
        self.updates.append(values)
        return 1

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        pass

    def close(self):
        pass


def test_double_reset_request_no_integrity_error(monkeypatch):
    """Второй generate_reset_token не падает и ведёт историю, а не одну строку."""
    dbs = []

    def factory():
        db = _ResetDB()
        dbs.append(db)
        return db

    monkeypatch.setattr(email_service, "SessionLocal", factory)
    user = make_user(uid=5)

    raw1, hash1 = email_service.generate_reset_token(user)
    raw2, hash2 = email_service.generate_reset_token(user)

    # оба вызова дошли до commit без IntegrityError ( UNIQUE(user_id) снят )
    assert raw1 != raw2 and hash1 != hash2, "токены должны быть разными"
    assert len(dbs) == 2 and all(db.added for db in dbs), "оба токена записаны в историю"
    assert dbs[1].updates, "предыдущий активный токен помечен used_at"
    assert all(isinstance(t, PasswordResetToken) for t in dbs[1].added)
