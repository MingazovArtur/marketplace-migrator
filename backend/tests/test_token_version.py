"""В-1 (постмортем ревью 03.12): версия сессий token_version.

Смена пароля обязана мгновенно убивать ВСЕ ранее выданные access-JWT
(токен живёт до 24 часов), а не только запрещать новые логины.

Механизм: login кладёт в JWT claim "ver" (текущий users.token_version),
reset-password инкрементирует колонку, get_current_user сверяет версии.
Токены без claim (выданные до этого раунда) = версия 0: для действующих
пользователей остаются валидными до первой смены пароля.

Стиль проекта: чистые юнит-тесты без сети и БД — стабы как в
test_auth_session_lifecycle.py.
"""

import json

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request

import routers.auth as auth_router
import routers.email_router as email_router
from core.auth import create_access_token, decode_token, get_current_user, get_password_hash
from database.models import User
from models.schemas import ResetPasswordRequest, UserLogin

# ---------------------------------------------------------------------------
# Стабы (как в test_auth_session_lifecycle.py)
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, obj):
        self._obj = obj

    def scalars(self):
        return self

    def first(self):
        return self._obj


class _FakeDB:
    """AsyncSession-стаб: execute() возвращает заготовленного пользователя."""

    def __init__(self, obj=None):
        self._obj = obj
        self.commits = 0

    async def execute(self, *_a, **_k):
        return _FakeResult(self._obj)

    async def commit(self):
        self.commits += 1


def make_user(uid=1, token_version=None, is_active=True):
    # token_version=None имитирует неотписанный в БД инстанс (default
    # применяется при INSERT) — get_current_user обязан трактовать это как 0
    return User(
        id=uid,
        username=f"u{uid}",
        email=f"u{uid}@x.io",
        role="user",
        is_active=is_active,
        token_version=token_version,
    )


def make_request(method="GET", headers=None):
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": "http", "method": method, "path": "/", "headers": raw, "query_string": b""}
    return Request(scope)


def bearer(token: str):
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def patch_payload(monkeypatch, payload):
    monkeypatch.setattr("core.auth.decode_token", lambda token: payload)
    monkeypatch.setattr("core.rate_limit.is_token_revoked", lambda jti: False)


# ---------------------------------------------------------------------------
# Сверка ver в get_current_user
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stale_version_rejected(monkeypatch):
    """Токен со старой версией (пароль сменили после его выдачи) — 401."""
    patch_payload(monkeypatch, {"sub": "1", "role": "user", "jti": "t1", "ver": 0})
    req = make_request()
    with pytest.raises(HTTPException) as e:
        await get_current_user(req, bearer("jwt"), _FakeDB(make_user(token_version=1)))
    assert e.value.status_code == 401
    assert "отозвана" in e.value.detail


@pytest.mark.asyncio
async def test_current_version_passes(monkeypatch):
    """Токен с актуальной версией работает штатно."""
    patch_payload(monkeypatch, {"sub": "1", "role": "user", "jti": "t1", "ver": 2})
    req = make_request()
    user = await get_current_user(req, bearer("jwt"), _FakeDB(make_user(token_version=2)))
    assert user.id == 1


@pytest.mark.asyncio
async def test_legacy_token_passes_until_password_change(monkeypatch):
    """Токен без claim ver (выдан до раунда) валиден, пока token_version=0."""
    patch_payload(monkeypatch, {"sub": "1", "role": "user", "jti": "t1"})
    req = make_request()
    user = await get_current_user(req, bearer("jwt"), _FakeDB(make_user(token_version=None)))
    assert user.id == 1


@pytest.mark.asyncio
async def test_legacy_token_dies_after_password_change(monkeypatch):
    """После смены пароля (ver>0) старые токены без claim тоже мертвы."""
    patch_payload(monkeypatch, {"sub": "1", "role": "user", "jti": "t1"})
    req = make_request()
    with pytest.raises(HTTPException) as e:
        await get_current_user(req, bearer("jwt"), _FakeDB(make_user(token_version=1)))
    assert e.value.status_code == 401


def test_created_token_carries_ver_claim():
    """create_access_token прокидывает ver из data (login его туда кладёт)."""
    token = create_access_token({"sub": "1", "role": "user", "ver": 3})
    payload = decode_token(token)
    assert payload["ver"] == 3
    assert "jti" in payload  # остальные R-35 claims на месте


# ---------------------------------------------------------------------------
# Источники claim: login / reset-password
# ---------------------------------------------------------------------------


class _LoginDB:
    """Sync-сессия для login: находит заданного пользователя."""

    def __init__(self, user):
        self._user = user

    def query(self, *_a, **_k):
        return self

    def filter(self, *_a, **_k):
        return self

    def first(self):
        return self._user

    def close(self):
        pass


def test_login_token_includes_ver(monkeypatch):
    """JWT, выданный логином, несёт текущую версию сессий пользователя."""
    user = make_user(uid=9, token_version=5)
    user.hashed_password = get_password_hash("secret1")
    monkeypatch.setattr(auth_router, "SessionLocal", lambda: _LoginDB(user))
    monkeypatch.setattr(auth_router, "log_access", lambda **_k: None)

    req = make_request(method="POST")
    resp = auth_router.login.__wrapped__(UserLogin(username="u9", password="secret1"), req)

    token = json.loads(resp.body)["access_token"]
    assert decode_token(token)["ver"] == 5


@pytest.mark.asyncio
async def test_reset_password_increments_version(monkeypatch):
    """reset-password инкрементирует token_version — старые сессии умирают."""
    db_user = make_user(uid=7, token_version=2)
    db = _FakeDB(db_user)
    monkeypatch.setattr(email_router, "validate_reset_token", lambda token: make_user(uid=7))
    monkeypatch.setattr(email_router, "get_password_hash", lambda pwd: "hashed-new")
    monkeypatch.setattr(email_router, "log_access", lambda **_k: None)

    req = make_request(method="POST")
    resp = await email_router.reset_password.__wrapped__(
        req, ResetPasswordRequest(token="one-time", new_password="newpass1"), db
    )

    assert db_user.token_version == 3, "версия сессий должна вырасти на 1"
    assert db.commits == 1
    assert "Пароль изменён" in resp["message"]
