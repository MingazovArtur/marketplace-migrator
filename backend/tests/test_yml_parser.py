"""Тесты YML-парсера (parsers/yml_parser.py) — ранее без покрытия.

Проверяются: разбор валидного фида (shop/categories/offers/params/фото),
лимит max_offers, пропуск unavailable-офферов, зачистка HTML в описании,
гварды XXE (<!ENTITY> в ЛЮБОМ месте файла, а не только в первых байтах),
гварды структуры (нет <shop>/<offers>), лимит 25 МБ, таймаут/транспортные
ошибки → ValueError с понятным текстом (контракт роутера импорта).

fetch_and_parse тестируется через стаб core.ssrf.safe_get — сеть в тестах
запрещена; сам SSRF-гвард safe_get покрыт отдельным tests/test_ssrf.py.
"""

import httpx
import pytest

from parsers.yml_parser import YmlParser, parse_yml_url

YML_FEED = """<?xml version="1.0" encoding="utf-8"?>
<yml_catalog date="2026-01-01 00:00">
  <shop>
    <name>Тестовый магазин</name>
    <categories>
      <category id="1">Одежда</category>
      <category id="2">Обувь</category>
    </categories>
    <offers>
      <offer id="A1" available="true">
        <name>Футболка хлопковая</name>
        <price>1490</price>
        <currencyId>RUR</currencyId>
        <categoryId>1</categoryId>
        <vendor>BrandX</vendor>
        <vendorCode>VC-001</vendorCode>
        <description>&lt;b&gt;Мягкая&lt;/b&gt; футболка из 100% хлопка</description>
        <picture>https://img.example/1.jpg</picture>
        <picture>https://img.example/2.jpg</picture>
        <param name="Цвет">Чёрный</param>
        <param name="Размер">M</param>
      </offer>
      <offer id="A2" available="false">
        <name>Недоступный товар</name>
        <price>100</price>
      </offer>
      <offer id="A3">
        <name>Кроссовки</name>
        <price>2999.50</price>
        <categoryId>2</categoryId>
      </offer>
    </offers>
  </shop>
</yml_catalog>
""".encode()


# ---------------------------------------------------------------------------
# _parse_xml: структура и маппинг полей
# ---------------------------------------------------------------------------


def test_parse_valid_feed_maps_fields():
    result = YmlParser()._parse_xml(YML_FEED, "https://feed.example/yml")

    assert result["shop_name"] == "Тестовый магазин"
    assert result["categories"] == {"1": "Одежда", "2": "Обувь"}
    assert result["total_offers"] == 3
    assert result["parsed_offers"] == 2  # unavailable пропущен
    assert result["source_url"] == "https://feed.example/yml"

    first = result["offers"][0]
    assert first["external_id"] == "A1"
    assert first["offer_id"] == "VC-001"  # vendorCode приоритетнее id
    assert first["name"] == "Футболка хлопковая"
    assert first["price"] == 1490.0
    assert first["currency"] == "RUR"
    assert first["category"] == "Одежда"  # разрешена через categoryId
    assert first["vendor"] == "BrandX"
    assert first["photos"] == ["https://img.example/1.jpg", "https://img.example/2.jpg"]
    assert first["params"] == {"Цвет": "Чёрный", "Размер": "M"}
    assert first["source"] == "yandex_yml"

    # HTML-теги из description вычищаются (тег заменяется пробелом)
    assert "<" not in first["description"]
    assert first["description"].replace("  ", " ") == "Мягкая футболка из 100% хлопка"

    # оффер без vendorCode получает синтетический код
    assert result["offers"][1]["offer_id"] == "YML-A3"
    assert result["offers"][1]["price"] == 2999.50


def test_max_offers_limit():
    """Лимит режет выборку: total честный, parsed — не больше max_offers."""
    result = YmlParser(max_offers=1)._parse_xml(YML_FEED, "https://x")
    assert result["total_offers"] == 3
    assert result["parsed_offers"] == 1


def test_entity_injection_rejected_anywhere():
    """XXE-гвард: <!ENTITY> ловится в ЛЮБОМ месте файла (R29 — раньше
    сканировались только первые 4096 байт, DTD после больших категорий
    обходила проверку)."""
    prefix = b"<categories>" + b"<category id='1'>x</category>" * 400
    payload = (
        b'<?xml version="1.0"?><!DOCTYPE shop [<!ENTITY xxe "file:///etc/passwd">]>'
        + prefix
        + b"<shop><offers><offer id='1'><name>&xxe;</name></offer></offers></shop>"
    )
    with pytest.raises(ValueError, match="ENTITY"):
        YmlParser()._parse_xml(payload, "https://x")


def test_missing_shop_rejected():
    with pytest.raises(ValueError, match="shop"):
        YmlParser()._parse_xml(b"<yml_catalog><offers/></yml_catalog>", "https://x")


def test_missing_offers_rejected():
    with pytest.raises(ValueError, match="offers"):
        YmlParser()._parse_xml(
            b"<yml_catalog><shop><name>x</name></shop></yml_catalog>", "https://x"
        )


def test_invalid_xml_rejected():
    with pytest.raises(ValueError, match="Невалидный XML"):
        YmlParser()._parse_xml("это не xml".encode(), "https://x")


def test_description_truncated_to_500():
    long_word = "слово " * 200
    offer = (
        "<yml_catalog><shop><offers><offer id='1'><name>N</name><price>1</price>"
        f"<description>{long_word}</description></offer></offers></shop></yml_catalog>"
    ).encode()
    result = YmlParser()._parse_xml(offer, "https://x")
    assert len(result["offers"][0]["description"]) <= 500


# ---------------------------------------------------------------------------
# fetch_and_parse: сеть заменена стабом safe_get
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, content: bytes, content_type: str = "application/xml"):
        self.headers = {"Content-Type": content_type}
        self._content = content

    def raise_for_status(self):
        return None

    def iter_bytes(self, chunk_size: int = 0):
        for i in range(0, len(self._content), max(chunk_size, 1) or 1):
            yield self._content[i : i + max(chunk_size, 1)]

    def close(self):
        pass


def test_fetch_and_parse_via_safe_get(monkeypatch):
    import parsers.yml_parser as mod

    seen = {}

    def fake_safe_get(url, **kwargs):
        seen["url"] = url
        seen["ua"] = kwargs.get("headers", {}).get("User-Agent", "")
        return _FakeResponse(YML_FEED)

    monkeypatch.setattr(mod, "safe_get", fake_safe_get)

    result = YmlParser().fetch_and_parse("https://feed.example/yml")
    assert seen["url"] == "https://feed.example/yml"
    assert "Marketplace Migrator" in seen["ua"]
    assert result["shop_name"] == "Тестовый магазин"


def test_fetch_size_limit_25mb(monkeypatch):
    import parsers.yml_parser as mod

    # 26 МБ «файл»: первый же чанк больше лимита — без выкачивания целиком
    monkeypatch.setattr(mod, "safe_get", lambda url, **kw: _FakeResponse(b"x" * (26 * 1024 * 1024)))

    with pytest.raises(ValueError, match="25 МБ"):
        YmlParser().fetch_and_parse("https://feed.example/big")


def test_fetch_timeout_wrapped(monkeypatch):
    import parsers.yml_parser as mod

    def boom(url, **kwargs):
        raise httpx.TimeoutException("slow")

    monkeypatch.setattr(mod, "safe_get", boom)
    with pytest.raises(ValueError, match="Таймаут"):
        YmlParser().fetch_and_parse("https://slow.example/feed")


def test_fetch_transport_error_wrapped(monkeypatch):
    import parsers.yml_parser as mod

    def boom(url, **kwargs):
        raise httpx.TransportError("no route")

    monkeypatch.setattr(mod, "safe_get", boom)
    with pytest.raises(ValueError, match="Не удалось подключиться"):
        YmlParser().fetch_and_parse("https://unreachable.example/feed")


def test_parse_yml_url_returns_offers_list(monkeypatch):
    import parsers.yml_parser as mod

    monkeypatch.setattr(mod, "safe_get", lambda url, **kw: _FakeResponse(YML_FEED))
    offers = parse_yml_url("https://feed.example/yml", max_offers=10)
    assert isinstance(offers, list)
    assert len(offers) == 2
    assert offers[0]["source"] == "yandex_yml"
