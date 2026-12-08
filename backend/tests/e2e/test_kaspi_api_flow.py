"""E2E Kaspi Shop API: BYO-токен, справочники, импорт-джобы (Коммит 12).

Контракты ТЗ:
  - флаг KASPI_API_ENABLED=false (дефолт) → все /api/kaspi-api/* = 404
    KASPI_API_DISABLED, НОЛЬ сетевых вызовов (мок-транспорт роняет тест
    при попытке);
  - с флагом: сохранение токена (валидация) → маска наружу, не токен;
    токена в БД нет в открытом виде; revoke; specs отдают справочники
    (кэш per-user); джоба импорта: state в Redis, IDOR-404.

Сеть подменяется моком validate_token/categories (httpx не зовётся).
Redis — фейк из test_public_preview_flow (TTL-семантика).
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from core.config import settings
from services import kaspi_api_client as api
from services import kaspi_specs
from tests.e2e.conftest import login_headers, register_user
from tests.e2e.test_public_preview_flow import FakeRedis


def _err_code(r) -> str:
    return (r.json().get("error") or {}).get("code", "")


@pytest.fixture()
def api_on(monkeypatch):
    """Контур включен: флаг + ключ шифрования + фейк Redis + сеть отключена."""
    from cryptography.fernet import Fernet

    fake = FakeRedis()
    monkeypatch.setattr(settings, "KASPI_API_ENABLED", True, raising=False)
    monkeypatch.setattr(
        settings, "KASPI_TOKEN_ENC_KEY", Fernet.generate_key().decode(), raising=False
    )
    monkeypatch.setattr(kaspi_specs, "redis_client", fake)
    monkeypatch.setattr(api, "redis_client", fake)

    # Весь исходящий HTTP закрыт наглухо: попытка реального вызова валит тест
    def _no_network(*args, **kwargs):
        raise AssertionError("E2E: реальный сетевой вызов Kaspi API!")

    monkeypatch.setattr(api.httpx, "Client", _no_network)
    return fake


@pytest.fixture()
def no_network_guard(monkeypatch):
    """Отдельный стенд «флаг выключен»: сеть так же закрыта."""
    def _no_network(*args, **kwargs):
        raise AssertionError("E2E: сетевой вызов при выключенном флаге!")

    monkeypatch.setattr(api.httpx, "Client", _no_network)


def _user(client: TestClient, tag: str) -> tuple[int, dict]:
    username = f"kaspiapi-{tag}-{uuid.uuid4().hex[:6]}"
    assert register_user(client, username).status_code == 201
    headers = login_headers(client, username)
    from database.models import User
    from database.session import SessionLocal

    with SessionLocal() as db:
        uid = db.query(User).filter(User.username == username).one().id
    return uid, headers


# ---------------------------------------------------------------------------
# Флаг выключен (дефолт конфигурации): 404 + ноль сети
# ---------------------------------------------------------------------------


class TestFlagOff:
    def test_all_endpoints_404_disabled(self, client, user_headers, no_network_guard):
        # Тело POST-запросов валидно: pydantic-проверка идёт ДО хендлера,
        # и 422 от «пустого» тела не относится к гейту флага
        paths = [
            ("post", "/api/kaspi-api/credentials", {"token": "some-token-123"}),
            ("get", "/api/kaspi-api/credentials", None),
            ("delete", "/api/kaspi-api/credentials", None),
            ("get", "/api/kaspi-api/specs/categories", None),
            ("get", "/api/kaspi-api/specs/attributes?category=X", None),
            ("get", "/api/kaspi-api/specs/attribute-values?category=X&attribute=Y", None),
            ("post", "/api/kaspi-api/import-jobs", {"items": [{"sku": "S"}]}),
            ("get", "/api/kaspi-api/import-jobs/abc", None),
        ]
        for method, path, body in paths:
            kwargs = {"json": body} if body is not None else {}
            r = getattr(client, method)(path, headers=user_headers, **kwargs)
            assert r.status_code == 404, f"{method} {path} → {r.status_code}"
            assert _err_code(r) == "KASPI_API_DISABLED"

    def test_anonymous_needs_auth_even_with_flag_on(self, client, api_on):
        r = client.get("/api/kaspi-api/credentials")
        assert r.status_code == 401  # auth раньше флага — эндпоинт не для анонимов


# ---------------------------------------------------------------------------
# Credentials: save → mask → revoke
# ---------------------------------------------------------------------------


class TestCredentials:
    def test_save_returns_mask_not_token(self, client, api_on, monkeypatch, user_headers):
        token = f"kps-{uuid.uuid4().hex}"
        monkeypatch.setattr(api, "validate_token", lambda uid, t: True)

        r = client.post(
            "/api/kaspi-api/credentials", json={"token": token}, headers=user_headers
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["has_token"] is True
        assert token not in r.text  # токен не возвращается НИКОГДА
        assert body["masked_last4"] == f"••••{token[-4:]}"

        # в БД токена в открытом виде нет
        import sqlalchemy as sa

        from database.session import SessionLocal

        with SessionLocal() as db:
            enc = db.execute(sa.text("SELECT token_enc FROM kaspi_credentials")).scalars().all()
        assert enc and all(token not in e for e in enc)

    def test_invalid_token_is_400(self, client, api_on, monkeypatch, user_headers):
        monkeypatch.setattr(api, "validate_token", lambda uid, t: False)
        r = client.post(
            "/api/kaspi-api/credentials", json={"token": "bad-token-123"}, headers=user_headers
        )
        assert r.status_code == 400
        assert _err_code(r) == "KASPI_TOKEN_INVALID"

    def test_get_info_and_revoke(self, client, api_on, monkeypatch, user_headers):
        monkeypatch.setattr(api, "validate_token", lambda uid, t: True)
        token = f"kps-{uuid.uuid4().hex}"
        assert (
            client.post(
                "/api/kaspi-api/credentials", json={"token": token}, headers=user_headers
            ).status_code
            == 200
        )

        info = client.get("/api/kaspi-api/credentials", headers=user_headers)
        assert info.status_code == 200
        assert info.json()["has_token"] is True
        assert token not in info.text

        revoked = client.delete("/api/kaspi-api/credentials", headers=user_headers)
        assert revoked.status_code == 200
        assert revoked.json() == {"has_token": False, "revoked": True}

        # после отзыва токена specs честно просят сохранить новый
        r = client.get("/api/kaspi-api/specs/categories", headers=user_headers)
        assert r.status_code == 409
        assert _err_code(r) == "KASPI_TOKEN_MISSING"

    def test_specs_flow_with_cache(self, client, api_on, monkeypatch, user_headers):
        monkeypatch.setattr(api, "validate_token", lambda uid, t: True)
        assert (
            client.post(
                "/api/kaspi-api/credentials", json={"token": "kps-cache-token-1"}, headers=user_headers
            ).status_code
            == 200
        )

        calls = {"n": 0}

        def _fake_categories(uid, token):
            calls["n"] += 1
            return [{"code": "Master - Exercise notebooks", "title": "Тетради"}]

        monkeypatch.setattr(api, "categories", _fake_categories)

        for _ in range(3):
            r = client.get("/api/kaspi-api/specs/categories", headers=user_headers)
            assert r.status_code == 200
            assert r.json()["items"][0]["code"] == "Master - Exercise notebooks"
        # кэш 24 ч: один живой вызов на три запроса
        assert calls["n"] == 1


# ---------------------------------------------------------------------------
# Импорт-джобы: постановка, состояние, IDOR
# ---------------------------------------------------------------------------


class TestImportJobs:
    @pytest.fixture()
    def eager_dispatch(self, monkeypatch):
        """apply_async → фейк: кладёт состояние джобы прямо в Redis-фейк."""
        dispatched = []

        def _apply_async(args, queue=None, **kw):
            dispatched.append({"args": args, "queue": queue})
            user_id, items, job_id = args
            api.save_job_state(
                {
                    "job_id": job_id,
                    "user_id": user_id,
                    "status": "uploaded",
                    "import_code": "imp1",
                    "total": len(items),
                    "done": 0,
                    "result": None,
                    "error": None,
                }
            )
            return type("R", (), {"id": job_id})()

        import tasks

        monkeypatch.setattr(tasks.kaspi_api_import_task, "apply_async", _apply_async)
        return dispatched

    def test_requires_token(self, client, api_on, user_headers):
        r = client.post(
            "/api/kaspi-api/import-jobs",
            json={"items": [{"sku": "S1"}]},
            headers=user_headers,
        )
        assert r.status_code == 409
        assert _err_code(r) == "KASPI_TOKEN_MISSING"

    def test_dispatch_and_state(self, client, api_on, monkeypatch, user_headers, eager_dispatch):
        monkeypatch.setattr(api, "validate_token", lambda uid, t: True)
        assert (
            client.post(
                "/api/kaspi-api/credentials", json={"token": "kps-job-token-1"}, headers=user_headers
            ).status_code
            == 200
        )

        r = client.post(
            "/api/kaspi-api/import-jobs",
            json={"items": [{"sku": "S1"}, {"sku": "S2"}]},
            headers=user_headers,
        )
        assert r.status_code == 200, r.text
        job_id = r.json()["job_id"]

        # задача ушла в выделенную очередь kaspi_api
        assert eager_dispatch[0]["queue"] == "kaspi_api"

        state = client.get(f"/api/kaspi-api/import-jobs/{job_id}", headers=user_headers)
        assert state.status_code == 200
        body = state.json()
        assert body["status"] == "uploaded"
        assert body["total"] == 2
        assert body["import_code"] == "imp1"
        assert "user_id" not in body  # служебное поле наружу не выходит

    def test_idor_other_user_404(self, client, api_on, monkeypatch, eager_dispatch):
        monkeypatch.setattr(api, "validate_token", lambda uid, t: True)
        _, h1 = _user(client, "j1")
        _, h2 = _user(client, "j2")
        assert (
            client.post("/api/kaspi-api/credentials", json={"token": "kps-a-token-123"}, headers=h1).status_code
            == 200
        )
        r = client.post(
            "/api/kaspi-api/import-jobs", json={"items": [{"sku": "S"}]}, headers=h1
        )
        job_id = r.json()["job_id"]

        # чужая джоба неотличима от несуществующей
        assert client.get(f"/api/kaspi-api/import-jobs/{job_id}", headers=h2).status_code == 404
        assert (
            client.get("/api/kaspi-api/import-jobs/does-not-exist", headers=h2).status_code == 404
        )

    def test_unknown_job_404(self, client, api_on, user_headers):
        r = client.get("/api/kaspi-api/import-jobs/nope", headers=user_headers)
        assert r.status_code == 404
