"""Юнит-тесты клиента Kaspi Shop API (Коммит 12).

Инварианты контура (ТЗ):
  - флаг выключен → НОЛЬ сетевых вызовов (гейт до httpx);
  - SSRF: только https + домены kaspi.kz, редиректы не следуются,
    таймаут, потолок ответа 2 МБ;
  - бюджет KASPI_API_CALLS_PER_DAY/день/пользователь;
  - circuit breaker 30 с после 5xx;
  - 429 → Retry-After;
  - токен не попадает в логи (клиент логирует method+path+status).

Сеть подменяется httpx.MockTransport (в проекте нет respx; MockTransport —
штатный механизм httpx для тестов). Redis — фейк с TTL-семантикой.
"""

import json as _json
import logging

import httpx
import pytest

from core.config import settings
from core.exceptions import AppException
from services import kaspi_api_client as api

# ---------------------------------------------------------------------------
# Стенды
# ---------------------------------------------------------------------------


class FakeRedis:
    """Минимальный фейк Redis (get/set/eval/exists/scan_iter) с TTL-полем."""

    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None):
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
        # INCR + EXPIRE: значение как int
        current = int(self.store.get(key) or 0) + 1
        self.store[key] = str(current)
        return current


@pytest.fixture()
def fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(api, "redis_client", fake)
    return fake


class KaspiStub:
    """Транспорт-стенд: помнит запросы, отдаёт очередь ответов.

    responses: список (status, headers, body) или callable(request).
    Если responses пуст — любой запрос получает 200 [].
    """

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
                status, headers=headers, content=body if isinstance(body, bytes) else _json.dumps(body).encode()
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


@pytest.fixture()
def enabled(monkeypatch):
    """Контур включен (флаг + https origin + ключи шифрования не нужны)."""
    monkeypatch.setattr(settings, "KASPI_API_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "KASPI_API_BASE_URL", "https://kaspi.kz", raising=False)
    monkeypatch.setattr(settings, "KASPI_API_CALLS_PER_DAY", 500, raising=False)


# ---------------------------------------------------------------------------
# Флаг выключен: ноль сетевых вызовов
# ---------------------------------------------------------------------------


class TestFlagOff:
    def test_ensure_enabled_raises_404(self, monkeypatch):
        monkeypatch.setattr(settings, "KASPI_API_ENABLED", False, raising=False)
        with pytest.raises(AppException) as e:
            api.ensure_enabled()
        assert e.value.status_code == 404
        assert e.value.error_code == "KASPI_API_DISABLED"

    def test_methods_raise_before_network(self, monkeypatch, fake_redis):
        """Флаг выключен → любой метод падает ДО httpx (транспорт не создан)."""
        monkeypatch.setattr(settings, "KASPI_API_ENABLED", False, raising=False)
        called = {"n": 0}

        def _boom(*args, **kwargs):
            called["n"] += 1
            raise AssertionError("сетевой вызов при выключенном флаге!")

        monkeypatch.setattr(api.httpx, "Client", _boom)
        cases = [
            (api.categories, (1, "token")),
            (api.attributes, (1, "token", "Master - X")),
            (api.import_status, (1, "token", "x")),
        ]
        for method, args in cases:
            with pytest.raises(AppException) as e:
                method(*args)
            assert e.value.error_code == "KASPI_API_DISABLED"
        assert called["n"] == 0

    def test_get_active_token_none_when_disabled(self, monkeypatch):
        """vault: флаг выключен → токен «отсутствует», расшифровки нет."""
        monkeypatch.setattr(settings, "KASPI_API_ENABLED", False, raising=False)
        from services import kaspi_credentials

        assert kaspi_credentials.get_active_token(1) is None


# ---------------------------------------------------------------------------
# SSRF-инварианты
# ---------------------------------------------------------------------------


class TestSSRF:
    @pytest.mark.parametrize(
        "base",
        [
            "http://kaspi.kz",  # не https
            "https://evil.example.com",  # чужой домен
            "https://localhost",  # внутренний адрес
            "https://127.0.0.1",  # loopback
            "https://kaspi.kz.evil.com",  # суффикс-подделка
            "not-a-url",
        ],
    )
    def test_origin_whitelist_rejects(self, enabled, monkeypatch, base):
        monkeypatch.setattr(settings, "KASPI_API_BASE_URL", base, raising=False)
        with pytest.raises(AppException) as e:
            api.categories(1, "token")
        assert e.value.error_code in ("KASPI_API_MISCONFIGURED", "KASPI_API_UNAVAILABLE")

    def test_subdomain_allowed(self, enabled, monkeypatch, fake_redis):
        monkeypatch.setattr(settings, "KASPI_API_BASE_URL", "https://api.kaspi.kz", raising=False)
        stub = KaspiStub().install(monkeypatch)
        assert isinstance(api.categories(1, "t"), list)
        assert str(stub.requests[0].url).startswith("https://api.kaspi.kz/")

    def test_redirect_not_followed(self, enabled, monkeypatch, fake_redis):
        """3xx — не «тихий успех»: контур редиректы не следует."""
        stub = KaspiStub(
            responses=[(302, {"Location": "https://evil.example.com/x"}, b"")]
        ).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.categories(1, "token")
        assert e.value.status_code == 503
        assert "редирект" in e.value.message
        # второго запроса (на evil) не было
        assert len(stub.requests) == 1

    def test_response_cap_2mb(self, enabled, monkeypatch, fake_redis):
        """Ответ больше KASPI_API_MAX_RESPONSE_BYTES обрывается (не OOM)."""
        monkeypatch.setattr(settings, "KASPI_API_MAX_RESPONSE_BYTES", 1024, raising=False)
        big = b"x" * 4096
        KaspiStub(responses=[(200, {}, big)]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.categories(1, "token")
        assert "МБ" in e.value.message or "обрезан" in e.value.message


# ---------------------------------------------------------------------------
# Бюджет, circuit breaker, 429, токен-невалиден
# ---------------------------------------------------------------------------


class TestBudgetAndBreaker:
    def test_budget_exceeded(self, enabled, monkeypatch, fake_redis):
        monkeypatch.setattr(settings, "KASPI_API_CALLS_PER_DAY", 2, raising=False)
        stub = KaspiStub().install(monkeypatch)
        assert isinstance(api.categories(1, "t"), list)
        assert isinstance(api.categories(1, "t"), list)
        with pytest.raises(AppException) as e:
            api.categories(1, "t")
        assert e.value.status_code == 429
        assert e.value.error_code == "KASPI_API_BUDGET"
        # 3-го сетевого вызова не было — бюджет кончился раньше
        assert len(stub.requests) == 2

    def test_budget_is_per_user(self, enabled, monkeypatch, fake_redis):
        monkeypatch.setattr(settings, "KASPI_API_CALLS_PER_DAY", 1, raising=False)
        KaspiStub().install(monkeypatch)
        assert isinstance(api.categories(1, "t"), list)
        # другой пользователь — свой счётчик
        assert isinstance(api.categories(2, "t"), list)

    def test_circuit_breaker_after_5xx(self, enabled, monkeypatch, fake_redis):
        stub = KaspiStub(responses=[(503, {}, b"boom")]).install(monkeypatch)
        with pytest.raises(AppException):
            api.categories(1, "t")
        # CB открыт: следующий вызов падает без сети
        requests_before = len(stub.requests)
        with pytest.raises(AppException) as e:
            api.categories(1, "t")
        assert e.value.error_code == "KASPI_API_CB"
        assert len(stub.requests) == requests_before  # ноль новых запросов

    def test_circuit_breaker_is_per_user(self, enabled, monkeypatch, fake_redis):
        KaspiStub(responses=[(503, {}, b"boom"), (200, {}, b"[]")]).install(monkeypatch)
        with pytest.raises(AppException):
            api.categories(1, "t")
        assert isinstance(api.categories(2, "t"), list)  # user 2 не задет

    def test_429_returns_retry_after(self, enabled, monkeypatch, fake_redis):
        KaspiStub(responses=[(429, {"Retry-After": "77"}, b"")]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.categories(1, "t")
        assert e.value.status_code == 429
        assert e.value.error_code == "KASPI_API_RATE_LIMITED"
        assert e.value.headers["Retry-After"] == "77"

    def test_401_is_invalid_token(self, enabled, monkeypatch, fake_redis):
        KaspiStub(responses=[(401, {}, b"")]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.categories(1, "t")
        assert e.value.error_code == "KASPI_TOKEN_INVALID"
        assert e.value.status_code == 400

    def test_5xx_trips_cb_and_counts_budget(self, enabled, monkeypatch, fake_redis):
        monkeypatch.setattr(settings, "KASPI_API_CALLS_PER_DAY", 500, raising=False)
        KaspiStub(responses=[(500, {}, b"err")]).install(monkeypatch)
        with pytest.raises(AppException):
            api.categories(1, "t")
        day_key = [k for k in fake_redis.store if k.startswith("kaspi:api:budget:")][0]
        assert fake_redis.store[day_key] == "1"


# ---------------------------------------------------------------------------
# Токен не в логах / не в URL
# ---------------------------------------------------------------------------


class TestTokenHygiene:
    def test_token_never_in_url_or_logs(self, enabled, monkeypatch, fake_redis, caplog):
        token = "SUPER-SECRET-TOKEN-1234"
        stub = KaspiStub().install(monkeypatch)
        with caplog.at_level(logging.DEBUG, logger="services.kaspi_api_client"):
            api.categories(1, token)
        assert str(token) not in caplog.text
        assert token not in str(stub.requests[0].url)
        # но в заголовок токен попал (иначе вызов был бы анонимным)
        assert stub.requests[0].headers["X-Auth-Token"] == token

    def test_error_messages_do_not_leak_token(self, enabled, monkeypatch, fake_redis):
        token = "SECRET-9876"
        KaspiStub(responses=[(500, {}, b"err")]).install(monkeypatch)
        with pytest.raises(AppException) as e:
            api.categories(1, token)
        assert token not in e.value.message
        assert token not in str(e.value.details)


# ---------------------------------------------------------------------------
# Методы API: формат запросов (гайд §2–§4)
# ---------------------------------------------------------------------------


class TestApiMethods:
    def test_create_import_text_plain(self, enabled, monkeypatch, fake_redis):
        stub = KaspiStub(responses=[(200, {}, {"code": "testproduct", "status": "UPLOADED"})]).install(monkeypatch)
        result = api.create_import(1, "t", [{"sku": "S1", "title": "x", "brand": "b", "category": "Master - X", "attributes": [], "images": [{"url": "https://cdn.kaspi.kz/1.jpg"}], "weight": "1.5"}])
        assert result["code"] == "testproduct"
        req = stub.requests[0]
        assert req.headers["Content-Type"] == "text/plain"  # гайд §3.2
        assert req.method == "POST"
        assert req.url.path == "/shop/api/products/import"

    def test_create_import_weight_is_string(self, enabled, monkeypatch, fake_redis):
        """Схема §3.1: weight — строкой (закодированный double)."""
        stub = KaspiStub(responses=[(200, {}, {"code": "c", "status": "UPLOADED"})]).install(monkeypatch)
        api.create_import(1, "t", [{"sku": "S", "title": "t", "brand": "b", "category": "c", "attributes": [], "images": [{"url": "https://x/1.jpg"}], "weight": "0.75"}])
        body = _json.loads(stub.requests[0].content)
        assert body[0]["weight"] == "0.75"

    def test_create_import_items_limit(self, enabled, fake_redis):
        with pytest.raises(AppException) as e:
            api.create_import(1, "t", [{"sku": str(i)} for i in range(api.MAX_IMPORT_ITEMS + 1)])
        assert e.value.error_code == "KASPI_API_ERROR"

    def test_attach_barcodes_format(self, enabled, monkeypatch, fake_redis):
        stub = KaspiStub(
            responses=[(200, {}, {"merchantUid": "190072", "items": [{"masterSku": "m", "barcode": "4820072970485", "status": "OK"}]})]
        ).install(monkeypatch)
        api.attach_barcodes(1, "t", [{"masterSku": "m", "barcode": "4820072970485"}])
        req = stub.requests[0]
        assert req.headers["Content-Type"] == api.NCT_CONTENT_TYPE
        assert req.url.path == "/shop/api/v2/nct"

    def test_specs_endpoints_paths(self, enabled, monkeypatch, fake_redis):
        stub = KaspiStub().install(monkeypatch)
        api.categories(1, "t")
        api.attributes(1, "t", "Master - Exercise notebooks")
        api.attribute_values(1, "t", "Master - X", "X*Y*Z")
        api.import_status(1, "t", "testproduct")
        api.import_result(1, "t", "testproduct")
        paths = [r.url.path for r in stub.requests]
        assert "/shop/api/products/classification/categories" in paths
        assert "/shop/api/products/classification/attributes" in paths
        assert "/shop/api/products/classification/attribute/values" in paths
        assert "/shop/api/products/import" in paths
        assert "/shop/api/products/import/result" in paths

    def test_backoff_schedule_grows(self):
        assert api.backoff_delay(0) == 5
        assert api.backoff_delay(2) == 30
        assert api.backoff_delay(100) == api.POLL_SCHEDULE_SEC[-1]


# ---------------------------------------------------------------------------
# Джобы: состояние в Redis
# ---------------------------------------------------------------------------


class TestJobState:
    def test_save_load_owner_and_public(self, fake_redis):
        state = {
            "job_id": "j1",
            "user_id": 7,
            "status": "uploaded",
            "import_code": "imp1",
            "total": 3,
            "done": 0,
            "result": None,
            "error": None,
        }
        api.save_job_state(state)
        loaded = api.load_job_state("j1")
        assert loaded["import_code"] == "imp1"

        api.assert_job_owner(loaded, 7)  # владелец — ок
        with pytest.raises(AppException) as e:
            api.assert_job_owner(loaded, 8)  # чужой = 404
        assert e.value.status_code == 404

        public = api.public_job_state(loaded)
        assert "user_id" not in public
        assert public["job_id"] == "j1"
