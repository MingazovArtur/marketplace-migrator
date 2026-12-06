"""E2E конструктора карточки товара (Коммит 16).

Обязательные сценарии ТЗ:
  - площадки (Kaspi disabled + reason, uzum под флагом), лимиты;
  - категории и форма из спеков площадки (+ uzum из дерева эталона);
  - анонимная сессия: 3 карточки, TTL, 5 сессий/сутки с IP (429 +
    Retry-After), 410 по истечении, no-store/без Set-Cookie;
  - карточки авторизованного: CRUD (201/200/204), санитайз лимитов
    (фото/атрибуты/размер), платформа без категории — 422, чужая
    карточка — 404, валидация по id (правила = правила экспорта);
  - claim: 401 без auth, идемпотентность (external_id
    constructor:{token}:{key}), атомарный CAS при параллельных claim,
    per-user лимит 10/мин;
  - выгрузка карточки СУЩЕСТВУЮЩИМ контуром /api/export/xlsx/{platform}
    (квота/formula-guard не дублируются — они внутри контура).

Redis подменяется фейком с TTL-семантикой (сессии и счётчики живут в
pubconstr:*), БД — общий SQLite-файл e2e-conftest.
"""

import json
import threading
import time

import pytest
import redis as redis_lib
from fastapi.testclient import TestClient

import main as main_module
import services.constructor as constr
from database.session import SessionLocal
from tests.e2e.conftest import login_headers, register_user, seed_specs

UZUM_ROOT = "Автотовары"


# ---------------------------------------------------------------------------
# Фейк Redis с TTL (как у превью-контура, префикс pubconstr:*)
# ---------------------------------------------------------------------------


class FakeRedis:
    """Минимальный redis-клиент: set(ex/keepttl)/get/ttl/register_script."""

    def __init__(self):
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float | None, str]] = {}

    def _entry(self, key):
        entry = self._store.get(key)
        if entry is None:
            return None
        exp, val = entry
        if exp is not None and exp <= time.time():
            self._store.pop(key, None)
            return None
        return entry

    def set(self, key, value, ex=None, keepttl=False):
        with self._lock:
            entry = self._entry(key)
            exp = entry[0] if keepttl and entry is not None else (time.time() + ex if ex else None)
            self._store[key] = (exp, value)

    def get(self, key):
        with self._lock:
            entry = self._entry(key)
            return entry[1] if entry is not None else None

    def ttl(self, key):
        with self._lock:
            entry = self._entry(key)
            if entry is None:
                return -2
            exp, _ = entry
            return int(exp - time.time()) if exp is not None else -1

    def register_script(self, src):
        if "cjson" in src:  # claim-CAS (compare-and-set по pubconstr:{token})

            def _cas(keys, args, _client=None):
                key, user_id = keys[0], int(args[0])
                with self._lock:
                    entry = self._entry(key)
                    if entry is None:
                        return [0, ""]
                    payload = json.loads(entry[1])
                    if payload.get("claimed"):
                        return [0, entry[1]]
                    payload["claimed"] = True
                    payload["claim_user_id"] = user_id
                    encoded = json.dumps(payload, ensure_ascii=False)
                    self._store[key] = (entry[0], encoded)  # KEEPTTL
                    return [1, encoded]

            return _cas

        def _incr(keys, args, _client=None):  # INCR + EXPIRE на первом инкременте
            key, ttl = keys[0], int(args[0])
            with self._lock:
                entry = self._entry(key)
                current = int(entry[1]) if entry is not None else 0
                exp = entry[0] if entry is not None and entry[0] is not None else (time.time() + ttl)
                self._store[key] = (exp, str(current + 1))
                return current + 1

        return _incr

    # --- helpers для тестов ---
    def seed(self, key, value, ttl):
        with self._lock:
            self._store[key] = (time.time() + ttl, str(value))

    def expire_now(self, key):
        with self._lock:
            if key in self._store:
                self._store[key] = (time.time() - 1, self._store[key][1])


class DeadRedis:
    """Redis «недоступен»: любая операция — ConnectionError (тест 503)."""

    def __getattr__(self, name):  # noqa: N805 — любой вызов падает
        def _raise(*_a, **_kw):
            raise redis_lib.ConnectionError("connection refused (fake)")

        return _raise


@pytest.fixture
def fake_redis(monkeypatch):
    """Подменяет клиент Redis в сервисе конструктора (сессии + счётчики)."""
    fake = FakeRedis()
    monkeypatch.setattr(constr, "redis_client", fake)
    return fake


# ---------------------------------------------------------------------------
# Спеки площадки и полезные payloads
# ---------------------------------------------------------------------------

OZON_SPEC = {
    "attributes": [
        {"id": "17028481", "name": "Тип", "type": "select", "required": True,
         "values": ["Чайник", "Термопот"]},
        {"id": "4180", "name": "Бренд", "type": "text", "required": True},
        {"id": "85", "name": "Цвет", "type": "multiselect", "values": ["белый", "чёрный"]},
        {"id": "9352", "name": "Объём, л", "type": "number", "unit": "л"},
        {"id": "200500", "name": "Название модели (для объединения в одну карточку)",
         "type": "text"},
        {"id": "730", "name": "Нужен код маркировки", "type": "select",
         "values": ["Нет"]},
    ]
}


@pytest.fixture(scope="module")
def ozon_specs():
    seed_specs(
        "ozon",
        [
            {"category_id": "17028480", "category_name": "Чайники и термопоты",
             "spec": OZON_SPEC},
            {"category_id": "17027483", "category_name": "Термосы и фляги", "spec": {}},
        ],
    )


def _card(**over):
    """Валидная карточка Ozon — проходит валидацию шаблона Ozon целиком
    (канон-атрибуты, НДС, ТН ВЭД, габариты, фото)."""
    card = {
        "platform": "ozon",
        "category_code": "17028480",
        "name": "Чайник электрический X1",
        "price": 2990.50,
        "sku": "KET-X1",
        "brand": "BrandX",
        "description": "Быстрый чайник на 1,7 л со стеклянной колбой",
        "photos": ["https://cdn.example.com/1.jpg", "https://cdn.example.com/2.jpg"],
        "vat_rate": "none",
        "okpd_code": "8516101000",
        "package_weight_grams": 1200,
        "package_height_mm": 250,
        "package_width_mm": 200,
        "package_length_mm": 220,
        "attributes": {
            "17028481": "Чайник",
            "4180": "BrandX",
            "85": "белый",
            "200500": "X1",
            "730": "Нет",
        },
        "attr_names": {
            "17028481": "Тип",
            "4180": "Бренд",
            "85": "Цвет",
            "200500": "Название модели (для объединения в одну карточку)",
            "730": "Нужен код маркировки",
        },
    }
    card.update(over)
    return card


def _err_code(r) -> str:
    return (r.json().get("error") or {}).get("code", "")


def _start_session(client, fake_redis):
    r = client.post("/api/constructor/session")
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------
# Площадки и лимиты
# ---------------------------------------------------------------------------


def test_platforms_kaspi_disabled_and_limits(client):
    r = client.get("/api/constructor/platforms")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert "set-cookie" not in r.headers
    body = r.json()
    ids = {p["id"]: p for p in body["platforms"]}
    assert ids["ozon"]["enabled"] is True
    assert ids["wildberries"]["enabled"] is True
    assert ids["yandex"]["enabled"] is True
    # Kaspi — видна, но заблокирована до Коммита 11 (честный тултип)
    assert ids["kaspi"]["enabled"] is False
    assert "Kaspi" in ids["kaspi"]["reason"]
    # Лимиты анонимного режима — из ТЗ
    assert body["limits"] == {"max_cards": 3, "ttl_hours": 24, "sessions_per_day": 5}


def test_platforms_uzum_follows_feature_flag(client, monkeypatch):
    monkeypatch.setattr(constr.settings, "UZUM_ENABLED", False)
    body = client.get("/api/constructor/platforms").json()
    uzum = {p["id"]: p for p in body["platforms"]}["uzum"]
    assert uzum["enabled"] is False and uzum["reason"]

    # uzum-операции под выключенным флагом — 404 (не 500)
    r = client.get("/api/constructor/categories", params={"platform": "uzum"})
    assert r.status_code == 404


def test_unknown_platform_is_404(client):
    r = client.get("/api/constructor/categories", params={"platform": "nope"})
    assert r.status_code == 404
    r = client.get("/api/constructor/form", params={"platform": "nope", "category": "x"})
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Категории и форма
# ---------------------------------------------------------------------------


def test_categories_search_and_limit(client, ozon_specs):
    # ILIKE регистронезависим в Postgres (прод); SQLite-тесты ищут
    # в точном регистре — то же свойство у /products/categories-suggest
    r = client.get("/api/constructor/categories", params={"platform": "ozon", "q": "Чайник"})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["categories"][0]["code"] == "17028480"
    assert body["categories"][0]["name"] == "Чайники и термопоты"

    # без поиска — все листовые категории площадки
    body = client.get("/api/constructor/categories", params={"platform": "ozon"}).json()
    assert body["total"] == 2

    # лимит выдачи
    body = client.get(
        "/api/constructor/categories", params={"platform": "ozon", "limit": 1}
    ).json()
    assert len(body["categories"]) == 1 and body["total"] == 2


def test_categories_uzum_from_reference_tree(client):
    body = client.get(
        "/api/constructor/categories", params={"platform": "uzum", "q": UZUM_ROOT}
    ).json()
    assert body["platform"] == "uzum"
    assert body["total"] >= 1
    first = body["categories"][0]
    assert first["name"] == UZUM_ROOT and first["code"].isdigit()


def test_form_canonical_fields_and_attributes(client, ozon_specs):
    r = client.get(
        "/api/constructor/form",
        params={"platform": "ozon", "category": "17028480"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["platform"] == "ozon"
    assert body["category_code"] == "17028480"
    assert body["category_name"] == "Чайники и термопоты"
    codes = [f["code"] for f in body["fields"]]
    # канонические поля + атрибуты спека одной пачкой
    for must in ("name", "price", "photos", "brand", "description", "vat_rate",
                 "weight_grams", "package_length_mm"):
        assert must in codes
    attrs = {f["code"]: f for f in body["fields"] if f["group"] == "attributes"}
    assert attrs["17028481"]["type"] == "enum"
    assert attrs["17028481"]["mandatory"] is True
    assert attrs["17028481"]["values"] == ["Чайник", "Термопот"]
    assert attrs["85"]["type"] == "multi"
    assert attrs["9352"]["unit"] == "л"

    # категорию можно передать и именем (как GET /api/specs/...)
    by_name = client.get(
        "/api/constructor/form",
        params={"platform": "ozon", "category": "Чайники и термопоты"},
    ).json()
    assert by_name["category_code"] == "17028480"


def test_form_uzum_fields_from_template(client):
    r = client.get(
        "/api/constructor/form",
        params={"platform": "uzum", "category": UZUM_ROOT},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["platform"] == "uzum"
    codes = [f["code"] for f in body["fields"]]
    # ИКПУ/бренд/упаковка у Uzum обязательны (шаблон помечает *)
    fields = {f["code"]: f for f in body["fields"]}
    assert fields["okpd_code"]["mandatory"] is True
    assert fields["brand"]["mandatory"] is True
    assert fields["package_weight_grams"]["mandatory"] is True
    assert "name_uz" in codes and "country" in codes
    assert "vat_rate" not in codes  # НДС — поле РФ-площадок


def test_form_unknown_category_is_404(client, ozon_specs):
    r = client.get(
        "/api/constructor/form", params={"platform": "ozon", "category": "no-such-cat"}
    )
    assert r.status_code == 404


def test_form_without_category_is_rejected(client):
    # нет category → 422 (обязательный query-параметр FastAPI)
    assert (
        client.get("/api/constructor/form", params={"platform": "ozon"}).status_code == 422
    )


def test_form_category_without_attributes_has_note(client, ozon_specs):
    body = client.get(
        "/api/constructor/form", params={"platform": "ozon", "category": "17027483"}
    ).json()
    assert "нет обязательных атрибутов" in body["notes"][0]


# ---------------------------------------------------------------------------
# Анонимная сессия
# ---------------------------------------------------------------------------


def test_session_headers_and_shape(client, fake_redis):
    body = _start_session(client, fake_redis)
    assert body["cards"] == []
    assert body["limits"]["max_cards"] == 3
    assert body["token"]

    r = client.get(f"/api/constructor/session/{body['token']}")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert "set-cookie" not in r.headers
    assert r.json()["cards"] == []


def test_sixth_session_per_day_is_429(client, fake_redis):
    # 5 сессий уже потрачено с этого IP — шестая отклоняется
    fake_redis.seed("pubconstr:rl:day:testclient", 5, 86400)
    r = client.post("/api/constructor/session")
    assert r.status_code == 429
    assert _err_code(r) == "RATE_LIMITED"
    assert int(r.headers["retry-after"]) > 0


def test_session_expired_is_410(client, fake_redis):
    token = _start_session(client, fake_redis)["token"]
    fake_redis.expire_now(f"pubconstr:{token}")
    assert client.get(f"/api/constructor/session/{token}").status_code == 410
    assert (
        client.get(f"/api/constructor/session/{token}").json()["error"]["code"]
        == "SESSION_EXPIRED"
    )


def test_autosave_cards_and_fourth_card_limit(client, fake_redis):
    token = _start_session(client, fake_redis)["token"]

    cards = [
        _card(name=f"Товар {i}", sku=f"SKU-{i}", price=100 + i) for i in range(3)
    ]
    r = client.put(f"/api/constructor/session/{token}/cards", json={"cards": cards})
    assert r.status_code == 200
    assert len(r.json()["cards"]) == 3

    # карточки вернулись из сессии (санитайз сохранил поля)
    got = client.get(f"/api/constructor/session/{token}").json()["cards"]
    assert got[0]["name"] == "Товар 0"

    # четвёртая карточка — 422 с честным текстом про регистрацию
    r = client.put(
        f"/api/constructor/session/{token}/cards",
        json={"cards": cards + [_card(name="Лишняя")]},
    )
    assert r.status_code == 422
    assert "зарегистрируйтесь" in r.json()["error"]["message"]


def test_autosave_sanitizes_bad_payload(client, fake_redis):
    token = _start_session(client, fake_redis)["token"]
    bad = _card(photos=["ftp://not-a-site/1.jpg"])
    r = client.put(f"/api/constructor/session/{token}/cards", json={"cards": [bad]})
    assert r.status_code == 422  # некорректный протокол ссылки на фото

    bad2 = _card(price=-5)
    r = client.put(f"/api/constructor/session/{token}/cards", json={"cards": [bad2]})
    assert r.status_code == 422  # отрицательная цена


def test_redis_down_session_is_503(client, monkeypatch):
    monkeypatch.setattr(constr, "redis_client", DeadRedis())
    r = client.post("/api/constructor/session")
    assert r.status_code == 503
    assert _err_code(r) == "CONSTRUCTOR_STORE_UNAVAILABLE"


def test_public_validate_inline_cards(client, ozon_specs):
    r = client.post(
        "/api/constructor/validate",
        json={
            "platform": "ozon",
            "cards": [
                _card(),  # готовая к выгрузке
                _card(name="", price=0),  # без названия и цены
            ],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2 and body["ready"] == 1
    by_name = {res["name"]: res for res in body["results"]}
    assert by_name["Чайник электрический X1"]["ready"] is True
    empty = [res for res in body["results"] if not res["name"]][0]
    fields = {i["field"] for i in empty["issues"]}
    assert "name" in fields and "price" in fields


def test_public_validate_platform_mismatch(client, ozon_specs):
    # карточка Uzum при экспорте в Ozon — ошибка с понятным текстом
    r = client.post(
        "/api/constructor/validate",
        json={"platform": "ozon", "cards": [_card(platform="uzum")]},
    )
    body = r.json()
    assert body["ready"] == 0
    assert any(
        i["field"] == "platform" and i["level"] == "error" for i in body["results"][0]["issues"]
    )


# ---------------------------------------------------------------------------
# Карточки авторизованного (CRUD + валидация по id)
# ---------------------------------------------------------------------------


def test_cards_crud_full_cycle(client, fake_redis, user_headers, ozon_specs):
    # создание: 422 без обязательных, 404 с неизвестной категорией
    r = client.post(
        "/api/constructor/cards", json=_card(name=""), headers=user_headers
    )
    assert r.status_code == 422
    r = client.post(
        "/api/constructor/cards",
        json=_card(category_code="nope"),
        headers=user_headers,
    )
    assert r.status_code == 404

    # создание валидной карточки
    r = client.post("/api/constructor/cards", json=_card(), headers=user_headers)
    assert r.status_code == 201, r.text
    card = r.json()
    assert card["platform"] == "ozon"
    assert card["category_name"] == "Чайники и термопоты"
    assert card["price"] == 2990.5
    assert card["attributes"]["17028481"] == "Чайник"
    assert card["status"] == "draft"
    card_id = card["id"]

    # атрибуты материализованы с МЕТКАМИ (их видит страница «Атрибуты»)
    with SessionLocal() as db:
        from database.models import Product

        p = db.get(Product, card_id)
        assert p.source == "manual" and p.status == "draft"
        assert p.constructor["platform"] == "ozon"
        assert p.constructor["attr_names"]["17028481"] == "Тип"
        assert {a.name: a.value for a in p.attributes}["Тип"] == "Чайник"
        assert p.mapped_category == "Чайники и термопоты"

    # список карточек: только конструкторные
    r = client.get("/api/constructor/cards", headers=user_headers)
    assert r.status_code == 200
    assert [c["id"] for c in r.json()["cards"]] == [card_id]
    # фильтр по площадке
    body = client.get(
        "/api/constructor/cards", params={"platform": "yandex"}, headers=user_headers
    ).json()
    assert body["total"] == 0

    # PATCH: автосейв цены (partial — name/price не обязательны)
    r = client.patch(
        f"/api/constructor/cards/{card_id}", json={"price": 3490}, headers=user_headers
    )
    assert r.status_code == 200
    assert r.json()["price"] == 3490

    # PATCH: очистка значения атрибута удаляет его из constructor
    r = client.patch(
        f"/api/constructor/cards/{card_id}",
        json={"attributes": {"85": ""}},
        headers=user_headers,
    )
    assert r.status_code == 200
    assert "85" not in r.json()["attributes"]
    assert "17028481" in r.json()["attributes"]  # остальные на месте

    # GET одной карточки
    r = client.get(f"/api/constructor/cards/{card_id}", headers=user_headers)
    assert r.status_code == 200 and r.json()["sku"] == "KET-X1"

    # DELETE → 204, повторный GET → 404
    assert (
        client.delete(f"/api/constructor/cards/{card_id}", headers=user_headers).status_code
        == 204
    )
    assert (
        client.get(f"/api/constructor/cards/{card_id}", headers=user_headers).status_code
        == 404
    )


def test_card_platform_change_requires_category(client, user_headers, ozon_specs):
    card_id = client.post(
        "/api/constructor/cards", json=_card(), headers=user_headers
    ).json()["id"]
    r = client.patch(
        f"/api/constructor/cards/{card_id}",
        json={"platform": "wildberries"},
        headers=user_headers,
    )
    assert r.status_code == 422
    assert "категорию" in r.json()["error"]["message"]


def test_card_hidden_from_other_user(client, user_headers, ozon_specs):
    card_id = client.post(
        "/api/constructor/cards", json=_card(), headers=user_headers
    ).json()["id"]
    assert register_user(client, "constr-stranger").status_code == 201
    stranger = login_headers(client, "constr-stranger")
    assert (
        client.get(f"/api/constructor/cards/{card_id}", headers=stranger).status_code == 404
    )
    assert (
        client.patch(
            f"/api/constructor/cards/{card_id}", json={"price": 1}, headers=stranger
        ).status_code
        == 404
    )
    assert (
        client.delete(f"/api/constructor/cards/{card_id}", headers=stranger).status_code == 404
    )


def test_regular_product_is_not_a_card(client, user_headers, ozon_specs):
    """Обычный товар (без спец-словаря) не виден контуру карточек — 404."""
    with SessionLocal() as db:
        from database.models import Product, User

        user = db.query(User).filter(User.username != "e2e-admin").first()
        plain = Product(user_id=user.id, name="Обычный товар", price=100, source="ozon")
        db.add(plain)
        db.commit()
        plain_id = plain.id
    assert (
        client.get(f"/api/constructor/cards/{plain_id}", headers=user_headers).status_code
        == 404
    )
    assert client.get("/api/constructor/cards", headers=user_headers).json()["total"] == 0


def test_cards_validate_by_ids(client, user_headers, ozon_specs):
    good = client.post(
        "/api/constructor/cards", json=_card(name="Готовая"), headers=user_headers
    ).json()
    # «Тип» — словарный канон-атрибут: значение не из словаря → error
    dict_miss = client.post(
        "/api/constructor/cards",
        json=_card(name="Мимо словаря", attributes={"17028481": "Самовар"}),
        headers=user_headers,
    ).json()
    # у Ozon отсутствие фото — warning (не блокирует выгрузку)
    no_photos = client.post(
        "/api/constructor/cards",
        json=_card(name="Без фото", photos=[]),
        headers=user_headers,
    ).json()

    r = client.post(
        "/api/constructor/cards/validate",
        json={
            "platform": "ozon",
            "ids": [good["id"], dict_miss["id"], no_photos["id"]],
        },
        headers=user_headers,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3
    # errors: «Мимо словаря» (значение не из словаря) и «Без фото»
    # (главное фото* — обязательное поле XLS-шаблона Ozon)
    assert body["ready"] == 1
    by_id = {res["id"]: res for res in body["results"]}
    assert by_id[good["id"]]["ready"] is True
    # warnings допустимы (штрихкод Ozon сгенерит сам) — ошибок нет
    assert not [i for i in by_id[good["id"]]["issues"] if i["level"] == "error"]
    dict_issues = by_id[dict_miss["id"]]["issues"]
    assert any(
        i["level"] == "error" and "словар" in i["message"] for i in dict_issues
    )
    assert any(
        i["field"] == "main_photo" and i["level"] == "error"
        for i in by_id[no_photos["id"]]["issues"]
    )
    assert by_id[no_photos["id"]]["ready"] is False


# ---------------------------------------------------------------------------
# Claim: анонимная сессия → аккаунт
# ---------------------------------------------------------------------------


def test_claim_requires_auth(client, fake_redis):
    token = _start_session(client, fake_redis)["token"]
    assert client.post(f"/api/constructor/session/{token}/claim").status_code == 401


def test_claim_creates_cards_and_is_idempotent(client, fake_redis, user_headers, ozon_specs):
    token = _start_session(client, fake_redis)["token"]
    cards = [_card(name="Карточка А", sku="A-1"), _card(name="Карточка Б", sku="B-2")]
    assert (
        client.put(f"/api/constructor/session/{token}/cards", json={"cards": cards}).status_code
        == 200
    )

    first = client.post(f"/api/constructor/session/{token}/claim", headers=user_headers)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result == {"cards_created": 2, "cards_skipped": 0}

    # повторный claim — тот же ответ, без дублей в БД
    second = client.post(f"/api/constructor/session/{token}/claim", headers=user_headers)
    assert second.status_code == 200
    assert second.json() == result

    user_id = int(
        client.get("/api/products", headers=user_headers).json()["products"][0]["user_id"]
    )
    with SessionLocal() as db:
        from database.models import Product

        products = db.query(Product).filter(Product.user_id == user_id).all()
        assert len(products) == 2  # не 4 — идемпотентность честная
        assert all(p.source == "manual" and p.status == "draft" for p in products)
        assert all(p.constructor and p.constructor["platform"] == "ozon" for p in products)
        # атрибуты материализованы с метками
        p_a = next(p for p in products if p.sku == "A-1")
        assert {a.name: a.value for a in p_a.attributes}["Тип"] == "Чайник"

    # карточки появились в списке конструктора этого пользователя
    body = client.get("/api/constructor/cards", headers=user_headers).json()
    assert {c["sku"] for c in body["cards"]} == {"A-1", "B-2"}


def test_parallel_claim_is_atomic(client, fake_redis, user_headers, ozon_specs, monkeypatch):
    """Два ПАРАЛЛЕЛЬНЫХ claim одной сессии: побеждает один (Lua CAS),
    второй ждёт и получает ТОТ ЖЕ ответ; карточки записаны один раз."""
    import routers.constructor._claim as claim_router

    token = _start_session(client, fake_redis)["token"]
    cards = [_card(name=f"Карточка {i}", sku=f"P-{i}") for i in range(3)]
    client.put(f"/api/constructor/session/{token}/cards", json={"cards": cards})

    real_claim = claim_router.claim_cards

    def slow_claim(session, user_id, token=""):
        time.sleep(0.3)
        return real_claim(session, user_id, token)

    monkeypatch.setattr(claim_router, "claim_cards", slow_claim)

    results: dict[str, tuple[int, dict]] = {}

    def _claim(tag: str):
        c = TestClient(main_module.app)
        r = c.post(f"/api/constructor/session/{token}/claim", headers=user_headers)
        results[tag] = (r.status_code, r.json())

    threads = [threading.Thread(target=_claim, args=(t,)) for t in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert {s for s, _ in results.values()} == {200}, results
    assert results["a"][1] == results["b"][1]
    assert results["a"][1]["cards_created"] == 3

    user_id = int(
        client.get("/api/products", headers=user_headers).json()["products"][0]["user_id"]
    )
    with SessionLocal() as db:
        from database.models import Product

        assert db.query(Product).filter(Product.user_id == user_id).count() == 3


def test_claim_rate_limit_is_per_user(client, fake_redis, user_headers, ozon_specs):
    token = _start_session(client, fake_redis)["token"]
    client.put(
        f"/api/constructor/session/{token}/cards",
        json={"cards": [_card(name="Одна", sku="R-1")]},
    )

    for _ in range(10):
        r = client.post(f"/api/constructor/session/{token}/claim", headers=user_headers)
        assert r.status_code == 200

    eleventh = client.post(f"/api/constructor/session/{token}/claim", headers=user_headers)
    assert eleventh.status_code == 429
    assert _err_code(eleventh) == "RATE_LIMITED"

    # соседний аккаунт с того же IP: своя квота, не задета
    assert register_user(client, "claim-constr-neighbour").status_code == 201
    neighbour = login_headers(client, "claim-constr-neighbour")
    r = client.post(f"/api/constructor/session/{token}/claim", headers=neighbour)
    assert r.status_code == 200
    assert r.json()["cards_created"] == 1  # сохранённый claim_result победителя


def test_claim_expired_session_is_410(client, fake_redis, user_headers):
    token = _start_session(client, fake_redis)["token"]
    fake_redis.expire_now(f"pubconstr:{token}")
    r = client.post(f"/api/constructor/session/{token}/claim", headers=user_headers)
    assert r.status_code == 410
    assert _err_code(r) == "SESSION_EXPIRED"


# ---------------------------------------------------------------------------
# Выгрузка карточки существующим контуром экспорта
# ---------------------------------------------------------------------------


def test_card_exports_via_existing_xlsx_contour(client, user_headers, ozon_specs):
    """Карточка (draft) выгружается обычным /api/export/xlsx/{platform} по
    product_ids: квота/formula-guard/macro-integrity работают автоматически."""
    card = client.post(
        "/api/constructor/cards", json=_card(name="Чайник конструкторный"), headers=user_headers
    ).json()

    r = client.get(
        "/api/export/xlsx/ozon",
        params={"product_ids": str(card["id"])},
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    assert (
        "spreadsheetml" in r.headers["content-type"]
        or r.headers["content-type"] == "application/zip"
    )
    assert "attachment" in r.headers["content-disposition"].lower()


# ---------------------------------------------------------------------------
# Коммит 16.1: SEO-половина — utm в session_start, constructor_export,
# pack_waitlist, конверсии в админ-воронке
# ---------------------------------------------------------------------------


def _events(event: str, user_id: int | None = None) -> list:
    """События воронки из БД (опционально — только конкретного юзера)."""
    from database.models import ProductEvent

    with SessionLocal() as db:
        q = db.query(ProductEvent).filter(ProductEvent.event == event)
        if user_id is not None:
            q = q.filter(ProductEvent.user_id == user_id)
        return [
            {"props": e.props or {}, "user_id": e.user_id}
            for e in q.order_by(ProductEvent.id).all()
        ]


def test_session_start_accepts_utm_props(client, fake_redis):
    """POST /session с {utm_source, utm_campaign} — метки SEO-захода
    попадают в props constructor_session_start (ТЗ 16.1 п.1.2)."""
    r = client.post(
        "/api/constructor/session",
        json={"utm_source": "seo", "utm_campaign": "konstruktor-ozon"},
    )
    assert r.status_code == 201, r.text
    events = _events("constructor_session_start")
    assert events, "событие session_start не записано"
    assert events[-1]["props"].get("utm_campaign") == "konstruktor-ozon"
    assert events[-1]["props"].get("utm_source") == "seo"

    # Пустое тело — прежнее поведение (201, props пустые)
    r = client.post("/api/constructor/session")
    assert r.status_code == 201, r.text
    assert _events("constructor_session_start")[-1]["props"] == {}


def test_constructor_export_emitted_once_per_export(client, ozon_specs):
    """Воронка «собрал → выгрузил»: constructor_export эмитится серверно
    ровно один раз на выгрузку с карточками конструктора (props: platform,
    cards, credits:0); выгрузка обычного товара событие не создаёт."""
    import uuid

    from database.models import User

    username = f"export-evt-{uuid.uuid4().hex[:8]}"
    assert register_user(client, username).status_code == 201
    headers = login_headers(client, username)
    with SessionLocal() as db:
        user_id = db.query(User).filter(User.username == username).one().id

    # Карточка конструктора → выгрузка → ровно одно событие
    card = client.post(
        "/api/constructor/cards", json=_card(name="Чайник экспортный"), headers=headers
    ).json()
    r = client.get(
        "/api/export/xlsx/ozon",
        params={"product_ids": str(card["id"])},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    events = _events("constructor_export", user_id)
    assert len(events) == 1, f"ожидалось 1 событие, найдено {len(events)}"
    assert events[0]["props"] == {"platform": "ozon", "cards": 1, "credits": 0}

    # Повторная выгрузка той же карточки — ещё одно событие (на каждую выгрузку)
    r = client.get(
        "/api/export/xlsx/ozon",
        params={"product_ids": str(card["id"])},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert len(_events("constructor_export", user_id)) == 2

    # Обычный (не конструкторский) товар — события нет
    from database.models import Product

    with SessionLocal() as db:
        plain = Product(
            user_id=user_id,
            name="Обычный товар",
            source="file",
            status="success",
            category="Чайники и термопоты",
            price=100,
        )
        db.add(plain)
        db.commit()
        db.refresh(plain)
        plain_id = plain.id
    r = client.get(
        "/api/export/xlsx/ozon",
        params={"product_ids": str(plain_id)},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert len(_events("constructor_export", user_id)) == 2, "обычный товар не должен эмитить"


def test_pack_waitlist_beacon_whitelisted(client):
    """pack_waitlist (форма email на /pricing) проходит whitelist
    клиентских событий; чужое имя — 400; oversized props — 400 (cap)."""
    r = client.post(
        "/api/public/event",
        json={"event": "pack_waitlist", "props": {"email": "sel@ler.ru", "utm_campaign": "pricing-pack"}},
    )
    assert r.status_code == 200, r.text

    r = client.post("/api/public/event", json={"event": "pack_waitlist_v2", "props": {}})
    assert r.status_code == 400

    r = client.post(
        "/api/public/event",
        json={"event": "pack_waitlist", "props": {"email": "x" * 3072}},
    )
    assert r.status_code == 400


def test_admin_funnel_has_constructor_conversions(client, admin_headers):
    """В сводке воронки появились конверсии конструктора (ТЗ 16.1 п.1.3):
    session→card и card→export — карточки для FunnelSection в админке."""
    r = client.get("/api/admin/funnel", params={"days": 14}, headers=admin_headers)
    assert r.status_code == 200, r.text
    conv = r.json()["conversion"]
    assert "constructor_session_to_card" in conv
    assert "constructor_card_to_export" in conv
