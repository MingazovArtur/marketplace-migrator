"""E2E: миграция товаров, дефолты и профили миграции.

Миграция — ядро продукта. Celery-задачи выполняются в процессе теста
(eager, см. conftest) — проверяется та же бизнес-логика воркера:
  - предпросмотр: подбор категории (ручная из модалки > mapped_category >
    авто) и пересчёт цены по правилам площадки;
  - одиночная миграция: статус pending → success, категория назначения из
    спеков, цена × коэффициент площадки, ярлык источника «A → B»;
  - отказ при нулевой цене (статус error + понятное сообщение);
  - пакетная миграция: все товары разом, история миграций пишется;
  - дефолты: сохранение глобальных/по категории, дозаполнение пропусков,
    счётчик пропусков /api/defaults/gaps;
  - профили миграции: создание, применение (дефолты → глобальные), удаление.
"""

from conftest import get_product, migrate_batch, migrate_product, seed_specs


def _setup(client, headers, specs_platform="wildberries"):
    """Мок-импорт (3 товара Ozon) + спеки площадки-приёмника."""
    r = client.post("/api/import", json={"key": "test:test"}, headers=headers)
    assert r.status_code == 200
    seed_specs(
        specs_platform,
        [
            {
                "category_id": "tgt-1",
                "category_name": "Дом и сад / Швабры",
                "spec": {"required_fields": ["Наименование"]},
            },
            {
                "category_id": "tgt-2",
                "category_name": "Электроника / Смартфоны",
                "spec": {"required_fields": ["Наименование"]},
            },
        ],
    )
    products = client.get("/api/products", headers=headers).json()["products"]
    assert len(products) == 3
    return products


# ---------------------------------------------------------------------------
# Предпросмотр миграции
# ---------------------------------------------------------------------------


def test_migrate_preview_recalculates_price_and_category(client, user_headers):
    products = _setup(client, user_headers)
    mop = next(p for p in products if "Швабра" in p["name"])

    r = client.post(
        "/api/migrate/preview",
        json={"product_id": mop["id"], "platform": "wildberries"},
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    preview = r.json()["preview"]
    assert preview["original"]["price"] == 899.0
    # цена пересчитана по правилу площадки (PRICE_RULES), а не скопирована
    assert preview["target"]["price"] != preview["original"]["price"]
    assert preview["target"]["price"] > 0
    assert preview["mapping_reason"], "причина подбора категории обязательна"


def test_migrate_preview_404_for_foreign_product(client, user_headers):
    _setup(client, user_headers)
    r = client.post(
        "/api/migrate/preview",
        json={"product_id": 999999, "platform": "wildberries"},
        headers=user_headers,
    )
    assert r.status_code == 404


def test_migrate_preview_unknown_platform(client, user_headers):
    products = _setup(client, user_headers)
    r = client.post(
        "/api/migrate/preview",
        json={"product_id": products[0]["id"], "platform": "not-a-market"},
        headers=user_headers,
    )
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Одиночная миграция
# ---------------------------------------------------------------------------


def test_single_migration_full_cycle(client, user_headers):
    products = _setup(client, user_headers)
    mop = next(p for p in products if "Швабра" in p["name"])

    r = migrate_product(client, user_headers, mop["id"], "wildberries")
    assert r.status_code == 200, r.text
    assert r.json()["success"] is True
    assert r.json()["task_id"]

    fresh = get_product(client, user_headers, mop["id"])
    assert fresh["status"] == "success"
    assert fresh["error_message"] is None
    # категория назначения выбрана из спеков площадки-приёмника
    assert fresh["mapped_category"] == "Дом и сад / Швабры"
    # источник: была Ozon (тест) → стала Wildberries
    assert "Wildberries" in fresh["source"] or "WB" in fresh["source"]
    # цена пересчитана по правилу площадки
    from core.platforms import PRICE_RULES

    expected = round(899.0 * float(PRICE_RULES["wildberries"]), 2)
    assert fresh["price"] == expected

    # история миграций зафиксировала операцию
    history = client.get("/api/history", headers=user_headers)
    assert history.status_code == 200
    assert history.json().get("total", len(history.json().get("history", []))) >= 1


def test_single_migration_with_edited_category_and_price(client, user_headers):
    """Правки из модалки миграции (edited_data) применяются к карточке."""
    products = _setup(client, user_headers)
    phone = next(p for p in products if "Смартфон" in p["name"])

    r = migrate_product(
        client,
        user_headers,
        phone["id"],
        "wildberries",
        category="Электроника / Смартфоны",
        price=15000,
    )
    assert r.status_code == 200, r.text

    fresh = get_product(client, user_headers, phone["id"])
    assert fresh["status"] == "success"
    assert fresh["mapped_category"] == "Электроника / Смартфоны"
    assert fresh["price"] == round(15000 * float(_price_rule("wildberries")), 2)


def _price_rule(platform: str) -> float:
    from core.platforms import PRICE_RULES

    return PRICE_RULES.get(platform, 1.0)


def test_migration_rejects_zero_price(client, user_headers):
    products = _setup(client, user_headers)
    tea = next(p for p in products if "Чай" in p["name"])
    # цену в ноль через правку карточки
    client.patch(f"/api/products/{tea['id']}", json={"price": 0.01}, headers=user_headers)

    r = migrate_product(client, user_headers, tea["id"], "wildberries", price=0)
    assert r.status_code == 200, r.text

    fresh = get_product(client, user_headers, tea["id"])
    assert fresh["status"] == "error"
    assert "Цена товара = 0" in fresh["error_message"]


def test_migration_requires_ownership(client, user_headers):
    import uuid

    from conftest import login_headers, register_user

    products = _setup(client, user_headers)

    other = f"mig-other-{uuid.uuid4().hex[:8]}"
    register_user(client, other)
    other_headers = login_headers(client, other)

    r = client.post(
        f"/api/migrate/{products[0]['id']}",
        json={"platform": "wildberries"},
        headers=other_headers,
    )
    assert r.status_code == 404, "чужой товар не мигрируется и не раскрывается"


# ---------------------------------------------------------------------------
# Пакетная миграция
# ---------------------------------------------------------------------------


def test_batch_migration_moves_all_products(client, user_headers):
    products = _setup(client, user_headers)
    ids = [p["id"] for p in products]

    r = migrate_batch(client, user_headers, ids, "wildberries")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True
    assert body["total"] == 3
    assert body["batch_id"]

    # все карточки мигрированы
    for pid in ids:
        fresh = get_product(client, user_headers, pid)
        assert fresh["status"] == "success", f"товар {pid}: {fresh.get('error_message')}"

    # фильтр по статусу отражает результат
    ok = client.get("/api/products", params={"status": "success"}, headers=user_headers).json()
    assert ok["total"] == 3


def test_batch_migration_unknown_platform(client, user_headers):
    products = _setup(client, user_headers)
    r = client.post(
        "/api/migrate/batch",
        json={"product_ids": [products[0]["id"]], "platform": "nope"},
        headers=user_headers,
    )
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Дефолты и дозаполнение пропусков
# ---------------------------------------------------------------------------


def test_defaults_save_and_apply_fill_gaps(client, user_headers):
    products = _setup(client, user_headers)

    # до дефолтов у карточек есть пропуски (вес, НДС, ТН ВЭД)
    gaps_before = client.get("/api/defaults/gaps", headers=user_headers).json()
    assert gaps_before["total"] == 3
    assert gaps_before["products_with_gaps"] == 3

    # сохраняем глобальные дефолты
    r = client.put(
        "/api/defaults",
        json={
            "vat_rate": "20",
            "okpd_code": "8203000100",
            "package_weight_grams": 1000,
            "package_width_mm": 100,
            "package_height_mm": 100,
            "package_length_mm": 100,
            "brand": "E2E",
        },
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["defaults"]["vat_rate"] == "20"

    # GET /api/defaults отдаёт сохранённое
    saved = client.get("/api/defaults", headers=user_headers).json()
    assert saved["global"]["okpd_code"] == "8203000100"

    # дозаполнение пропусков (базовые поля логистики: НДС, ТН ВЭД, вес,
    # габариты; бренд дефолтами не дозаполняется — только логистика и цена)
    r = client.post(
        "/api/products/apply-defaults",
        json={"product_ids": [p["id"] for p in products]},
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["updated"] == 3
    assert body["fields"]["vat_rate"] == 3
    assert body["fields"]["package_weight_grams"] == 3

    # пропусков больше нет
    gaps_after = client.get("/api/defaults/gaps", headers=user_headers).json()
    assert gaps_after["products_with_gaps"] == 0

    fresh = get_product(client, user_headers, products[0]["id"])
    assert fresh["vat_rate"] == "20"
    assert fresh["okpd_code"] == "8203000100"
    assert fresh["package_weight_grams"] == 1000


def test_defaults_do_not_overwrite_filled_fields(client, user_headers):
    """Дефолты заполняют только ПУСТЫЕ поля — уже указанные не трогают."""
    products = _setup(client, user_headers)
    client.put(
        "/api/defaults",
        json={"package_weight_grams": 1000},
        headers=user_headers,
    )
    # у первой карточки свой вес
    client.put(
        f"/api/products/{products[0]['id']}/logistics",
        json={"package_weight_grams": 5555},
        headers=user_headers,
    )

    r = client.post(
        "/api/products/apply-defaults",
        json={"product_ids": [products[0]["id"]]},
        headers=user_headers,
    )
    assert r.status_code == 200

    fresh = get_product(client, user_headers, products[0]["id"])
    assert fresh["package_weight_grams"] == 5555, "заполненное поле не перезаписывается"


# ---------------------------------------------------------------------------
# Профили миграции
# ---------------------------------------------------------------------------


def test_migration_profiles_lifecycle(client, user_headers):
    _setup(client, user_headers)

    # создание
    r = client.post(
        "/api/migration-profiles",
        json={
            "name": "WB для дома",
            "platform": "wildberries",
            "vat_rate": "20",
            "package_weight_grams": 800,
            "brand": "HomeBrand",
        },
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    profile = r.json()["profile"]
    assert r.json()["created"] is True
    assert profile["platform"] == "wildberries"

    # листинг
    listed = client.get("/api/migration-profiles", headers=user_headers).json()["profiles"]
    assert any(p["name"] == "WB для дома" for p in listed)

    # применение: дефолты профиля становятся глобальными
    r = client.post(f"/api/migration-profiles/{profile['id']}/apply", headers=user_headers)
    assert r.status_code == 200, r.text
    assert r.json()["platform"] == "wildberries"

    glob = client.get("/api/defaults", headers=user_headers).json()["global"]
    assert glob["vat_rate"] == "20"
    assert glob["package_weight_grams"] == 800
    assert glob["brand"] == "HomeBrand"

    # удаление
    assert (
        client.delete(f"/api/migration-profiles/{profile['id']}", headers=user_headers).status_code
        == 200
    )
    assert (
        client.delete(f"/api/migration-profiles/{profile['id']}", headers=user_headers).status_code
        == 404
    )
