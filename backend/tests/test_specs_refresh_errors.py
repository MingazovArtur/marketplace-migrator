"""R55: humanize_specs_error — перевод исключений API площадки в внятные
сообщения (инцидент 07.12: неверный Client ID Ozon → в модалке был виден
сырой текст httpx «Client error '401 Unauthorized' for url …» без причины).

Стиль проекта: чистые юнит-тесты без сети — исключения httpx собираются
вручную (Request/Response), как в test_ssrf.py.
"""

import httpx

from core.platforms import PLATFORM_CONFIG
from tasks.catalog_tasks._errors import humanize_specs_error


def _http_error(code: int, url: str = "https://api-seller.ozon.ru/v1/description-category/tree"):
    req = httpx.Request("POST", url)
    return httpx.HTTPStatusError(
        f"Client error '{code}' for url '{url}'",
        request=req,
        response=httpx.Response(code, request=req),
    )


# ---------------------------------------------------------------------------
# 401/403 — главная ветка инцидента (неверный Client ID / API-ключ)
# ---------------------------------------------------------------------------


def test_401_tells_where_to_fix_the_key():
    msg = humanize_specs_error("ozon", _http_error(401))
    assert "Ozon отклонил ключ доступа (401)" in msg
    # что делать: где взять правильный ключ
    assert "Client ID" in msg and "API-ключ" in msg
    assert "кабинете Ozon" in msg
    # сырой URL и английский текст не показываются пользователю
    assert "api-seller" not in msg
    assert "Client error" not in msg
    assert "developer.mozilla.org" not in msg


def test_403_same_guidance_as_401():
    msg = humanize_specs_error("ozon", _http_error(403))
    assert "Ozon отклонил ключ доступа (403)" in msg
    assert "Client ID" in msg


def test_401_platform_labels_and_hints():
    """Подсказка «где ключ» — по площадке, лейбл — из PLATFORM_CONFIG."""
    ym = humanize_specs_error("yandex", _http_error(401, "https://api.partner.market.yandex.ru/"))
    assert "Яндекс Маркет отклонил ключ доступа (401)" in ym
    assert "OAuth-токен" in ym

    wb = humanize_specs_error("wildberries", _http_error(401, "https://common-api.wildberries.ru/"))
    assert "Wildberries отклонил ключ доступа (401)" in wb
    assert "API-токен" in wb


def test_label_matches_platform_config():
    """Лейбл не хардкодится — берётся из реестра площадок."""
    for platform in ("ozon", "yandex", "wildberries"):
        msg = humanize_specs_error(platform, _http_error(401))
        expected = PLATFORM_CONFIG[platform]["name"]
        assert msg.startswith(f"{expected} отклонил")


# ---------------------------------------------------------------------------
# Прочие статусы и сеть
# ---------------------------------------------------------------------------


def test_429_rate_limit_hint():
    msg = humanize_specs_error("ozon", _http_error(429))
    assert "ограничил частоту запросов (429)" in msg
    assert "подождите" in msg


def test_5xx_unavailable_hint():
    msg = humanize_specs_error("ozon", _http_error(503))
    assert "временно недоступен (503)" in msg


def test_404_api_changed_hint():
    msg = humanize_specs_error("ozon", _http_error(404))
    assert "(404)" in msg and "метод API изменился" in msg


def test_network_error_hint():
    msg = humanize_specs_error("yandex", httpx.ConnectError("connection refused"))
    assert "Не удалось соединиться с API Яндекс Маркет" in msg
    assert "подключение к интернету" in msg


def test_timeout_is_network_error():
    msg = humanize_specs_error("ozon", httpx.ReadTimeout("timed out"))
    assert "Не удалось соединиться с API Ozon" in msg


# ---------------------------------------------------------------------------
# ValueError (валидация ключа) и неизвестные исключения
# ---------------------------------------------------------------------------


def test_value_error_passed_through():
    """Тексты валидации уже человеческие (формат ключа Ozon и т.п.) — как есть."""
    original = "Формат ключа Ozon: 'CLIENT_ID:API_KEY', например '1234567:...'"
    assert humanize_specs_error("ozon", ValueError(original)) == original


def test_unknown_exception_generic_message():
    """Неизвестное исключение — тип исключения без стека и сырых данных."""
    msg = humanize_specs_error("ozon", RuntimeError("boom"))
    assert msg == "Внутренняя ошибка загрузки спеков Ozon: RuntimeError"


def test_unknown_platform_falls_back_to_code():
    """Площадки нет в реестре — не падаем: лейбл = код площадки.
    (magnit — известная площадка с лейблом «Магнит Маркет», fallback
    проверяем на незарегистрированном коде.)"""
    msg = humanize_specs_error("sbermegamarket", _http_error(401))
    assert "sbermegamarket отклонил ключ доступа (401)" in msg
