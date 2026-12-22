"""Юнит-тесты клиента Uzum Seller Open API (Коммит 14).

Инварианты контура (ТЗ 14.3/14.6):
  - флаг выключен / kill-switch → НОЛЬ сетевых вызовов;
  - SSRF: только https + домены uzum.uz, редиректы не следуются, cap 2 МБ;
  - ключ ТОЛЬКО заголовком Authorization (без Bearer), не в URL/логах;
  - X-Request-Id на каждом запросе;
  - адаптивный bucket по заголовкам X-RateLimit-* + пейсинг 1/rate;
  - дневные бюджеты (свои: чтения/write) + наблюдаемый Remaining-Per-Day;
  - 429 — пауза и повтор (wait-режим);
  - circuit breaker 5xx → 30 с per-user;
  - телеметрия пишется на каждый ответ (без ключа/PII).

Сеть подменяется httpx.MockTransport; Redis — фейк с TTL-семантикой;
time.sleep подменяется (пейсинг не тормозит тесты, но проверяется).
"""

import json as _json
import logging

import httpx
import pytest

from core.config import settings
from core.exceptions import AppException
from services import uzum_api_client as api

# ---------------------------------------------------------------------------
# Стенды
# ---------------------------------------------------------------------------


class FakeRedis:
    """Минимальный фейк Redis (get/set/exists/eval/scan_iter) + nx."""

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


def _install_no_sleep(monkeypatch):
    """sleep → рекордер: пейсинг не тормозит тесты, вызовы проверяем."""
    calls: list[float] = []
    monkeypatch.setattr(api.time, "sleep", lambda s: calls.append(s))
    return calls


@pytest.fixture()
def no_sleep(monkeypatch):
    return _install_no_sleep(monkeypatch)


@pytest.fixture(autouse=True, scope="module")
def _observation_table():
    """Таблица телеметрии в unit-БД (иначе record пишет warning — глушится,
    но чистые логи лучше; как test_export_jobs с ExportJob)."""
    from database.models import UzumApiObservation
    from database.session import engine

    UzumApiObservation.__table__.drop(engine, checkfirst=True)
    UzumApiObservation.__table__.create(engine, checkfirst=True)
    yield


@pytest.fixture()
def fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(api, "redis_client", fake)
    return fake


@pytest.fixture()
def telemetry(monkeypatch):
    """Телеметрия — в рекордер (не в БД); проверяем факты записи."""
    recorded: list[dict] = []
    monkeypatch.setattr(
        api.uzum_telemetry,
        "record",
        lambda uid, endpoint, status, latency, bucket=None, **kw: recorded.append(
            {"user_id": uid, "endpoint": endpoint, "status": status, "bucket": bucket, **kw}
        ),
    )
    return recorded


class UzumStub:
    """Транспорт-стенд: помнит запросы, отдаёт очередь ответов."""

    def __init__(self, responses=None):
        self.requests: list[httpx.Request] = []
        self.responses = list(responses or [])

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.responses:
            item = self.responses.pop(0)
            if callable(item):
                return item(request)
            status, headers, body = item
            return httpx.Response(
                status,
                headers=headers,
                content=body if isinstance(body, bytes) else _json.dumps(body).encode(),
            )
        return httpx.Response(200, json=[])

    def install(self, monkeypatch):
        real_client = httpx.Client
        stub = self

        def _factory(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(stub.handler)
            return real_client(*args, **kwargs)

        monkeypatch.setattr(api.httpx, "Client", _factory)
        return self


RATE_HEADERS_OK = {
    "X-RateLimit-Remaining": "7",
    "X-RateLimit-Replenish-Rate": "5",
    "X-RateLimit-Burst-Capacity": "20",
    "X-RateLimit-Requested-Tokens": "1",
    "X-RateLimit-Limit-Per-Day": "5000",
    "X-RateLimit-Remaining-Per-Day": "4993",
}


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "UZUM_API_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "UZUM_API_BASE_URL", "https://api-seller.uzum.uz", raising=False)
    monkeypatch.setattr(settings, "UZUM_API_RPS_START", 1.0, raising=False)
    monkeypatch.setattr(settings, "UZUM_API_READS_PER_DAY", 500, raising=False)
    monkeypatch.setattr(settings, "UZUM_API_WRITES_PER_DAY", 200, raising=False)


# ---------------------------------------------------------------------------
# Флаг и kill-switch: ноль сетевых вызовов
# ---------------------------------------------------------------------------


class TestFlagOff:
    def test_ensure_enabled_raises_404(self, monkeypatch):
        monkeypatch.setattr(settings, "UZUM_API_ENABLED", False, raising=False)
        with pytest.raises(AppException) as e:
            api.ensure_enabled()
        assert e.value.status_code == 404
        assert e.value.error_code == "UZUM_API_DISABLED"

    def test_kill_switch_raises_503(self, monkeypatch, fake_redis):
        """Runtime kill-switch (14.1/14.5): мгновенное выключение при инциденте."""
        monkeypatch.setattr(settings, "UZUM_API_ENABLED", True, raising=False)
        api.kill_switch_on()
        with pytest.raises(AppException) as e:
            api.ensure_enabled()
        assert e.value.status_code == 503
        assert e.value.error_code == "UZUM_API_KILLED"
        api.kill_switch_off()
        api.ensure_enabled()  # снова работает

    def test_methods_raise_before_network(self, monkeypatch, fake_redis, no_sleep):
        monkeypatch.setattr(settings, "UZUM_API_ENABLED", False, raising=False)
        called = {"n": 0}

        def _boom(*args, **kwargs):
            called["n"] += 1
            raise AssertionError("сетевой вызов при выключенном контуре!")

        monkeypatch.setattr(api.httpx, "Client", _boom)
        for method, args in [
            (api.shops, (1, "token")),
            (api.set_stocks, (1, "token", {"skuAmountList": [{"barcode": "1", "amount": 1}]})),
        ]:
            with pytest.raises(AppException) as e:
                method(*args)
            assert e.value.error_code == "UZUM_API_DISABLED"
        assert called["n"] == 0


# ---------------------------------------------------------------------------
# SSRF-инварианты
# ---------------------------------------------------------------------------


class TestSSRF:
    @pytest.mark.parametrize(
        "base",
        [
            "http://api-seller.uzum.uz",  # не https
            "https://evil.example.com",  # чужой домен
            "https://localhost",  # внутренний адрес
            "https://127.0.0.1",  # loopback
            "https://uzum.uz.evil.com",  # суффикс-подделка
            "not-a-url",
        ],
    )
    def test_origin_whitelist_rejects(self, enabled, monkeypatch, fake_redis, base):
        monkeypatch.setattr(settings, "UZUM_API_BASE_URL", base, raising=False)
        with pytest.raises(AppException) as e:
            api.shops(1, "token")
        assert e.value.error_code == "UZUM_API_MISCONFIGURED"

    def test_subdomain_allowed(self, enabled, monkeypatch, fake_redis, no_sleep):
        monkeypatch.setattr(
            settings,
            "UZUM_API_BASE_URL",
            "https://api-seller.uzum.uz/api/seller-openapi",
            raising=False,
        )
        stub = UzumStub().install(monkeypatch)
        assert isinstance(api.shops(1, "t"), list)
        assert str(stub.requests[0].url).startswith(
            "https://api-seller.uzum.uz/api/seller-openapi/"
        )

    def test_redirect_not_followed(self, enabled, monkeypatch, fake_redis, no_sleep):
        stub = UzumStub(responses=[(302, {"Location": "https://evil.example.com/x"}, b"")]).install(
            monkeypatch
        )
        with pytest.raises(AppException) as e:
            api.shops(1, "token")
        assert e.value.status_code == 503
        assert "редирект" in e.value.message
        assert len(stub.requests) == 1

    def test_response_cap_2mb(self, enabled, monkeypatch, fake_redis, no_sleep):
        monkeypatch.setattr(settings, "UZUM_API_MAX_RESPONSE_BYTES", 1024, raising=False)
        UzumStub(responses=[(200, {}, b"x" * 4096)]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.shops(1, "token")
        assert "МБ" in e.value.message or "обрезан" in e.value.message


# ---------------------------------------------------------------------------
# Адаптивный bucket, пейсинг, бюджеты, 429, breaker
# ---------------------------------------------------------------------------


class TestAdaptiveBucket:
    def test_headers_update_bucket(self, enabled, monkeypatch, fake_redis, no_sleep, telemetry):
        UzumStub(responses=[(200, RATE_HEADERS_OK, [])]).install(monkeypatch)
        api.shops(1, "t")
        bucket = api.load_bucket(1)
        assert bucket["tokens"] == 7
        assert bucket["replenish_rate"] == 5
        assert bucket["burst"] == 20
        assert bucket["daily_limit"] == 5000
        assert bucket["daily_remaining"] == 4993

    def test_pacing_uses_start_rps_before_headers(self, enabled, fake_redis, no_sleep):
        """До первых ответов — консервативный UZUM_API_RPS_START (1 r/s)."""
        assert api._pacing_delay_sec(1) == 0.0  # ещё ни одного запроса
        api._mark_pacing(1)
        delay = api._pacing_delay_sec(1)
        assert 0 < delay <= 1.0  # слот через 1/1.0 сек

    def test_pacing_adapts_to_replenish_rate(self, enabled, monkeypatch, fake_redis, no_sleep):
        UzumStub(responses=[(200, RATE_HEADERS_OK, [])]).install(monkeypatch)
        api.shops(1, "t")
        api._mark_pacing(1)
        delay = api._pacing_delay_sec(1)
        assert 0 < delay <= 0.2 + 1e-6  # слот через 1/5 сек (Replenish-Rate)

    def test_observed_daily_exhausted(self, enabled, monkeypatch, fake_redis, no_sleep):
        """Remaining-Per-Day=0 → 429 UZUM_API_DAILY до сетевого вызова."""
        UzumStub(
            responses=[
                (200, {**RATE_HEADERS_OK, "X-RateLimit-Remaining-Per-Day": "0"}, []),
                (
                    200,
                    {**RATE_HEADERS_OK, "X-RateLimit-Remaining-Per-Day": "0"},
                    {"productList": [], "totalProductsAmount": 0},
                ),
            ]
        ).install(monkeypatch)
        # shops() кэширует на 24 ч — ежедневный лимит проверяем некэшируемым
        # чтением products_page (кэш shops на проверку не влияет)
        api.products_page(1, "t", 101, 0, 10)  # бакет узнал: лимит исчерпан
        with pytest.raises(AppException) as e:
            api.products_page(1, "t", 101, 1, 10)
        assert e.value.status_code == 429
        assert e.value.error_code == "UZUM_API_DAILY"

    def test_own_reads_budget(self, enabled, monkeypatch, fake_redis, no_sleep):
        monkeypatch.setattr(settings, "UZUM_API_READS_PER_DAY", 2, raising=False)
        stub = UzumStub().install(monkeypatch)
        # shops() кэширует 24 ч — бюджет проверяем некэшируемым products_page
        api.products_page(1, "t", 101, 0, 10)
        api.products_page(1, "t", 101, 1, 10)
        with pytest.raises(AppException) as e:
            api.products_page(1, "t", 101, 2, 10)
        assert e.value.error_code == "UZUM_API_BUDGET"
        assert len(stub.requests) == 2  # 3-го вызова не было

    def test_own_writes_budget(self, enabled, monkeypatch, fake_redis, no_sleep):
        monkeypatch.setattr(settings, "UZUM_API_WRITES_PER_DAY", 1, raising=False)
        stub = UzumStub().install(monkeypatch)
        api.set_stocks(1, "t", {"skuAmountList": [{"barcode": "1", "amount": 1}]})
        with pytest.raises(AppException) as e:
            api.set_stocks(1, "t", {"skuAmountList": [{"barcode": "2", "amount": 1}]})
        assert e.value.error_code == "UZUM_API_BUDGET"
        assert len(stub.requests) == 1

    def test_429_pauses_and_retries_in_wait_mode(self, enabled, monkeypatch, fake_redis, no_sleep):
        stub = UzumStub(
            responses=[
                (429, {**RATE_HEADERS_OK, "Retry-After": "1"}, {}),
                (200, RATE_HEADERS_OK, []),
            ]
        ).install(monkeypatch)
        result = api.shops(1, "t")
        assert isinstance(result, list)
        assert len(stub.requests) == 2  # повтор после паузы
        assert len(no_sleep) >= 1  # пауза была (по replenish-rate)

    def test_429_raises_when_no_wait(self, enabled, monkeypatch, fake_redis, no_sleep):
        UzumStub(responses=[(429, {"Retry-After": "77"}, {})]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api._request(1, "t", "GET", "/v1/shops", wait=False)
        assert e.value.status_code == 429
        assert e.value.error_code == "UZUM_API_RATE_LIMITED"
        assert e.value.headers["Retry-After"] == "77"

    def test_circuit_breaker_after_5xx(self, enabled, monkeypatch, fake_redis, no_sleep):
        stub = UzumStub(responses=[(503, {}, b"boom")]).install(monkeypatch)
        with pytest.raises(AppException):
            api.shops(1, "t")
        requests_before = len(stub.requests)
        with pytest.raises(AppException) as e:
            api.shops(1, "t")
        assert e.value.error_code == "UZUM_API_CB"
        assert len(stub.requests) == requests_before  # ноль новых запросов

    def test_circuit_breaker_is_per_user(self, enabled, monkeypatch, fake_redis, no_sleep):
        UzumStub(responses=[(503, {}, b"boom"), (200, {}, [])]).install(monkeypatch)
        with pytest.raises(AppException):
            api.shops(1, "t")
        assert isinstance(api.shops(2, "t"), list)  # user 2 не задет


# ---------------------------------------------------------------------------
# 401/403-семантика (спека §1)
# ---------------------------------------------------------------------------


class TestAuthErrors:
    def test_401_is_invalid_token(self, enabled, monkeypatch, fake_redis, no_sleep):
        UzumStub(responses=[(401, {}, b"")]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.shops(1, "t")
        assert e.value.error_code == "UZUM_TOKEN_INVALID"
        assert e.value.status_code == 400

    def test_403_read_is_forbidden(self, enabled, monkeypatch, fake_redis, no_sleep):
        UzumStub(responses=[(403, {}, b"")]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.shops(1, "t")
        assert e.value.error_code == "UZUM_TOKEN_FORBIDDEN"

    def test_403_write_is_edit_denied(self, enabled, monkeypatch, fake_redis, no_sleep):
        UzumStub(responses=[(403, {}, b"")]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.set_stocks(1, "t", {"skuAmountList": [{"barcode": "1", "amount": 1}]})
        assert e.value.error_code == "UZUM_EDIT_DENIED"
        assert e.value.status_code == 403
        assert "Ключи API" in e.value.message  # подсказка из ТЗ 14.2

    def test_validate_shops_401_hint(self, enabled, monkeypatch, fake_redis, no_sleep):
        UzumStub(responses=[(401, {}, b"")]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.validate_and_fetch_shops(1, "t")
        assert e.value.error_code == "UZUM_TOKEN_INVALID"
        assert "Authorization" in e.value.message  # «отсутствует/пуст — проверьте ключ»

    def test_validate_shops_403_hint(self, enabled, monkeypatch, fake_redis, no_sleep):
        UzumStub(responses=[(403, {}, b"")]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.validate_and_fetch_shops(1, "t")
        assert e.value.error_code == "UZUM_TOKEN_FORBIDDEN"
        assert "не имеет доступа к магазинам" in e.value.message


# ---------------------------------------------------------------------------
# Гигиена ключа и X-Request-Id
# ---------------------------------------------------------------------------


class TestTokenHygiene:
    def test_token_in_authorization_header_without_bearer(
        self, enabled, monkeypatch, fake_redis, no_sleep, telemetry
    ):
        token = "UZUM-SECRET-KEY-1234"
        stub = UzumStub().install(monkeypatch)
        api.shops(1, token)
        req = stub.requests[0]
        assert req.headers["Authorization"] == token  # без Bearer (спека §1)
        assert token not in str(req.url)
        assert "X-Request-Id" in req.headers and req.headers["X-Request-Id"]

    def test_token_never_in_logs(self, enabled, monkeypatch, fake_redis, no_sleep, caplog):
        token = "UZUM-SECRET-KEY-9876"
        UzumStub().install(monkeypatch)
        with caplog.at_level(logging.DEBUG, logger="services.uzum_api_client"):
            api.shops(1, token)
        assert token not in caplog.text

    def test_error_messages_do_not_leak_token(self, enabled, monkeypatch, fake_redis, no_sleep):
        token = "SECRET-UZUM-42"
        UzumStub(responses=[(500, {}, b"err")]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.shops(1, token)
        assert token not in e.value.message
        assert token not in str(e.value.details)

    def test_telemetry_recorded_without_token(
        self, enabled, monkeypatch, fake_redis, no_sleep, telemetry
    ):
        UzumStub(responses=[(200, RATE_HEADERS_OK, [])]).install(monkeypatch)
        api.shops(1, "SECRET-TOKEN")
        assert len(telemetry) == 1
        assert telemetry[0]["endpoint"] == "GET /v1/shops"
        assert telemetry[0]["status"] == 200
        assert telemetry[0]["bucket"]["replenish_rate"] == 5
        assert "SECRET-TOKEN" not in str(telemetry)


# ---------------------------------------------------------------------------
# Диагностика (14.2)
# ---------------------------------------------------------------------------


class TestDiagnostics:
    def test_report_ok(self, enabled, monkeypatch, fake_redis, no_sleep, telemetry):
        UzumStub(
            responses=[
                (200, RATE_HEADERS_OK, [{"id": 101, "name": "Магазин"}]),  # shops
                (200, RATE_HEADERS_OK, {"payload": {"skuAmountList": []}}),  # stocks
                (200, RATE_HEADERS_OK, {"productList": [], "totalProductsAmount": 0}),
            ]
        ).install(monkeypatch)
        report = api.diagnostics(1, "t")
        assert report["ok"] is True
        assert report["shops"] == [{"id": 101, "name": "Магазин"}]
        assert report["stocks_ok"] is True
        assert report["products_ok"] is True
        assert len(report["request_ids"]) == 3  # X-Request-Id каждого вызова
        assert report["latency_ms"]["total"] >= 0

    def test_report_hints_on_403(self, enabled, monkeypatch, fake_redis, no_sleep):
        UzumStub(responses=[(403, {}, b"")]).install(monkeypatch)
        report = api.diagnostics(1, "t")
        assert report["ok"] is False
        assert any("не имеет доступа к магазинам" in h for h in report["hints"])

    def test_zero_writes_in_diagnostics(self, enabled, monkeypatch, fake_redis, no_sleep):
        """Диагностика — только чтения: ни одного POST (ТЗ 14.2)."""
        stub = UzumStub(
            responses=[
                (200, {}, [{"id": 101, "name": "М"}]),
                (200, {}, {"payload": {"skuAmountList": []}}),
                (200, {}, {"productList": [], "totalProductsAmount": 0}),
            ]
        ).install(monkeypatch)
        api.diagnostics(1, "t")
        assert all(r.method == "GET" for r in stub.requests)
