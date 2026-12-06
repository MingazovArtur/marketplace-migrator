"""Тесты services/cache_service.py — ранее без прямого покрытия.

Проверяются: roundtrip get/set через JSON (кириллица не ломается), TTL
передаётся в redis, деградация без Redis (None/False вместо исключений —
кэш справочный, источник истины БД), delete_pattern через scan_iter+pipeline
(не KEYS — прод-безопасно), ошибки Redis не ронят вызывающего.
"""

import json

import pytest

import services.cache_service as cache_service


class _FakePipeline:
    def __init__(self, store):
        self._store = store
        self._deleted = []

    def delete(self, key):
        self._deleted.append(key)
        return self

    def execute(self):
        for k in self._deleted:
            self._store.pop(k, None)
        return len(self._deleted)


class _FakeRedis:
    """Минимальный redis-стаб: get/set(ex=)/scan_iter/pipeline."""

    def __init__(self):
        self.store = {}
        self.ttls = {}
        self.set_calls = []

    def set(self, key, value, ex=None):
        self.set_calls.append((key, value, ex))
        self.store[key] = value
        self.ttls[key] = ex
        return True

    def get(self, key):
        return self.store.get(key)

    def scan_iter(self, pattern):
        import fnmatch

        return iter([k for k in self.store if fnmatch.fnmatch(k, pattern)])

    def pipeline(self):
        return _FakePipeline(self.store)


@pytest.fixture
def fake_redis(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(cache_service, "redis_client", fake)
    return fake


# ---------------------------------------------------------------------------
# Roundtrip
# ---------------------------------------------------------------------------


def test_set_get_roundtrip(fake_redis):
    assert cache_service.set("specs:ozon:1", {"a": [1, 2], "b": "значение"}) is True
    assert cache_service.get("specs:ozon:1") == {"a": [1, 2], "b": "значение"}
    # кириллица сохраняется как есть (ensure_ascii=False)
    assert "значение" in fake_redis.store["specs:ozon:1"]


def test_set_passes_ttl(fake_redis):
    cache_service.set("k", 1, ttl=120)
    assert fake_redis.ttls["k"] == 120


def test_get_missing_key_returns_none(fake_redis):
    assert cache_service.get("no-such-key") is None


def test_get_invalid_json_returns_none(fake_redis, caplog):
    """Битый JSON в кэше — предупреждение и None (не исключение)."""
    fake_redis.store["broken"] = "{не-json"
    with caplog.at_level("WARNING", logger="services.cache_service"):
        assert cache_service.get("broken") is None
    assert "broken" in caplog.text


# ---------------------------------------------------------------------------
# delete_pattern
# ---------------------------------------------------------------------------


def test_delete_pattern_removes_matching_keys(fake_redis):
    for key in ("specs:ozon:1", "specs:ozon:2", "specs:wb:1", "categories:ozon:list"):
        cache_service.set(key, "v")
    assert cache_service.delete_pattern("specs:ozon:*") is True
    assert cache_service.get("specs:ozon:1") is None
    assert cache_service.get("specs:ozon:2") is None
    # соседние префиксы не тронуты
    assert cache_service.get("specs:wb:1") == "v"
    assert cache_service.get("categories:ozon:list") == "v"


def test_delete_pattern_empty_match_is_success(fake_redis):
    """Ноль совпадений — это успех (чистый кэш), не ошибка."""
    assert cache_service.delete_pattern("nothing:*") is True


# ---------------------------------------------------------------------------
# Деградация: Redis недоступен
# ---------------------------------------------------------------------------


def test_no_redis_degrades_gracefully(monkeypatch):
    """redis_client = None (не поднялся) — кэш прозрачно выключен."""
    monkeypatch.setattr(cache_service, "redis_client", None)
    assert cache_service.get("any") is None
    assert cache_service.set("any", 1) is False
    assert cache_service.delete_pattern("any:*") is False


def test_redis_errors_do_not_raise(monkeypatch):
    """Ошибки Redis на любой операции гасятся: кэш не роняет эндпоинты."""

    class _Broken:
        def get(self, key):
            raise ConnectionError("redis down")

        def set(self, *a, **kw):
            raise ConnectionError("redis down")

        def scan_iter(self, pattern):
            raise ConnectionError("redis down")

    monkeypatch.setattr(cache_service, "redis_client", _Broken())
    assert cache_service.get("k") is None
    assert cache_service.set("k", 1) is False
    assert cache_service.delete_pattern("k:*") is False


def test_set_serializes_json(fake_redis):
    """В redis уходит JSON-строка (контракт формата хранилища)."""
    cache_service.set("obj", {"x": 1})
    raw = fake_redis.store["obj"]
    assert isinstance(raw, str)
    assert json.loads(raw) == {"x": 1}
