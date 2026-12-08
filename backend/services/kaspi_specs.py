"""Кэш справочников Kaspi Shop API per-user, TTL 24 ч (Коммит 12).

Справочники (гайд §2) одинаковы для всех продавцов, но токен у каждого
свой и бюджет вызовов ограничен — поэтому кэш per-user в Redis:
  kaspi:specs:{user}:categories            — список категорий [{code,title}]
  kaspi:specs:{user}:attrs:{sha1(cat)}     — характеристики категории
  kaspi:specs:{user}:values:{sha1(cat|a)}  — значения enum-характеристики

Потребители:
  - routers/kaspi_api.py — спеки для конструктора (форма «Создать через
    API»: динамические mandatory/enum поля);
  - services/kaspi_write.py (Коммит 13) — guard'ы обязательных полей.

Инвалидация: смена/отзыв токена (kaspi_credentials._invalidate_spec_cache).
Redis недоступен → честная ошибка 503 (без кэша бюджет улетит за минуты,
а молчать об этом нельзя).
"""

import hashlib
import json
import logging

from core.exceptions import AppException
from core.redis_client import redis_client

logger = logging.getLogger(__name__)

SPECS_TTL_SEC = 24 * 3600
_KEY_PREFIX = "kaspi:specs:"


def _k(user_id: int, suffix: str) -> str:
    return f"{_KEY_PREFIX}{user_id}:{suffix}"


def invalidate(user_id: int) -> None:
    """Сбросить кэш пользователя (смена/отзыв токена)."""
    try:
        pattern = f"{_KEY_PREFIX}{user_id}:*"
        for key in redis_client.scan_iter(match=pattern, count=100):
            redis_client.delete(key)
    except Exception:  # pragma: no cover
        logger.warning("kaspi_specs: invalidate user=%s — Redis недоступен", user_id)


def _cached(key: str):
    try:
        raw = redis_client.get(key)
    except Exception as e:  # pragma: no cover
        raise AppException(
            message="Кэш справочников Kaspi недоступен — попробуйте позже",
            status_code=503,
            error_code="KASPI_SPECS_UNAVAILABLE",
        ) from e
    return json.loads(raw) if raw else None


def _store(key: str, value) -> None:
    try:
        redis_client.set(key, json.dumps(value, ensure_ascii=False), ex=SPECS_TTL_SEC)
    except Exception:  # pragma: no cover
        logger.warning("kaspi_specs: не удалось записать кэш %s", key)


def get_categories(user_id: int, token: str) -> list[dict]:
    """Справочник категорий (гайд §2.1) — кэш 24 ч."""
    from services import kaspi_api_client as api

    key = _k(user_id, "categories")
    cached = _cached(key)
    if cached is not None:
        return cached
    data = api.categories(user_id, token)
    if not isinstance(data, list):
        raise AppException(
            message="Kaspi вернул неожиданный формат справочника категорий",
            status_code=502,
            error_code="KASPI_API_ERROR",
        )
    _store(key, data)
    return data


def get_attributes(user_id: int, token: str, category: str) -> list[dict]:
    """Характеристики категории (гайд §2.2) — кэш 24 ч."""
    from services import kaspi_api_client as api

    digest = hashlib.sha1(category.encode("utf-8")).hexdigest()[:16]
    key = _k(user_id, f"attrs:{digest}")
    cached = _cached(key)
    if cached is not None:
        return cached
    data = api.attributes(user_id, token, category)
    if not isinstance(data, list):
        raise AppException(
            message="Kaspi вернул неожиданный формат характеристик",
            status_code=502,
            error_code="KASPI_API_ERROR",
        )
    _store(key, data)
    return data


def get_attribute_values(user_id: int, token: str, category: str, attribute: str) -> list[dict]:
    """Значения enum-характеристики (гайд §2.3) — кэш 24 ч."""
    from services import kaspi_api_client as api

    digest = hashlib.sha1(f"{category}|{attribute}".encode()).hexdigest()[:16]
    key = _k(user_id, f"values:{digest}")
    cached = _cached(key)
    if cached is not None:
        return cached
    data = api.attribute_values(user_id, token, category, attribute)
    if not isinstance(data, list):
        raise AppException(
            message="Kaspi вернул неожиданный формат значений характеристики",
            status_code=502,
            error_code="KASPI_API_ERROR",
        )
    _store(key, data)
    return data


def category_exists(user_id: int, token: str, category_code: str) -> bool:
    """Категория есть в справочнике (для guard'а Коммита 13).

    Справочник §2.1 отдаёт категории, принимаемые импортом (листевые,
    §3.1). Иерархии в ответе нет — честная проверка: код присутствует.
    """
    categories = get_categories(user_id, token)
    return any(str(c.get("code")) == category_code for c in categories)
