"""E2E: импорт и экспорт товаров.

Полный цикл обмена данными с площадками:
  - шаблон импорта: GET /api/templates/{platform} (XLSX со структурой площадок);
  - предпросмотр файла (POST /api/import/preview) — без записи в БД;
  - импорт файла: create → upsert (обновление по external_id/sku, без дублей);
  - ошибки импорта: неизвестная платформа, не тот формат, кривой файл;
  - экспорт: предпросмотр, валидация, XLSX-файл (после миграции), шаблон
    выгрузки, инкрементальный экспорт («только изменённые»).
"""

import io
import zipfile

from conftest import (
    err_message,
    get_product,
    make_ozon_import_xlsx,
    migrate_product,
    seed_specs,
)
from openpyxl import load_workbook

OZON_ROWS = [
    {
        "sku": "E2E-SKU-1",
        "name": "Тестовый чайник электрический",
        "price": 1500,
        "category": "Дом и сад > Техника для кухни",
        "brand": "E2EBrand",
        "weight": 900,
        "photo": "https://mock.local/tea/1.jpg",
    },
    {
        "sku": "E2E-SKU-2",
        "name": "Тестовая лампа настольная",
        "price": 750.5,
        "category": "Дом и сад > Освещение",
        "brand": "E2EBrand",
        "weight": 600,
        "photo": "https://mock.local/lamp/1.jpg",
    },
]


def _import_file(client, headers, rows=OZON_ROWS, mode="create", platform="ozon", filename=None):
    data = make_ozon_import_xlsx(rows)
    return client.post(
        "/api/import/file",
        data={"platform": platform, "mode": mode},
        files={"file": (filename or "import.xlsx", data, "application/vnd.ms-excel")},
        headers=headers,
    )


def _products(client, headers) -> list[dict]:
    return client.get("/api/products", headers=headers).json()["products"]


# ---------------------------------------------------------------------------
# Шаблон импорта
# ---------------------------------------------------------------------------


def test_download_import_template_ozon(client, user_headers):
    r = client.get("/api/templates/ozon", headers=user_headers)
    assert r.status_code == 200
    assert "spreadsheetml" in r.headers["content-type"]
    assert "attachment" in r.headers["content-disposition"]

    wb = load_workbook(io.BytesIO(r.content))
    assert "Шаблон" in wb.sheetnames
    assert "Инструкция" in wb.sheetnames
    assert "Правила Ozon" in wb.sheetnames, "у шаблона Ozon есть лист правил"
    header = [c.value for c in wb["Шаблон"][1]]
    assert "Артикул" in header and "Название товара" in header


def test_download_import_template_unknown_platform(client, user_headers):
    assert client.get("/api/templates/unknown", headers=user_headers).status_code == 404


def test_download_template_requires_auth(client):
    assert client.get("/api/templates/ozon").status_code == 401


# ---------------------------------------------------------------------------
# Предпросмотр (без записи в БД)
# ---------------------------------------------------------------------------


def test_import_preview_does_not_persist(client, user_headers):
    data = make_ozon_import_xlsx(OZON_ROWS)
    r = client.post(
        "/api/import/preview",
        data={"platform": "ozon"},
        files={"file": ("import.xlsx", data, "application/vnd.ms-excel")},
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    preview = r.json()["preview"]
    assert preview["total_estimated"] == 2
    assert preview["valid_estimated"] == 2
    assert len(preview["preview"]) == 2

    # предпросмотр ничего не пишет в БД
    assert _products(client, user_headers) == []


def test_import_preview_yandex_official_template_r55(client, user_headers):
    """R55 (инцидент 07.12): официальный шаблон Яндекса с единственным
    примером («Дрель Makita», SKU 123456) больше не показывает
    «Строк в файле: 0» — предпросмотр видит пример и честно предупреждает.
    Структура файла — как в свежем шаблоне из кабинета: 4 листа, шапка в
    строке 2, расшифровка полей в строке 3, данные с строки 4.
    """
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Список товаров"
    ws.append([None, None, None, "Основные параметры"])  # строка 1 — группы
    ws.append(  # строка 2 — шапка
        [
            "Ваш SKU *",
            "Название товара *",
            "Ссылка на изображение *",
            "Описание товара *",
            "Категория на Маркете *",
            "Бренд *",
            "Штрихкод *",
            "Цена *",
        ]
    )
    ws.append(  # строка 3 — расшифровка полей (служебная)
        ["Уникальный идентификатор товара, для которого будет передана цена"] + [""] * 7
    )
    ws.append(  # строка 4 — заполненный пример из шаблона
        [
            "123456",
            "Дрель Makita 6413 безударная",
            "http://example-shop.ru/item59.png",
            "Хорошая качественная дрель",
            "Дрели и миксеры",
            "Makita",
            "4719512011041",
            "400000",
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)

    r = client.post(
        "/api/import/preview",
        data={"platform": "yandex"},
        files={"file": ("yandex.xlsx", buf.getvalue(), "application/vnd.ms-excel")},
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    preview = r.json()["preview"]
    # пример распознан и посчитан — окно не «пустое»
    assert preview["total_estimated"] == 1
    assert preview["valid_estimated"] == 1
    assert preview["preview"][0]["sku"] == "123456"
    # честное предупреждение о строке-примере
    assert any(w["type"] == "example_row_imported" for w in preview["warnings"])

    # предпросмотр ничего не пишет в БД
    assert _products(client, user_headers) == []


# ---------------------------------------------------------------------------
# Импорт файла: create и upsert
# ---------------------------------------------------------------------------


def test_import_file_creates_products(client, user_headers):
    r = _import_file(client, user_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True
    assert body["imported"] == 2
    assert body["updated"] == 0
    assert body["failed"] == 0

    products = _products(client, user_headers)
    assert len(products) == 2
    kettle = next(p for p in products if p["sku"] == "E2E-SKU-1")
    assert kettle["name"] == "Тестовый чайник электрический"
    assert kettle["price"] == 1500
    assert kettle["category"] == "Дом и сад > Техника для кухни"
    assert kettle["brand"] == "E2EBrand"
    assert kettle["package_weight_grams"] == 900
    assert kettle["photos"] == ["https://mock.local/tea/1.jpg"]
    assert kettle["status"] == "pending"
    assert "Ozon" in kettle["source"]


def test_import_file_upsert_updates_instead_of_duplicates(client, user_headers):
    assert _import_file(client, user_headers).status_code == 200

    # тот же файл, но цена у первой позиции изменена
    changed = [dict(OZON_ROWS[0], price=1799), OZON_ROWS[1]]
    r = _import_file(client, headers=user_headers, rows=changed, mode="upsert")
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 0
    assert r.json()["updated"] == 2

    # дублей нет — по-прежнему 2 карточки, цена обновилась
    products = _products(client, user_headers)
    assert len(products) == 2
    kettle = next(p for p in products if p["sku"] == "E2E-SKU-1")
    assert kettle["price"] == 1799


def test_import_file_create_mode_duplicates(client, user_headers):
    """mode=create не дедуплицирует — повторный импорт создаёт ещё 2 карточки
    (за отсутствие дублей отвечает upsert — осознанное поведение импорта)."""
    _import_file(client, user_headers)
    r = _import_file(client, user_headers, mode="create")
    assert r.status_code == 200
    assert r.json()["imported"] == 2
    assert len(_products(client, user_headers)) == 4


def test_import_file_row_without_name_is_error(client, user_headers):
    rows = [dict(OZON_ROWS[0]), {"sku": "E2E-SKU-3", "name": "", "price": 100}]
    r = _import_file(client, headers=user_headers, rows=rows)
    assert r.status_code == 200
    body = r.json()
    assert body["imported"] == 1
    assert body["failed"] == 1
    assert body["errors"], "ошибка «Пустое название товара» возвращается клиенту"


def test_import_file_validation_errors(client, user_headers):
    # неизвестная платформа
    r = _import_file(client, user_headers, platform="unknown-market")
    assert r.status_code == 400
    # не тот формат файла
    r = client.post(
        "/api/import/file",
        data={"platform": "ozon"},
        files={"file": ("import.txt", b"plain text", "text/plain")},
        headers=user_headers,
    )
    assert r.status_code == 400
    assert ".csv" in err_message(r) or ".xlsx" in err_message(r)
    # XLSX без строки заголовков Ozon
    r = client.post(
        "/api/import/file",
        data={"platform": "ozon"},
        files={"file": ("empty.xlsx", make_ozon_import_xlsx([]), "application/vnd.ms-excel")},
        headers=user_headers,
    )
    # пустой файл: валидных товаров нет → 400 с сообщением
    assert r.status_code == 400
    # неверный mode
    r = client.post(
        "/api/import/file",
        data={"platform": "ozon", "mode": "overwrite"},
        files={
            "file": ("import.xlsx", make_ozon_import_xlsx(OZON_ROWS), "application/vnd.ms-excel")
        },
        headers=user_headers,
    )
    assert r.status_code == 400


def test_import_file_requires_auth(client):
    r = client.post(
        "/api/import/file",
        data={"platform": "ozon"},
        files={
            "file": ("import.xlsx", make_ozon_import_xlsx(OZON_ROWS), "application/vnd.ms-excel")
        },
    )
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# Экспорт
# ---------------------------------------------------------------------------


def _migrate_all_to_wb(client, headers):
    """Импорт файла → миграция на Wildberries (eager) → товары со статусом success."""
    assert _import_file(client, headers).status_code == 200
    seed_specs(
        "wildberries",
        [
            {
                "category_id": "wb-cat-1",
                "category_name": "Дом и сад / Техника для кухни",
                "spec": {"attributes": []},
            },
            {
                "category_id": "wb-cat-2",
                "category_name": "Дом и сад / Освещение",
                "spec": {"attributes": []},
            },
        ],
    )
    for p in _products(client, headers):
        r = migrate_product(
            client, headers, p["id"], "wildberries", category=p["category"].replace(" > ", " / ")
        )
        assert r.status_code == 200, r.text
        assert get_product(client, headers, p["id"])["status"] == "success"


def _xlsx_text_from_response(r) -> str:
    """Вытаскивает весь текст выгрузки: один XLSX или ZIP с XLSX по категориям
    (не-Яндекс площадки группируют выгрузку в файлы по категориям)."""
    data = r.content
    if r.headers["content-type"].startswith("application/zip"):
        texts = []
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in z.namelist():
                if name.endswith(".xlsx"):
                    wb = load_workbook(io.BytesIO(z.read(name)))
                    texts.append(
                        "\n".join(
                            str(cell.value)
                            for row in wb[wb.sheetnames[0]].iter_rows()
                            for cell in row
                            if cell.value is not None
                        )
                    )
        return "\n".join(texts)
    wb = load_workbook(io.BytesIO(data))
    return "\n".join(
        str(cell.value) for row in wb[wb.sheetnames[0]].iter_rows() for cell in row if cell.value
    )


def test_export_xlsx_after_migration(client, user_headers):
    _migrate_all_to_wb(client, user_headers)

    r = client.get("/api/export/xlsx/wildberries", headers=user_headers)
    assert r.status_code == 200, r.text
    assert (
        "spreadsheetml" in r.headers["content-type"]
        or r.headers["content-type"] == "application/zip"
    )
    assert "attachment" in r.headers["content-disposition"].lower()

    # товары попали в выгрузку (XLSX или ZIP из XLSX по категориям)
    text = _xlsx_text_from_response(r)
    assert "Тестовый чайник электрический" in text, "товар должен попасть в выгрузку"
    assert "Тестовая лампа настольная" in text


def test_export_requires_migrated_products(client, user_headers):
    # нет товаров вовсе
    r = client.get("/api/export/xlsx/ozon", headers=user_headers)
    assert r.status_code == 400
    # товары есть, но со статусом pending (не мигрированы)
    _import_file(client, user_headers)
    r = client.get("/api/export/xlsx/ozon", headers=user_headers)
    assert r.status_code == 400
    assert "Импортируйте товары" in err_message(r) or "Нет товаров" in err_message(r)


def test_export_preview_and_validate(client, user_headers):
    _migrate_all_to_wb(client, user_headers)

    r = client.get("/api/export/preview/wildberries", headers=user_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["columns"], "превью отдаёт колонки площадочного шаблона"
    assert len(body["rows"]) == 2
    assert body["validation"]["total"] == 2

    r = client.get("/api/export/validate/wildberries", headers=user_headers)
    assert r.status_code == 200
    assert r.json()["total"] == 2


def test_export_incremental_changed_since(client, user_headers):
    """v4: после выгрузки повторный экспорт «только изменённые» пуст, пока
    карточка не отредактирована."""
    _migrate_all_to_wb(client, user_headers)

    assert client.get("/api/export/xlsx/wildberries", headers=user_headers).status_code == 200
    # ничего не менялось — выгружать нечего
    r = client.get(
        "/api/export/xlsx/wildberries", params={"changed_since": "true"}, headers=user_headers
    )
    assert r.status_code == 400
    assert "изменённ" in err_message(r)

    # правка карточки снова делает её кандидатом на выгрузку
    p = _products(client, user_headers)[0]
    client.patch(f"/api/products/{p['id']}", json={"price": 2222}, headers=user_headers)
    r = client.get(
        "/api/export/xlsx/wildberries", params={"changed_since": "true"}, headers=user_headers
    )
    assert r.status_code == 200


def test_export_platform_template(client, user_headers):
    r = client.get("/api/export/template/wildberries", headers=user_headers)
    assert r.status_code == 200
    assert "spreadsheetml" in r.headers["content-type"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames, "шаблон выгрузки не пуст"
    assert client.get("/api/export/template/nope", headers=user_headers).status_code == 404
