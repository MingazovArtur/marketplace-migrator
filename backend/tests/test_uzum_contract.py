"""Контракт-тесты Uzum Seller Open API (Коммит 14): исходящие тела
валидируются jsonschema против ЗАКОММИЧЕННОГО снапшота официальной спеки.

Гейт входа (ТЗ): docs/uzum-seller-openapi.json (снята 2026-12-22,
sha256 в docs/uzum-seller-api.md) + фикстуры tests/fixtures/uzum/*.json.
Проверяем:
  - тела set_prices → SendPriceData/NewPriceSku;
  - тела set_stocks → SkuStockUpdateApiRequestDto/RestSellerSkuFbsAmountDto;
  - фикстуры (примеры запросов/ответов) валидны по тем же схемам;
  - факты спеки: Authorization без Bearer, page/size обязательны у
    продуктов, v2 GET остатков deprecated, границы цен, barcode+amount
    required, amount int32;
  - клиент НИКОГДА не вызывает deprecated GET /v2/fbs/sku/stocks.
"""

import json
from pathlib import Path

import jsonschema
import pytest

from core.config import settings
from services import uzum_api_client as api
from services import uzum_write

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
SPEC_PATH = REPO_ROOT / "docs" / "uzum-seller-openapi.json"
FIXTURES = BACKEND_DIR / "tests" / "fixtures" / "uzum"

SPEC = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
SCHEMAS = SPEC["components"]["schemas"]


def resolve_schema(name: str, _seen: frozenset = frozenset()) -> dict:
    """Схема с развёрнутыми $ref '#/components/schemas/X' (standalone-валидация).

    Спека использует ссылки относительно ДОКУМЕНТА; при валидации подсхемы
    самой по себе jsonschema не может их разрешить — разворачиваем сами
    (наши целевые схемы ацикличны).
    """
    import copy

    def _walk(node, seen):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
                target = ref.rsplit("/", 1)[-1]
                if target in seen:
                    return node  # цикл — не наши случаи
                return _walk(copy.deepcopy(SCHEMAS[target]), seen | {target})
            return {k: _walk(v, seen) for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(x, seen) for x in node]
        return node

    return _walk(copy.deepcopy(SCHEMAS[name]), set(_seen) | {name})


def validate(instance, schema_name: str):
    """Валидация против схемы из снапшота (Draft 2020-12, как OpenAPI 3.0)."""
    jsonschema.Draft202012Validator(resolve_schema(schema_name)).validate(instance)


# ---------------------------------------------------------------------------
# Тела исходящих запросов строго по схемам снапшота
# ---------------------------------------------------------------------------


class TestOutgoingBodies:
    def test_price_fragment_valid_new_price_sku(self):
        fragment = uzum_write.price_fragment(
            {"sku_id": 90001, "new_value": "149000", "sku_title": "Футболка / M"},
            {"full_price": 179000},
        )
        validate(fragment, "NewPriceSku")

    def test_send_price_data_body_valid(self):
        body = {
            "productId": 5001,
            "skuList": [
                uzum_write.price_fragment(
                    {"sku_id": 90001, "new_value": "149000", "sku_title": "M"}, {}
                ),
                uzum_write.price_fragment(
                    {"sku_id": 90002, "new_value": "149000", "sku_title": "L"}, {}
                ),
            ],
        }
        validate(body, "SendPriceData")

    def test_stock_fragment_valid_rest_dto(self):
        fragment = uzum_write.stock_fragment(
            {"barcode": "4780123456789", "new_value": "10", "sku_id": 90001}
        )
        validate(fragment, "RestSellerSkuFbsAmountDto")

    def test_sku_stock_update_body_valid(self):
        body = {
            "skuAmountList": [
                uzum_write.stock_fragment({"barcode": "4780123456789", "new_value": "10"}),
                uzum_write.stock_fragment({"barcode": "4780123456796", "new_value": "7"}),
            ]
        }
        validate(body, "SkuStockUpdateApiRequestDto")

    def test_price_schema_bounds_from_spec(self):
        """Спека §6: fullPrice/sellPrice — integer 1..999999000 (в ТЗ и
        guard'ах контура те же границы — ничего не выдумано)."""
        for field in ("fullPrice", "sellPrice"):
            prop = SCHEMAS["NewPriceSku"]["properties"][field]
            assert prop["type"] == "integer"
            assert prop["minimum"] == 1
            assert prop["maximum"] == 999999000
        assert uzum_write.PRICE_MIN == 1
        assert uzum_write.PRICE_MAX == 999999000

    def test_stock_schema_requirements_from_spec(self):
        """Спека §7: amount+barcode required, amount int32, barcode уникален."""
        schema = SCHEMAS["RestSellerSkuFbsAmountDto"]
        assert set(schema["required"]) == {"amount", "barcode"}
        assert schema["properties"]["amount"]["format"] == "int32"
        assert "уникальным" in schema["properties"]["barcode"]["description"]
        assert uzum_write.INT32_MAX == 2147483647


# ---------------------------------------------------------------------------
# Фикстуры: примеры запросов/ответов валидны по схемам снапшота
# ---------------------------------------------------------------------------


class TestFixtures:
    def test_fixtures_exist(self):
        for name in (
            "shops_response.json",
            "products_response.json",
            "stocks_response.json",
            "send_price_data_request.json",
            "sku_stock_update_request.json",
            "rate_limit_headers.json",
            "error_response.json",
        ):
            assert (FIXTURES / name).exists(), name

    def test_fixture_price_request_valid(self):
        validate(
            json.loads((FIXTURES / "send_price_data_request.json").read_text()),
            "SendPriceData",
        )

    def test_fixture_stock_request_valid(self):
        validate(
            json.loads((FIXTURES / "sku_stock_update_request.json").read_text()),
            "SkuStockUpdateApiRequestDto",
        )

    def test_fixture_headers_are_spec_names(self):
        headers = json.loads((FIXTURES / "rate_limit_headers.json").read_text())
        assert set(headers.keys()) == set(api.RATE_HEADERS.values())


# ---------------------------------------------------------------------------
# Факты спеки, на которые опирается клиент
# ---------------------------------------------------------------------------


class TestSpecFacts:
    def test_auth_is_authorization_header_without_bearer(self):
        """Спека §1: apiKey в заголовке Authorization, без префикса Bearer."""
        scheme = SPEC["components"]["securitySchemes"]["TokenAuth"]
        assert scheme["type"] == "apiKey"
        assert scheme["in"] == "header"
        assert scheme["name"] == "Authorization"
        assert "без префикса Bearer" in scheme["description"]
        assert api.AUTH_HEADER == "Authorization"

    def test_base_url_from_spec_servers(self):
        servers = SPEC.get("servers") or []
        assert servers, "servers обязателен в снапшоте"
        assert servers[0]["url"].rstrip("/") == settings.UZUM_API_BASE_URL

    def test_products_pagination_required(self):
        """Спека §4: page/size у GET /v1/product/shop/{shopId} ОБЯЗАТЕЛЬНЫ."""
        params = SPEC["paths"]["/v1/product/shop/{shopId}"]["get"]["parameters"]
        required = {p["name"] for p in params if p.get("required")}
        assert {"page", "size"} <= required

    def test_v2_get_stocks_is_deprecated(self):
        """Спека §5: GET /v2/fbs/sku/stocks deprecated — клиент не зовёт его."""
        assert SPEC["paths"]["/v2/fbs/sku/stocks"]["get"]["deprecated"] is True

    def test_v3_stocks_params(self):
        params = SPEC["paths"]["/v3/fbs/sku/stocks"]["get"]["parameters"]
        names = {p["name"] for p in params}
        assert {"page", "size", "skuIdFrom"} <= names

    def test_rate_limit_headers_declared(self):
        headers = SPEC["components"]["headers"]
        for header in api.RATE_HEADERS.values():
            assert header in headers, header

    def test_401_semantics_documented(self):
        desc = SPEC["components"]["responses"]["Unauthorized"]["description"]
        assert "Authorization" in desc


# ---------------------------------------------------------------------------
# Клиент не вызывает deprecated v2 GET (инвариант ТЗ 14.6)
# ---------------------------------------------------------------------------


class TestDeprecatedNotCalled:
    @pytest.fixture()
    def env(self, monkeypatch):
        monkeypatch.setattr(settings, "UZUM_API_ENABLED", True, raising=False)
        monkeypatch.setattr(
            settings, "UZUM_API_BASE_URL", "https://api-seller.uzum.uz", raising=False
        )
        from tests.test_uzum_api_client import FakeRedis, UzumStub, _install_no_sleep

        fake = FakeRedis()
        monkeypatch.setattr(api, "redis_client", fake)
        _install_no_sleep(monkeypatch)
        return UzumStub().install(monkeypatch)

    def test_stocks_read_uses_v3_not_deprecated_v2(self, env):
        env.responses = [
            (
                200,
                {},
                {"payload": {"skuAmountList": [{"skuId": 1, "barcode": "123", "amount": 3}]}},
            ),
        ]
        stocks = api.stocks_all(1, "token", size=100)
        assert stocks[0]["sku_id"] == 1
        paths = [f"{r.method} {r.url.path}" for r in env.requests]
        assert "GET /v3/fbs/sku/stocks" in paths
        assert not any(p.startswith("GET /v2/fbs/sku/stocks") for p in paths)

    def test_products_page_sends_required_pagination(self, env):
        env.responses = [
            (200, {}, {"productList": [{"productId": 5, "skuList": []}], "totalProductsAmount": 1}),
            (200, {}, {"productList": [], "totalProductsAmount": 1}),
        ]
        api.products_all(1, "token", 101)
        req = env.requests[0]
        assert "page=0" in str(req.url)
        assert "size=100" in str(req.url)

    def test_write_bodies_reach_spec_paths(self, env):
        env.responses = [(200, {}, {}), (200, {}, {})]
        api.set_prices(
            1,
            "t",
            101,
            {
                "productId": 5,
                "skuList": [{"skuId": 9, "fullPrice": 100, "sellPrice": 90, "skuTitle": "x"}],
            },
        )
        api.set_stocks(1, "t", {"skuAmountList": [{"barcode": "123", "amount": 1}]})
        paths = [f"{r.method} {r.url.path}" for r in env.requests]
        assert "POST /v1/product/101/sendPriceData" in paths
        assert "POST /v2/fbs/sku/stocks" in paths
