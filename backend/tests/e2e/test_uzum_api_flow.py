"""E2E: Uzum Seller Open API — полный контур Коммита 14 на TestClient.

Полное приложение (SQLite), сеть подменена stub-сервером httpx.MockTransport
(примеры тел — fixtures/uzum/*.json, derived from schema), Redis — фейк,
задача воркера выполняется eagerly. Живой токен не нужен — это и есть
постановка ТЗ: контракт проверяем мы, прод валидируют пользователи.
"""

import json

import httpx
import pytest

from core.config import settings
from database.session import SessionLocal
from services import uzum_api_client as api

# ---------------------------------------------------------------------------
# Стенды
# ---------------------------------------------------------------------------


class FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    def exists(self, key):
        return 1 if key in self.store else 0

    def delete(self, *keys):
        for k in keys:
            self.store.pop(k, None)

    def scan_iter(self, match=None, count=None):
        import fnmatch

        for k in list(self.store):
            if match is None or fnmatch.fnmatch(k, match):
                yield k

    def eval(self, script, numkeys, key, ttl):
        current = int(self.store.get(key) or 0) + 1
        self.store[key] = str(current)
        return current


SHOPS_BODY = [{"id": 101, "name": "Мой магазин"}]
PRODUCTS_BODY = {
    "productList": [
        {
            "productId": 5001,
            "title": "Футболка oversize",
            "skuList": [
                {
                    "skuId": 90001,
                    "skuTitle": "Футболка / M",
                    "barcode": 4780123456789,
                    "price": 100000,
                    "productTitle": "Футболка oversize",
                },
                {
                    "skuId": 90002,
                    "skuTitle": "Футболка / L",
                    "barcode": 4780123456796,
                    "price": 100000,
                    "productTitle": "Футболка oversize",
                },
            ],
        }
    ],
    "totalProductsAmount": 1,
}
STOCKS_BODY = {
    "payload": {
        "skuAmountList": [
            {"skuId": 90001, "barcode": "4780123456789", "amount": 8},
            {"skuId": 90002, "barcode": "4780123456796", "amount": 5},
        ]
    },
    "errors": [],
    "timestamp": "2026-12-22T00:00:00Z",
    "trace": None,
    "error": None,
}
RATE_HEADERS = {
    "X-RateLimit-Remaining": "7",
    "X-RateLimit-Replenish-Rate": "5",
    "X-RateLimit-Burst-Capacity": "20",
    "X-RateLimit-Requested-Tokens": "1",
    "X-RateLimit-Limit-Per-Day": "5000",
    "X-RateLimit-Remaining-Per-Day": "4993",
}


class StubServer:
    """Стаб Uzum Seller API: маршрутизирует по методу+пути, помнит запросы."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.overrides: list = []  # [(matcher, (status, headers, body))]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        # base URL = https://api-seller.uzum.uz/api/seller-openapi —
        # стаб маршрутизирует по пути БЕЗ префикса (как в спеке)
        path = request.url.path.replace("/api/seller-openapi", "", 1)
        key = (request.method, path)
        for matcher, response in reversed(self.overrides):
            if matcher == key or (callable(matcher) and matcher(request)):
                status, headers, body = response
                return httpx.Response(
                    status,
                    headers=headers,
                    content=body if isinstance(body, bytes) else json.dumps(body).encode(),
                )
        # дефолт: магазины + карточки + остатки (валидные тела из спеки)
        if key == ("GET", "/v1/shops"):
            return httpx.Response(200, headers=RATE_HEADERS, json=SHOPS_BODY)
        if key == ("GET", "/v1/product/shop/101"):
            return httpx.Response(200, headers=RATE_HEADERS, json=PRODUCTS_BODY)
        if key == ("GET", "/v3/fbs/sku/stocks"):
            return httpx.Response(200, headers=RATE_HEADERS, json=STOCKS_BODY)
        if key == ("POST", "/v1/product/101/sendPriceData"):
            return httpx.Response(200, headers=RATE_HEADERS, json={})
        if key == ("POST", "/v2/fbs/sku/stocks"):
            return httpx.Response(200, headers=RATE_HEADERS, json={})
        return httpx.Response(404, json={"errors": [{"code": "NOT_FOUND", "message": "нет"}]})

    def install(self, monkeypatch):
        real_client = httpx.Client
        stub = self

        def _factory(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(stub.handler)
            return real_client(*args, **kwargs)

        monkeypatch.setattr(api.httpx, "Client", _factory)
        return self


@pytest.fixture()
def uzum_env(monkeypatch):
    """Контур включён: флаг, ключ шифрования, фейк Redis, стаб сети, eager-задача."""
    from cryptography.fernet import Fernet

    fake = FakeRedis()
    stub = StubServer()
    monkeypatch.setattr(settings, "UZUM_API_ENABLED", True, raising=False)
    monkeypatch.setattr(
        settings, "UZUM_TOKEN_ENC_KEY", Fernet.generate_key().decode(), raising=False
    )
    monkeypatch.setattr(api, "redis_client", fake)
    monkeypatch.setattr(api.time, "sleep", lambda s: None)  # пейсинг не тормозит e2e

    from services import uzum_write

    monkeypatch.setattr(uzum_write, "redis_client", fake)

    # eager-воркер: apply_async выполняет задачу в процессе теста
    from tasks import uzum_write_commit_task

    class EagerTask:
        @staticmethod
        def apply_async(args, queue=None, **kw):
            return uzum_write_commit_task.apply(args=args)

    import tasks as tasks_pkg

    monkeypatch.setattr(tasks_pkg, "uzum_write_commit_task", EagerTask)
    return {"redis": fake, "stub": stub.install(monkeypatch)}


# ---------------------------------------------------------------------------
# Флаг выключен: все эндпоинты 404
# ---------------------------------------------------------------------------


class TestFlagOff:
    def test_all_endpoints_disabled(self, client, user_headers):
        bodies = {
            "/api/uzum-api/credentials": {"token": "flag-off-key-1234"},
            "/api/uzum-api/diagnostics": None,
            "/api/uzum-write/preview": {
                "shop_id": 1,
                "ops": [{"field": "stock", "sku_id": 1, "amount": 1}],
            },
            "/api/uzum-write/commit": {"job_id": "flag-off-job"},
            "/api/uzum-write/rollback": {"job_id": "flag-off-job"},
        }
        for method, path in [
            ("post", "/api/uzum-api/credentials"),
            ("get", "/api/uzum-api/credentials"),
            ("delete", "/api/uzum-api/credentials"),
            ("get", "/api/uzum-api/shops"),
            ("post", "/api/uzum-api/diagnostics"),
            ("post", "/api/uzum-write/preview"),
            ("post", "/api/uzum-write/commit"),
            ("get", "/api/uzum-write/jobs/abcdefgh"),
            ("post", "/api/uzum-write/rollback"),
            ("get", "/api/uzum-write/ops"),
        ]:
            kwargs = {"json": bodies.get(path)} if method == "post" else {}
            r = getattr(client, method)(path, headers=user_headers, **kwargs)
            assert r.status_code == 404, (method, path, r.status_code)
            assert r.json()["error"]["code"] == "UZUM_API_DISABLED"


# ---------------------------------------------------------------------------
# Credentials: живая проверка при сохранении, маска, 401/403-подсказки
# ---------------------------------------------------------------------------


class TestCredentials:
    def test_save_with_live_check(self, client, user_headers, uzum_env):
        r = client.post(
            "/api/uzum-api/credentials", headers=user_headers, json={"token": "uzum-live-key-1234"}
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["has_token"] is True
        assert body["masked_last4"] == "••••1234"
        assert body["shops"] == SHOPS_BODY
        assert "token" not in json.dumps(body).replace("has_token", "")

    def test_token_encrypted_at_rest(self, client, user_headers, uzum_env):
        client.post(
            "/api/uzum-api/credentials", headers=user_headers, json={"token": "uzum-plaintext-999"}
        )
        with SessionLocal() as db:
            from sqlalchemy import text

            rows = db.execute(text("SELECT token_enc FROM uzum_credentials")).fetchall()
        assert rows and rows[0][0].startswith("mf1:")
        assert "uzum-plaintext-999" not in rows[0][0]

    def test_401_hint_on_save(self, client, user_headers, uzum_env):
        uzum_env["stub"].overrides.append((("GET", "/v1/shops"), (401, {}, {"errors": []})))
        r = client.post(
            "/api/uzum-api/credentials", headers=user_headers, json={"token": "uzum-bad-key-0000"}
        )
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "UZUM_TOKEN_INVALID"
        assert "Authorization" in r.json()["error"]["message"]

    def test_403_hint_on_save(self, client, user_headers, uzum_env):
        uzum_env["stub"].overrides.append((("GET", "/v1/shops"), (403, {}, {"errors": []})))
        r = client.post(
            "/api/uzum-api/credentials", headers=user_headers, json={"token": "uzum-no-shops-000"}
        )
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "UZUM_TOKEN_FORBIDDEN"
        assert "не имеет доступа к магазинам" in r.json()["error"]["message"]

    def test_revoke(self, client, user_headers, uzum_env):
        client.post(
            "/api/uzum-api/credentials", headers=user_headers, json={"token": "uzum-revoke-key-00"}
        )
        r = client.delete("/api/uzum-api/credentials", headers=user_headers)
        assert r.status_code == 200
        assert r.json()["revoked"] is True
        info = client.get("/api/uzum-api/credentials", headers=user_headers).json()
        assert info["has_token"] is False

    def test_diagnostics_report(self, client, user_headers, uzum_env):
        client.post(
            "/api/uzum-api/credentials", headers=user_headers, json={"token": "uzum-diag-key-0001"}
        )
        r = client.post("/api/uzum-api/diagnostics", headers=user_headers)
        assert r.status_code == 200, r.text
        report = r.json()
        assert report["ok"] is True
        assert report["shops"] == SHOPS_BODY
        assert report["stocks_ok"] is True
        assert report["products_ok"] is True
        assert len(report["request_ids"]) == 3
        assert all(
            m == "GET" for m, _ in [(req.method, req.url.path) for req in uzum_env["stub"].requests]
        )


# ---------------------------------------------------------------------------
# Write-контур: preview → commit → воркер → итог/rollback/ops
# ---------------------------------------------------------------------------


OPS = [
    {"field": "price", "sku_id": 90001, "sell_price": 200000},  # +100% → deviation
    {"field": "stock", "sku_id": 90002, "amount": 42},
]


def _save_key(client, headers):
    r = client.post(
        "/api/uzum-api/credentials", headers=headers, json={"token": "uzum-write-key-00001"}
    )
    assert r.status_code == 200, r.text


class TestWriteFlow:
    def test_full_flow(self, client, user_headers, uzum_env):
        _save_key(client, user_headers)

        # 1) dry-run: дифф + guards, ноль write-вызовов
        r = client.post(
            "/api/uzum-write/preview", headers=user_headers, json={"shop_id": 101, "ops": OPS}
        )
        assert r.status_code == 200, r.text
        job = r.json()
        assert job["status"] == "preview"
        assert job["consent_required"] is True
        price_row = job["rows"][0]
        assert price_row["old_value"] == "100000"
        assert price_row["new_value"] == "200000"
        assert price_row["guards"][0]["code"] == "PRICE_DEVIATION"
        confirm_id = price_row["guards"][0]["confirm_id"]
        writes_before = [q for q in uzum_env["stub"].requests if q.method == "POST"]
        assert writes_before == []  # dry-run — ноль write-вызовов

        # 2) commit без consent → 409
        r = client.post(
            "/api/uzum-write/commit",
            headers=user_headers,
            json={"job_id": job["job_id"], "confirm_guards": [confirm_id], "consent": False},
        )
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "UZUM_WRITE_CONSENT_REQUIRED"

        # 3) commit без подтверждения guard → 409
        r = client.post(
            "/api/uzum-write/commit",
            headers=user_headers,
            json={"job_id": job["job_id"], "confirm_guards": [], "consent": True},
        )
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "UZUM_WRITE_GUARD"

        # 4) валидный commit: eager-воркер выполняется, итог в джобе
        r = client.post(
            "/api/uzum-write/commit",
            headers=user_headers,
            json={"job_id": job["job_id"], "confirm_guards": [confirm_id], "consent": True},
        )
        assert r.status_code == 200, r.text
        assert r.json()["consent_at"] is not None  # первый live-commit зафиксировал

        status = client.get(f"/api/uzum-write/jobs/{job['job_id']}", headers=user_headers).json()
        assert status["status"] == "done"
        assert status["result"]["ok"] == 2
        assert status["consent_required"] is False  # consent уже дан

        # тела write ушли строго по спеке
        def _short(req):
            return req.url.path.replace("/api/seller-openapi", "", 1)

        posts = [q for q in uzum_env["stub"].requests if q.method == "POST"]
        assert {_short(p) for p in posts} == {
            "/v1/product/101/sendPriceData",
            "/v2/fbs/sku/stocks",
        }
        price_body = json.loads(next(p for p in posts if "sendPriceData" in p.url.path).content)
        assert price_body == {
            "productId": 5001,
            "skuList": [
                {
                    "skuId": 90001,
                    "fullPrice": 200000,
                    "sellPrice": 200000,
                    "skuTitle": "Футболка / M",
                }
            ],
        }

        # 5) ops-аудит: обе операции ok, только свои (ownership ниже)
        ops = client.get("/api/uzum-write/ops", headers=user_headers).json()
        assert ops["total"] == 2
        assert all(item["status"] == "ok" for item in ops["items"])

        # 6) rollback: реверс-джоба со старыми значениями
        r = client.post(
            "/api/uzum-write/rollback", headers=user_headers, json={"job_id": job["job_id"]}
        )
        assert r.status_code == 200, r.text
        reverse = r.json()
        assert reverse["ops"] == 2
        rev = client.get(f"/api/uzum-write/jobs/{reverse['job_id']}", headers=user_headers).json()
        assert rev["kind"] == "rollback"
        rev_price = next(row for row in rev["rows"] if row["field"] == "price")
        assert rev_price["new_value"] == "100000"

    def test_job_ownership_404(self, client, user_headers, uzum_env):
        _save_key(client, user_headers)
        r = client.post(
            "/api/uzum-write/preview", headers=user_headers, json={"shop_id": 101, "ops": OPS[:1]}
        )
        job_id = r.json()["job_id"]
        # чужой пользователь: джоба неотличима от несуществующей
        from tests.e2e.conftest import login_headers, register_user

        other_name = f"uzum-other-{job_id[:6]}"
        register_user(client, other_name)
        other = login_headers(client, other_name)
        r = client.get(f"/api/uzum-write/jobs/{job_id}", headers=other)
        assert r.status_code == 404

    def test_token_missing_409(self, client, user_headers, uzum_env):
        r = client.post(
            "/api/uzum-write/preview", headers=user_headers, json={"shop_id": 101, "ops": OPS[:1]}
        )
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "UZUM_TOKEN_MISSING"


# ---------------------------------------------------------------------------
# Админ: телеметрия + kill-switch
# ---------------------------------------------------------------------------


class TestAdminPanel:
    def test_telemetry_and_kill_switch(self, client, admin_headers, user_headers, uzum_env):
        _save_key(client, user_headers)
        client.post("/api/uzum-api/diagnostics", headers=user_headers)

        summary = client.get("/api/admin/uzum-api", headers=admin_headers)
        assert summary.status_code == 200
        body = summary.json()
        assert body["flag_enabled"] is True
        assert body["kill_switch_active"] is False
        assert body["telemetry"]["total_calls"] >= 3
        assert body["telemetry"]["status_distribution"]["other"] >= 3  # 200-е

        # kill-switch: мгновенно, без рестарта
        r = client.post(
            "/api/admin/uzum-api/kill-switch", headers=admin_headers, json={"enabled": False}
        )
        assert r.status_code == 200
        assert r.json()["kill_switch_active"] is True
        blocked = client.get("/api/uzum-api/shops", headers=user_headers)
        assert blocked.status_code == 503
        assert blocked.json()["error"]["code"] == "UZUM_API_KILLED"

        client.post(
            "/api/admin/uzum-api/kill-switch", headers=admin_headers, json={"enabled": True}
        )
        ok = client.get("/api/uzum-api/shops", headers=user_headers)
        assert ok.status_code == 200

    def test_admin_requires_admin_role(self, client, user_headers, uzum_env):
        r = client.get("/api/admin/uzum-api", headers=user_headers)
        assert r.status_code == 403
