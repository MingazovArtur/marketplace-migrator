"""E2E: спецификации площадок и эталонные шаблоны.

Спеки (PlatformCategorySpec) в проде загружает фоновая задача refresh
(сетевой доступ к API площадки); в тестах справочник сеется напрямую в БД
теми же строками, а проверяется клиентский контракт:
  - полный список /api/specs/{platform}, лёгкие имена /names, один спек
    по id ИЛИ имени (в т.ч. со слэшами в названии);
  - удаление спека/всех спеков — только админ (В-2: иначе 403);
  - дерево категорий строится по parent_category_id.

Эталонные шаблоны площадок (влияют на экспорт всех пользователей):
  - загрузка админом валидного XLSX (заголовок с «Артикул»/«Наименование»),
    листинг, статус, скачивание (байт-в-байт), удаление;
  - рядовой пользователь не может загрузить/удалить эталон (403);
  - мусорный файл (не XLSX / без строки заголовков) отклоняется.
"""

import io

from conftest import make_template_xlsx, seed_specs

SPEC_ROWS = [
    {
        "category_id": "wb-root",
        "category_name": "Дом и сад",
        "parent_category_id": None,
        "spec": {},
    },
    {
        "category_id": "wb-mops",
        "category_name": "Дом и сад / Швабры",
        "parent_category_id": "wb-root",
        "spec": {
            "required_fields": ["Наименование", "Артикул"],
            "attributes": [
                {
                    "id": "wb-attr-material",
                    "name": "Материал",
                    "type": "select",
                    "required": True,
                    "values": ["Пластик", "Металл"],
                }
            ],
        },
    },
    {
        "category_id": "wb-lamps",
        "category_name": "Дом и сад / Освещение",
        "parent_category_id": "wb-root",
        "spec": {},
    },
]


def _seeded(client, headers):
    seed_specs("yandex", SPEC_ROWS)


# ---------------------------------------------------------------------------
# Чтение спеков
# ---------------------------------------------------------------------------


def test_list_specs_returns_seeded(client, user_headers):
    _seeded(client, user_headers)
    r = client.get("/api/specs/yandex", headers=user_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["platform"] == "yandex"
    assert body["count"] == 3
    # отсортировано по имени категории
    names = [s["category_name"] for s in body["specs"]]
    assert names == sorted(names)
    # спек с атрибутами отдаёт структуру
    mops = next(s for s in body["specs"] if s["category_id"] == "wb-mops")
    assert mops["spec"]["required_fields"] == ["Наименование", "Артикул"]
    assert mops["spec"]["attributes"][0]["name"] == "Материал"


def test_spec_names_lightweight_list(client, user_headers):
    _seeded(client, user_headers)
    r = client.get("/api/specs/yandex/names", headers=user_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 3
    assert "Дом и сад / Швабры" in body["names"]


def test_get_single_spec_by_name_and_id(client, user_headers):
    _seeded(client, user_headers)

    # по имени (в том числе со слэшами — :path конвертер)
    r = client.get("/api/specs/yandex/Дом и сад / Швабры", headers=user_headers)
    assert r.status_code == 200, r.text
    assert r.json()["category_id"] == "wb-mops"

    # по category_id
    r = client.get("/api/specs/yandex/wb-mops", headers=user_headers)
    assert r.status_code == 200
    assert r.json()["category_name"] == "Дом и сад / Швабры"

    # несуществующий → 404 с подсказкой обновить спеки
    r = client.get("/api/specs/yandex/Нет такой категории", headers=user_headers)
    assert r.status_code == 404
    assert "Загрузить спеки" in r.json()["error"]["message"]


def test_categories_tree_built_from_parents(client, user_headers):
    """Дерево категорий собирается из плоского справочника Category по parent_id.

    Сеем каталог для «magnit» — у этой площадки нет встроенных заглушек
    (services/category_service/_mocks.py), поэтому дерево детерминировано.
    """
    from database.models import Category
    from database.session import SessionLocal

    with SessionLocal() as db:
        for cid, name, parent, level in [
            ("mm-root", "Красота", None, 0),
            ("mm-hair", "Уход за волосами", "mm-root", 1),
            ("mm-perf", "Парфюмерия", "mm-root", 1),
        ]:
            db.add(
                Category(
                    platform="magnit",
                    category_id=cid,
                    name=name,
                    parent_id=parent,
                    full_path=("Красота > " + name) if parent else name,
                    level=level,
                )
            )
        db.commit()

    r = client.get("/api/categories/magnit/tree", headers=user_headers)
    assert r.status_code == 200
    tree = r.json()["tree"]
    assert len(tree) == 1, "один корень «Красота»"
    root = tree[0]
    assert root["name"] == "Красота"
    children = {c["name"] for c in root["children"]}
    assert children == {"Уход за волосами", "Парфюмерия"}


def test_specs_require_auth(client):
    assert client.get("/api/specs/yandex").status_code == 401


# ---------------------------------------------------------------------------
# Удаление спеков (только админ)
# ---------------------------------------------------------------------------


def test_delete_specs_admin_only(client, user_headers, admin_headers):
    _seeded(client, user_headers)

    # рядовой пользователь не может удалить ни один спек, ни все
    r = client.delete("/api/specs/yandex/wb-mops", headers=user_headers)
    assert r.status_code == 403
    r = client.delete("/api/specs/yandex", headers=user_headers)
    assert r.status_code == 403

    # админ удаляет один спек по имени
    r = client.delete("/api/specs/yandex/Дом и сад / Швабры", headers=admin_headers)
    assert r.status_code == 200
    assert r.json()["success"] is True
    assert r.json()["category_name"] == "Дом и сад / Швабры"
    body = client.get("/api/specs/yandex", headers=user_headers).json()
    assert body["count"] == 2
    assert "Дом и сад / Швабры" not in [s["category_name"] for s in body["specs"]]

    # удаление всех спеков площадки
    r = client.delete("/api/specs/yandex", headers=admin_headers)
    assert r.status_code == 200
    assert r.json()["deleted"] == 2
    assert client.get("/api/specs/yandex", headers=user_headers).json()["count"] == 0


# ---------------------------------------------------------------------------
# Эталонные шаблоны площадок
# ---------------------------------------------------------------------------

VALID_TPL = make_template_xlsx(
    ["Артикул", "Наименование", "Цена", "Категория"],
    ["WB-1", "Пример товара", 100, "Дом и сад"],
)


def test_ozon_template_upload_admin_only(client, user_headers):
    r = client.post(
        "/api/export/ozon-template/upload",
        data={"platform": "ozon", "category_name": "Тестовая категория"},
        files={"file": ("tpl.xlsx", VALID_TPL, "application/vnd.ms-excel")},
        headers=user_headers,
    )
    assert r.status_code == 403, "эталон влияет на экспорт всех — только админ"


def test_ozon_template_full_lifecycle(client, admin_headers):
    # загрузка
    r = client.post(
        "/api/export/ozon-template/upload",
        data={"platform": "ozon", "category_name": "E2E Категория"},
        files={"file": ("tpl.xlsx", VALID_TPL, "application/vnd.ms-excel")},
        headers=admin_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["columns"] == 4
    assert body["platform"] == "ozon"

    # листинг
    r = client.get(
        "/api/export/ozon-template/list", params={"platform": "ozon"}, headers=admin_headers
    )
    assert r.status_code == 200
    assert "E2E Категория" in r.json()["templates"]

    # статус
    r = client.get(
        "/api/export/ozon-template/status",
        params={"platform": "ozon", "category_name": "E2E Категория"},
        headers=admin_headers,
    )
    assert r.status_code == 200
    assert r.json()["has_official_template"] is True

    # скачивание — байт-в-байт с загруженным
    r = client.get(
        "/api/export/ozon-template/download",
        params={"platform": "ozon", "category_name": "E2E Категория"},
        headers=admin_headers,
    )
    assert r.status_code == 200
    assert r.content == VALID_TPL

    # удаление (админ)
    r = client.delete(
        "/api/export/ozon-template",
        params={"platform": "ozon", "category_name": "E2E Категория"},
        headers=admin_headers,
    )
    assert r.status_code == 200
    # повторное удаление → 404
    r = client.delete(
        "/api/export/ozon-template",
        params={"platform": "ozon", "category_name": "E2E Категория"},
        headers=admin_headers,
    )
    assert r.status_code == 404


def test_ozon_template_download_missing_404(client, user_headers):
    r = client.get(
        "/api/export/ozon-template/download",
        params={"platform": "ozon", "category_name": "Несуществующий эталон"},
        headers=user_headers,
    )
    assert r.status_code == 404


def test_ozon_template_rejects_garbage(client, admin_headers):
    # не XLSX
    r = client.post(
        "/api/export/ozon-template/upload",
        data={"platform": "ozon", "category_name": "Мусор"},
        files={"file": ("tpl.txt", b"not an excel", "text/plain")},
        headers=admin_headers,
    )
    assert r.status_code == 400

    # XLSX без строки заголовков (нет «Артикул»/«Наименование»)
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.append(["Своя шапка", "Другая колонка"])
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post(
        "/api/export/ozon-template/upload",
        data={"platform": "ozon", "category_name": "Без заголовков"},
        files={"file": ("tpl.xlsx", buf.getvalue(), "application/vnd.ms-excel")},
        headers=admin_headers,
    )
    assert r.status_code == 400
    assert "валидный шаблон" in r.json()["error"]["message"] or "заголовков" in r.text


def test_template_meta_list(client, admin_headers):
    r = client.get("/api/export/ozon-template/meta", headers=admin_headers)
    assert r.status_code == 200
    assert isinstance(r.json()["templates"], list)
