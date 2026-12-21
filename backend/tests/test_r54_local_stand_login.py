"""R54 — инцидент 07.12 «не могу войти: Failed to fetch» (юнит-уровень).

Три корня инцидента и их фиксы, покрытые здесь:

1. COOKIE_SECURE стал tri-state (None = авто-режим). Локальный docker
   compose с .env от прода (ENVIRONMENT=production) больше не роняет
   backend на старте RuntimeError'ом — флаг выводится из контекста
   деплоя: https-домен → Secure включён, localhost/LAN → выключен
   (Secure-куки по http://localhost браузер отвергает — вход невозможен).

2. 429 на /api/auth/* больше НЕ эскалирует в бан IP (record_violation).
   Пользователь, перебирающий забытый пароль, банил сам себя на
   15 минут / сутки, хотя пер-аккаунтный локдаун (R51-5) уже защищает
   от брутфорса конкретного логина.

3. Смена/сброс пароля снимает пер-аккаунтный локдаун логина — раньше
   обещание из текста 429 «…или восстановите пароль» не выполнялось:
   счётчик старых неудач жил в Redis ещё 15 минут.

Стиль проекта: чистые юнит-тесты — Settings с явными kwargs, стабы
Request/БД как в test_token_version.py, без сети и Redis.
"""

import logging

import pytest
from fastapi import HTTPException
from slowapi.errors import RateLimitExceeded
from slowapi.wrappers import Limit
from starlette.requests import Request

import routers.auth as auth_router
import routers.email_router as email_router
from core.config import (
    Settings,
    ensure_production_security,
    is_local_deployment,
)
from core.rate_limit import rate_limit_exceeded_handler
from models.schemas import ResetPasswordRequest

_PROD_KWARGS = {
    "ENVIRONMENT": "production",
    "JWT_SECRET": "real-secret-token-hex-32-bytes",
    "DATABASE_URL": "postgresql+psycopg2://u:realpass@db:5432/x",
    "POSTGRES_PASSWORD": "realpass",
    # R58 (Redis ACL): гейт прода требует пароль наравне с SECRET_KEY
    "REDIS_PASSWORD": "redis-acl-password",
}


# ---------------------------------------------------------------------------
# R54-1: авто-режим COOKIE_SECURE
# ---------------------------------------------------------------------------


def test_auto_enables_secure_for_https_domain(caplog):
    """Флаг не задан, но PUBLIC_URL — https-домен → Secure включён сам."""
    s = Settings(PUBLIC_URL="https://app.example.ru", **_PROD_KWARGS)
    assert s.COOKIE_SECURE is None
    with caplog.at_level(logging.INFO, logger="core.config"):
        ensure_production_security(s)
    assert s.COOKIE_SECURE is True
    assert "АВТОМАТИЧЕСКИ" in caplog.text


def test_auto_disables_secure_on_local_stand(caplog):
    """ИНЦИДЕНТ 07.12: прод-.env на локальном стенде (все адреса localhost)
    → Secure выключен с предупреждением, backend стартует, вход работает."""
    s = Settings(**_PROD_KWARGS)  # дефолты PUBLIC_URL=http://localhost:5173
    with caplog.at_level(logging.WARNING, logger="core.config"):
        ensure_production_security(s)
    assert s.COOKIE_SECURE is False
    assert "локальном стенде" in caplog.text


def test_auto_disables_secure_for_public_http_domain(caplog):
    """Публичный домен без HTTPS: Secure-куки браузер отвергнет по http —
    авто-режим выключает флаг и предупреждает (а не ломает вход).
    Дельта 11.2 (L1): предупреждение — «тест на misconfig» — обязано
    называть точные переменные (https в PUBLIC_URL, COOKIE_SECURE=true)."""
    s = Settings(PUBLIC_URL="http://app.example.ru", **_PROD_KWARGS)
    with caplog.at_level(logging.WARNING, logger="core.config"):
        ensure_production_security(s)
    assert s.COOKIE_SECURE is False
    assert "HTTPS" in caplog.text
    assert "PUBLIC_URL" in caplog.text
    assert "COOKIE_SECURE=true" in caplog.text


def test_explicit_false_with_https_domain_still_fails_fast():
    """R44/F3 сохранён: явный false на проде за HTTPS — единственный
    случай, когда backend отказывается стартовать (кука уехала бы по http)."""
    s = Settings(PUBLIC_URL="https://app.example.ru", COOKIE_SECURE=False, **_PROD_KWARGS)
    with pytest.raises(RuntimeError, match="COOKIE_SECURE"):
        ensure_production_security(s)


def test_explicit_false_public_http_domain_warns_and_passes(caplog):
    """Явный false на публичном http-домене — единственное рабочее значение
    (Secure по http браузер не примет): предупреждение, но не отказ.
    Дельта 11.2 (L1): в тексте — точные переменные для чек-листа деплоя."""
    s = Settings(PUBLIC_URL="http://app.example.ru", COOKIE_SECURE=False, **_PROD_KWARGS)
    with caplog.at_level(logging.WARNING, logger="core.config"):
        ensure_production_security(s)  # не поднимает исключений
    assert s.COOKIE_SECURE is False
    assert "HTTPS" in caplog.text
    assert "PUBLIC_URL" in caplog.text
    assert "COOKIE_SECURE=true" in caplog.text


def test_explicit_true_passes_gate():
    s = Settings(PUBLIC_URL="https://app.example.ru", COOKIE_SECURE=True, **_PROD_KWARGS)
    ensure_production_security(s)
    assert s.COOKIE_SECURE is True


def test_https_in_cors_origins_also_enables_secure():
    """Https может прийти и через CORS_ORIGINS, не только PUBLIC_URL."""
    s = Settings(
        PUBLIC_URL="http://localhost:5173",
        CORS_ORIGINS=["https://app.example.ru"],
        **_PROD_KWARGS,
    )
    ensure_production_security(s)
    assert s.COOKIE_SECURE is True


def test_empty_string_cookie_secure_means_auto():
    """«COOKIE_SECURE=» без значения в .env = флаг не задан (None), а не
    ошибка валидации bool: пустая строка раньше роняла весь старт."""
    s = Settings(COOKIE_SECURE="", **_PROD_KWARGS)
    assert s.COOKIE_SECURE is None


def test_dev_environment_resolves_none_immediately():
    """Вне production None резолвится в False ещё в конструкторе — роутеры
    и тесты всегда видят bool."""
    assert Settings(ENVIRONMENT="development").COOKIE_SECURE is False


# ---------------------------------------------------------------------------
# R54-1 (сопровождение): классификация стенда — is_local_deployment
# ---------------------------------------------------------------------------


def test_is_local_deployment_matrix():
    local = Settings(
        PUBLIC_URL="http://localhost:5173",
        CORS_ORIGINS=["http://127.0.0.1:5173", "http://192.168.1.50:8000"],
        APP_DOMAIN="localhost",
    )
    assert is_local_deployment(local) is True

    public_by_url = Settings(PUBLIC_URL="https://app.example.ru")
    assert is_local_deployment(public_by_url) is False

    public_by_ip = Settings(PUBLIC_URL="http://8.8.8.8:8000")
    assert is_local_deployment(public_by_ip) is False

    public_by_domain = Settings(APP_DOMAIN="app.example.ru")  # домен без схемы
    assert is_local_deployment(public_by_domain) is False


def test_is_local_deployment_private_network_is_local():
    """LAN-адреса (10.x, 192.168.x, 172.16.x) — локальный стенд: офисный
    тестовый контур без HTTPS не должен требовать Secure-кук."""
    assert is_local_deployment(Settings(PUBLIC_URL="http://10.0.0.5:8000")) is True
    assert is_local_deployment(Settings(PUBLIC_URL="http://172.16.0.1")) is True


# ---------------------------------------------------------------------------
# R54-2: 429 на /api/auth/* не эскалирует в бан IP
# ---------------------------------------------------------------------------


def _limit() -> Limit:
    """Сигнатура Limit от slowapi 0.1.10 (limits.RateLimitItem + опции)."""
    from limits import parse

    return Limit(
        limit=parse("5/minute"),
        key_func=lambda: "",
        scope=None,
        per_method=False,
        methods=None,
        error_message=None,
        exempt_when=None,
        cost=1,
        override_defaults=False,
    )


def _request_for(path: str) -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [],
        "query_string": b"",
        "server": ("testserver", 80),
        "scheme": "http",
    }
    return Request(scope)


@pytest.mark.asyncio
async def test_auth_429_does_not_record_violation(monkeypatch):
    """429 на /api/auth/login — только 429, БЕЗ записи нарушения
    (раньше 3 нарушения/час банили IP на 15 минут, 10/день — на сутки)."""

    def _fail(*a, **k):  # pragma: no cover — вызова быть не должно
        raise AssertionError("record_violation не должен вызываться на /api/auth/*")

    monkeypatch.setattr("core.rate_limit.record_violation", _fail)

    with pytest.raises(HTTPException) as e:
        await rate_limit_exceeded_handler(
            _request_for("/api/auth/login"), RateLimitExceeded(_limit())
        )
    assert e.value.status_code == 429
    assert "Повторите через минуту" in e.value.detail


@pytest.mark.asyncio
async def test_non_auth_429_still_records_violation(monkeypatch):
    """Остальные пути (миграции, импорт) эскалируют как раньше."""
    calls = []
    monkeypatch.setattr("core.rate_limit.record_violation", lambda ident: calls.append(ident))
    monkeypatch.setattr("core.rate_limit.is_banned", lambda ident: False)

    with pytest.raises(HTTPException) as e:
        await rate_limit_exceeded_handler(
            _request_for("/api/migrate/run"), RateLimitExceeded(_limit())
        )
    assert e.value.status_code == 429
    assert calls, "вне /api/auth/* нарушение должно записываться"


@pytest.mark.asyncio
async def test_auth_429_survives_redis_outage(monkeypatch):
    """Инцидент-стойкость: даже если is_banned/Redis недоступны, auth-ветка
    отвечает 429 без обращения к бан-механизму."""

    def _fail(*a, **k):  # pragma: no cover
        raise AssertionError("баны не должны проверяться на /api/auth/*")

    monkeypatch.setattr("core.rate_limit.record_violation", _fail)
    monkeypatch.setattr("core.rate_limit.is_banned", _fail)

    with pytest.raises(HTTPException) as e:
        await rate_limit_exceeded_handler(
            _request_for("/api/auth/register"), RateLimitExceeded(_limit())
        )
    assert e.value.status_code == 429


# ---------------------------------------------------------------------------
# R54-3: сброс пароля снимает пер-аккаунтный локдаун логина
# (стабы в стиле test_token_version.py)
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
        self.commits = 0

    async def execute(self, *_a, **_k):
        return _FakeResult(self._obj)

    async def commit(self):
        self.commits += 1


def _make_user(uid=1, username="locked-user"):
    from database.models import User

    return User(
        id=uid,
        username=username,
        email=f"{username}@x.io",
        role="user",
        is_active=True,
        token_version=0,
    )


@pytest.mark.asyncio
async def test_reset_password_clears_login_lockdown(monkeypatch):
    """Сброс пароля по токену из письма обязан снимать локдаун: иначе
    «восстановите пароль» из текста 429 не выполнялось ещё 15 минут."""
    cleared = []
    monkeypatch.setattr(email_router, "validate_reset_token", lambda token: _make_user())
    monkeypatch.setattr(email_router, "get_password_hash", lambda pwd: "hashed-new")
    monkeypatch.setattr(email_router, "log_access", lambda **_k: None)
    monkeypatch.setattr(auth_router, "_clear_failed_logins", lambda name: cleared.append(name))

    req = Request(
        {"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""}
    )
    resp = await email_router.reset_password.__wrapped__(
        req,
        ResetPasswordRequest(token="one-time", new_password="new-pass-123"),
        _FakeDB(_make_user()),
    )

    assert cleared == ["locked-user"], "сброс пароля должен снимать локдаун логина"
    assert "Пароль изменён" in resp["message"]


def test_set_password_script_clears_login_lockdown(monkeypatch, capsys):
    """ops-скрипт set_password.py делает то же самое (поддержка снимает
    локдаун вручную, не дожидаясь TTL 15 минут)."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "scripts" / "set_password.py"
    spec = importlib.util.spec_from_file_location("ops_script_set_password_r54", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    user = _make_user(username="ops-locked")
    cleared = []

    class _SyncDB:
        def query(self, *_a, **_k):
            return self

        def filter(self, *_a, **_k):
            return self

        def first(self):
            return user

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(mod, "SessionLocal", lambda: _SyncDB())
    monkeypatch.setattr(mod, "get_password_hash", lambda pwd: "hashed-new")
    monkeypatch.setattr("core.rate_limit.delete_counter", lambda key: cleared.append(key))
    monkeypatch.setattr(auth_router, "_login_fail_key", lambda username: f"login_fails:{username}")

    assert mod.set_password("ops-locked", "fresh-pass-789") is True
    assert cleared == ["login_fails:ops-locked"]
    assert "Пароль обновлен" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# R54-4: причина отказа входа — в серверный лог (разбор инцидентов)
# ---------------------------------------------------------------------------


def test_login_failure_reason_logged(monkeypatch, caplog):
    """401 одинаков для клиента (нет oracle), но в логе видно: опечатка
    логина или пароля — для разбора «не могу войти»."""
    from core.auth import get_password_hash
    from models.schemas import UserLogin

    user = _make_user(username="typo-user")
    user.hashed_password = get_password_hash("correct-horse")

    class _LoginDB:
        def query(self, *_a, **_k):
            return self

        def filter(self, *_a, **_k):
            return self

        def first(self):
            return user

        def close(self):
            pass

    monkeypatch.setattr(auth_router, "SessionLocal", lambda: _LoginDB())
    monkeypatch.setattr(auth_router, "log_access", lambda **_k: None)

    req = Request(
        {"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""}
    )
    with caplog.at_level(logging.WARNING, logger="routers.auth"):
        with pytest.raises(HTTPException) as e:
            auth_router.login.__wrapped__(UserLogin(username="typo-user", password="wrong"), req)
        assert e.value.status_code == 401
    assert "пароль не подошёл" in caplog.text


def test_login_failure_reason_unknown_user(monkeypatch, caplog):
    """Несуществующий логин — своя причина в логе («нет такого пользователя»)."""
    from models.schemas import UserLogin

    class _EmptyDB:
        def query(self, *_a, **_k):
            return self

        def filter(self, *_a, **_k):
            return self

        def first(self):
            return None

        def close(self):
            pass

    monkeypatch.setattr(auth_router, "SessionLocal", lambda: _EmptyDB())
    monkeypatch.setattr(auth_router, "log_access", lambda **_k: None)

    req = Request(
        {"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""}
    )
    with caplog.at_level(logging.WARNING, logger="routers.auth"):
        with pytest.raises(HTTPException) as e:
            auth_router.login.__wrapped__(
                UserLogin(username="ghost-user", password="whatever"), req
            )
        assert e.value.status_code == 401
    assert "нет такого пользователя" in caplog.text
